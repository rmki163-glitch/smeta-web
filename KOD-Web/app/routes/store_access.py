"""
Доступ инженеров к магазинам (заказчикам). Доступ — менеджер и администратор.
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.access import require_manager
from app.config import templates
from app.db import get_db
from app.models import ROLE_ENGINEER, User
from app.services import store_access_service

router = APIRouter()


def _redirect(msg: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(
        f"/stores/access?msg={quote(msg)}&msg_type={msg_type}",
        status_code=303,
    )


@router.get("/stores/access")
async def store_access_page(
    request: Request,
    msg: str = Query(""),
    msg_type: str = Query("info"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_manager),
):
    engineers = (
        db.query(User)
        .filter(User.role == ROLE_ENGINEER)
        .order_by(User.full_name, User.username)
        .all()
    )
    rows = [
        {
            "user": user,
            "assigned": set(store_access_service.assigned_store_ids(db, user.id)),
        }
        for user in engineers
    ]

    return templates.TemplateResponse(
        request,
        "store_access.html",
        {
            "rows": rows,
            "stores": store_access_service.store_labels(db),
            "msg": msg,
            "msg_type": msg_type if msg_type in ("success", "danger", "warning", "info") else "info",
            "actor": actor,
        },
    )


@router.post("/stores/access/{user_id}")
async def store_access_save(
    request: Request,
    user_id: int,
    store_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
    actor: User = Depends(require_manager),
):
    user = db.get(User, user_id)
    if user is None or user.role != ROLE_ENGINEER:
        return _redirect("Инженер не найден", "danger")
    count = store_access_service.set_engineer_stores(db, user.id, store_ids or [])
    if count:
        return _redirect(
            f"Инженеру «{user.full_name or user.username}» доступно магазинов: {count}"
        )
    return _redirect(
        f"Инженеру «{user.full_name or user.username}» доступны все магазины"
    )
