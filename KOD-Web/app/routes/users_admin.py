"""
Администрирование пользователей (ТЗ, модуль 2). Доступ — только администратор.
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.access import require_admin
from app.config import templates
from app.db import get_db
from app.models import ROLE_CHOICES, ROLE_LABELS, User
from app.services import user_service

router = APIRouter()


def _redirect(msg: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(
        f"/users?msg={quote(msg)}&msg_type={msg_type}",
        status_code=303,
    )


@router.get("/users")
async def users_list(
    request: Request,
    role: str = Query(""),
    status: str = Query(""),
    q: str = Query(""),
    msg: str = Query(""),
    msg_type: str = Query("info"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    users = user_service.list_users(db, role=role, status=status, search=q)
    rows = [
        {
            "user": u,
            "smeta_count": user_service.smeta_count(db, u.id),
        }
        for u in users
    ]

    return templates.TemplateResponse(
        request,
        "users.html",
        {
            "rows": rows,
            "role": role,
            "status": status,
            "q": q,
            "msg": msg,
            "msg_type": msg_type if msg_type in ("success", "danger", "warning", "info") else "info",
            "roles": [(r, ROLE_LABELS[r]) for r in ROLE_CHOICES],
            "actor": actor,
        },
    )


@router.get("/users/create")
async def user_create_form(
    request: Request,
    actor: User = Depends(require_admin),
):
    return templates.TemplateResponse(
        request,
        "user_form.html",
        {
            "user": None,
            "roles": [(r, ROLE_LABELS[r]) for r in ROLE_CHOICES],
            "actor": actor,
        },
    )


@router.post("/users/create")
async def user_create_submit(
    request: Request,
    username: str = Form(...),
    full_name: str = Form(...),
    role: str = Form("engineer"),
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    try:
        user = user_service.create_user(
            db, username=username, full_name=full_name, role=role,
            password=password, email=email,
        )
    except ValueError as e:
        return templates.TemplateResponse(
            request,
            "user_form.html",
            {
                "user": None,
                "roles": [(r, ROLE_LABELS[r]) for r in ROLE_CHOICES],
                "actor": actor,
                "error": str(e),
                "form": {
                    "username": username,
                    "full_name": full_name,
                    "role": role,
                    "email": email,
                },
            },
            status_code=400,
        )
    return _redirect(
        f"Пользователь «{user.username}» создан. Временный пароль: "
        f"{user_service.default_password_for(user.username) if not password else 'установленный вами'}. "
        "Пользователь сменит его при первом входе."
    )


@router.get("/users/{user_id}/edit")
async def user_edit_form(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    user = user_service.get_user(db, user_id)
    if user is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "Пользователь не найден"},
            status_code=404,
        )
    return templates.TemplateResponse(
        request,
        "user_form.html",
        {
            "user": user,
            "roles": [(r, ROLE_LABELS[r]) for r in ROLE_CHOICES],
            "actor": actor,
            "smeta_count": user_service.smeta_count(db, user.id),
        },
    )


@router.post("/users/{user_id}/edit")
async def user_edit_submit(
    request: Request,
    user_id: int,
    username: str = Form(...),
    full_name: str = Form(...),
    role: str = Form("engineer"),
    email: str = Form(""),
    is_active: str = Form(""),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    user = user_service.get_user(db, user_id)
    if user is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "Пользователь не найден"},
            status_code=404,
        )

    try:
        user_service.update_user(
            db, user,
            actor=actor, username=username, full_name=full_name,
            role=role, email=email, is_active=bool(is_active),
        )
    except ValueError as e:
        return templates.TemplateResponse(
            request,
            "user_form.html",
            {
                "user": user,
                "roles": [(r, ROLE_LABELS[r]) for r in ROLE_CHOICES],
                "actor": actor,
                "error": str(e),
                "form": {
                    "username": username,
                    "full_name": full_name,
                    "role": role,
                    "email": email,
                },
            },
            status_code=400,
        )
    return _redirect("Изменения сохранены")


@router.post("/users/{user_id}/reset-password")
async def user_reset_password(
    request: Request,
    user_id: int,
    password: str = Form(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    user = user_service.get_user(db, user_id)
    if user is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "Пользователь не найден"},
            status_code=404,
        )

    try:
        user_service.reset_password(db, user, password)
    except ValueError as e:
        return _redirect(str(e), "danger")
    return _redirect(
        f"Временный пароль для «{user.username}» установлен. Пользователь сменит его при входе."
    )


@router.post("/users/{user_id}/toggle-active")
async def user_toggle_active(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    user = user_service.get_user(db, user_id)
    if user is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "Пользователь не найден"},
            status_code=404,
        )

    try:
        user_service.set_active(db, user, not user.is_active, actor=actor)
    except ValueError as e:
        return _redirect(str(e), "danger")
    state = "активирован" if user.is_active else "деактивирован"
    return _redirect(
        f"Пользователь «{user.username}» {state}"
    )


@router.post("/users/{user_id}/delete")
async def user_delete(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    user = user_service.get_user(db, user_id)
    if user is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": "Пользователь не найден"},
            status_code=404,
        )

    try:
        user_service.delete_user(db, user, actor=actor)
    except ValueError as e:
        return _redirect(str(e), "danger")
    return _redirect(
        f"Пользователь «{user.username}» удалён"
    )
