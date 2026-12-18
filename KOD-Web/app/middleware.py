"""
Аутентификация и CSRF для всех запросов.

- анонимные сессии создаются для страницы входа (нужен CSRF-токен);
- без входа — редирект на /login (для AJAX — 401 JSON);
- обязательная смена пароля блокирует остальные страницы;
- все POST/PATCH/PUT/DELETE требуют CSRF-токен (заголовок или поле формы);
- сессия продлевается, logout удаляет её на сервере.
"""

import asyncio
import secrets
from urllib.parse import parse_qs, quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import COOKIE_SECURE, templates
from app.db import SessionLocal
from app.models import User
from app.security import CSRF_FIELD, CSRF_HEADER, SESSION_COOKIE
from app.services import auth_service, store_access_service

SKIP_PREFIXES = ("/static/",)
SKIP_EXACT = {"/api/health"}
PUBLIC_EXACT = {"/login"}
UNSAFE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
ALLOWED_WHEN_MUST_CHANGE = {"/change-password", "/logout"}

_cleanup_counter = 0


def _set_session_cookie(response, token: str, timeout_minutes: int) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=timeout_minutes * 60,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/",
    )


def _error_response(request: Request, message: str, status_code: int):
    if getattr(request.state, "wants_json", False):
        return JSONResponse({"ok": False, "error": message}, status_code=status_code)
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status_code=status_code
    )


def _csrf_valid(provided: str, expected: str) -> bool:
    try:
        return bool(provided) and secrets.compare_digest(provided, expected)
    except TypeError:
        return False


async def _parse_multipart(request: Request, body: bytes):
    """Разбирает multipart из уже прочитанного тела, не ломая запрос для роутера."""
    delivered = {"done": False}

    async def replay():
        if not delivered["done"]:
            delivered["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    return await Request(request.scope, replay).form()


async def _form_csrf_token(request: Request) -> str:
    """CSRF из тела формы. Тело кэшируется для downstream-приложения."""
    body = await request.body()
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/x-www-form-urlencoded"):
        parsed = parse_qs(body.decode("utf-8", "replace"))
        return (parsed.get(CSRF_FIELD) or [""])[0]
    if content_type.startswith("multipart/form-data"):
        try:
            form = await _parse_multipart(request, body)
            return str(form.get(CSRF_FIELD) or "")
        except Exception:
            return ""
    return ""


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        global _cleanup_counter
        path = request.url.path
        if path.startswith(SKIP_PREFIXES) or path in SKIP_EXACT:
            return await call_next(request)

        db = SessionLocal()
        try:
            raw_token = request.cookies.get(SESSION_COOKIE)
            session = auth_service.get_session(db, raw_token)
            new_token = None
            if session is None:
                if path not in PUBLIC_EXACT:
                    # Анонимная сессия нужна только странице входа (CSRF-токен формы);
                    # остальные запросы без cookie сразу уводим на /login,
                    # чтобы боты не наполняли user_sessions.
                    if request.method in ("PATCH", "PUT", "DELETE") or (
                        request.headers.get("content-type", "").startswith("application/json")
                    ) or bool(request.headers.get("x-requested-with")):
                        return JSONResponse(
                            {"ok": False, "error": "Требуется вход в систему"},
                            status_code=401,
                        )
                    target = path
                    if request.url.query:
                        target += "?" + request.url.query
                    return RedirectResponse(
                        f"/login?next={quote(target, safe='')}", status_code=303
                    )
                session, new_token = auth_service.create_session(db)

            user = db.get(User, session.user_id) if session.user_id else None
            if user is not None and not user.is_active:
                auth_service.destroy_session(db, session)
                session, new_token = auth_service.create_session(db)
                user = None

            request.state.user = user
            request.state.session_record = session
            request.state.csrf_token = session.csrf_token
            request.state.allowed_store_ids = store_access_service.allowed_store_ids(
                db, user
            )

            request.state.wants_json = (
                request.method in ("PATCH", "PUT", "DELETE")
                or request.headers.get("content-type", "").startswith("application/json")
                or bool(request.headers.get("x-requested-with"))
            )

            if request.method in UNSAFE_METHODS:
                provided = request.headers.get(CSRF_HEADER, "")
                if not provided:
                    provided = await _form_csrf_token(request)
                if not _csrf_valid(provided, session.csrf_token):
                    return _error_response(
                        request,
                        "CSRF-токен недействителен. Обновите страницу и повторите действие.",
                        403,
                    )

            if user is None and path not in PUBLIC_EXACT:
                if request.state.wants_json:
                    return JSONResponse(
                        {"ok": False, "error": "Требуется вход в систему"},
                        status_code=401,
                    )
                target = path
                if request.url.query:
                    target += "?" + request.url.query
                return RedirectResponse(
                    f"/login?next={quote(target, safe='')}", status_code=303
                )

            if (
                user is not None
                and user.must_change_password
                and path not in ALLOWED_WHEN_MUST_CHANGE
                and path not in PUBLIC_EXACT
            ):
                if request.state.wants_json:
                    return JSONResponse(
                        {"ok": False, "error": "Смените пароль, чтобы продолжить"},
                        status_code=403,
                    )
                return RedirectResponse("/change-password", status_code=303)

            auth_service.touch_session(db, session)
            _cleanup_counter += 1
            if _cleanup_counter % 200 == 0:
                auth_service.cleanup_expired_sessions(db)

            response = await call_next(request)
            rotated = getattr(request.state, "new_session_token", None)
            if rotated:
                _set_session_cookie(
                    response, rotated, auth_service.session_timeout_minutes(db)
                )
            elif new_token:
                _set_session_cookie(
                    response, new_token, auth_service.session_timeout_minutes(db)
                )
            return response
        finally:
            db.close()
