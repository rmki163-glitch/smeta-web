"""
Главный файл приложения FastAPI
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.access import wants_json
from app.config import STATIC_DIR, APP_NAME, APP_VERSION, DEBUG, templates
from app.middleware import AuthMiddleware
from app.routes import auth, pages, store_access, users_admin, utilities_admin

# В production (DEBUG не задан) интерактивная документация API закрыта
if DEBUG:
    app = FastAPI(
        title=APP_NAME,
        description="Автоматизация составления смет",
        version=APP_VERSION,
    )
else:
    app = FastAPI(
        title=APP_NAME,
        description="Автоматизация составления смет",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

app.add_middleware(AuthMiddleware)

# Статические файлы
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Маршруты
app.include_router(auth.router)
app.include_router(users_admin.router)
app.include_router(utilities_admin.router)
app.include_router(store_access.router)
app.include_router(pages.router)


async def _init_database() -> None:
    """Доводит схему БД до актуальной версии и создаёт первого администратора
    при любом способе запуска (uvicorn app.main:app, run_app.py, .exe)."""
    from app.db import engine, SessionLocal
    from app.schema import ensure_schema
    from app.services.auth_service import ensure_default_admin

    ensure_schema(engine)

    db = SessionLocal()
    try:
        admin, password = ensure_default_admin(db)
        if admin is not None and password:
            # Однократная выдача временного пароля в консоль; в журналы пароль не пишется
            print("=" * 60)
            print("  Создан первый администратор.")
            print(f"  Логин: {admin.username}")
            print(f"  Временный пароль: {password}")
            print("  При первом входе система потребует сменить пароль.")
            print("=" * 60)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await _init_database()
    yield


app.router.lifespan_context = lifespan


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """403/401 для страниц — понятная HTML-страница, для AJAX — JSON."""
    detail = exc.detail if isinstance(exc.detail, str) else "Ошибка запроса"
    if not wants_json(request):
        return templates.TemplateResponse(
            request, "error.html", {"message": detail}, status_code=exc.status_code
        )
    return JSONResponse({"ok": False, "error": detail}, status_code=exc.status_code)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "Сервер локально запущен и работает"}
