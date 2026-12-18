"""
Вход, выход и смена пароля (ТЗ, модуль 1).
"""

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from fastapi import Depends

from app.config import COOKIE_SECURE, templates
from app.db import get_db
from app.models import User
from app.security import clear_failures, lock_remaining, register_failure, verify_password, SESSION_COOKIE


from app.services import auth_service
from app.access import current_user

router = APIRouter()


def _safe_next(target: str | None) -> str:
    """Разрешаем только локальные пути — защита от open redirect."""
    target = (target or "").strip()
    if target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


@router.get("/login")
async def login_page(request: Request, next: str = ""):
    user = current_user(request)
    if user is not None:
        if user.must_change_password:
            return RedirectResponse("/change-password", status_code=303)
        return RedirectResponse(_safe_next(next), status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "username": ""}
    )


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    ip = request.client.host if request.client else ""
    remaining = lock_remaining(
        ip, username,
        auth_service.max_failed_logins(db),
        auth_service.lockout_minutes(db),
    )

    if remaining:
        minutes = max(1, (remaining + 59) // 60)
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "next": next,
                "username": username,
                "error": f"Слишком много неудачных попыток. Повторите через {minutes} мин.",
            },
            status_code=429,
        )

    user = auth_service.authenticate(db, username, password)
    if user is None:
        register_failure(
            ip, username,
            auth_service.max_failed_logins(db),
            auth_service.lockout_minutes(db),
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": next, "username": username, "error": "Неверный логин или пароль"},
            status_code=400,
        )

    clear_failures(ip, username)
    old_session = auth_service.get_session(db, request.cookies.get(SESSION_COOKIE))
    auth_service.destroy_session(db, old_session)
    new_session, token = auth_service.create_session(db, user_id=user.id)
    request.state.new_session_token = token

    if user.must_change_password:
        return RedirectResponse("/change-password", status_code=303)
    return RedirectResponse(_safe_next(next), status_code=303)


@router.post("/logout")
async def logout(request: Request, db: Session = Depends(get_db)):
    session = auth_service.get_session(db, request.cookies.get(SESSION_COOKIE))
    auth_service.destroy_session(db, session)
    response = RedirectResponse("/login", status_code=303)
    # Атрибуты удаления совпадают с установкой (secure задаётся конфигурацией)
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="lax", secure=COOKIE_SECURE)
    return response


@router.get("/change-password")
async def change_password_page(request: Request):
    user = current_user(request)
    return templates.TemplateResponse(
        request,
        "change_password.html",
        {"forced": bool(user.must_change_password)},
    )


@router.post("/change-password")
async def change_password_submit(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = current_user(request)
    forced = bool(user.must_change_password)

    def render_error(message: str, status_code: int = 400):
        return templates.TemplateResponse(
            request,
            "change_password.html",
            {"forced": forced, "error": message},
            status_code=status_code,
        )

    if not forced and not verify_password(user.password_hash, current_password):
        return render_error("Текущий пароль указан неверно")
    if new_password != confirm_password:
        return render_error("Пароли не совпадают")
    if new_password == current_password:
        return render_error("Новый пароль должен отличаться от текущего")

    error = auth_service.change_password(db, user, new_password)
    if error:
        return render_error(error)

    auth_service.destroy_user_sessions(
        db, user.id, keep_token_hash=request.state.session_record.token_hash
    )
    return RedirectResponse("/", status_code=303)
