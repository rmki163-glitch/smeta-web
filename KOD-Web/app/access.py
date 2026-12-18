"""
Правила доступа по ролям (ТЗ: User/Admin; в системе — инженер/менеджер/админ).

Инженер видит и редактирует только свои сметы, меняет их статус и удаляет
их на любых статусах кроме архива; импортированные администратором сметы
по его магазинам ему также видны и редактируемы (без права удаления);
менеджер — все сметы и их согласование.
В архивной смете любые изменения доступны только менеджеру и администратору;
администратор дополнительно управляет пользователями, тарифом и справочниками.
"""

from fastapi import HTTPException, Request

from app.models import Smeta, User
from app.models.user import ROLE_ADMIN, ROLE_MANAGER


def wants_json(request: Request) -> bool:
    if request.method in ("PATCH", "PUT", "DELETE"):
        return True
    if request.headers.get("x-requested-with"):
        return True
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


def current_user(request: Request) -> User | None:
    return getattr(request.state, "user", None)


def require_admin(request: Request) -> User:
    user = current_user(request)
    if user is None or user.role != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Действие доступно только администратору")
    return user


def require_manager(request: Request) -> User:
    user = current_user(request)
    if user is None or user.role not in (ROLE_MANAGER, ROLE_ADMIN):
        raise HTTPException(status_code=403, detail="Недостаточно прав для этого действия")
    return user


def is_manager(user: User | None) -> bool:
    return user is not None and user.role in (ROLE_MANAGER, ROLE_ADMIN)


def can_access_smeta(
    user: User | None, smeta: Smeta, allowed_store_ids: set[int] | None = None
) -> bool:
    if user is None or smeta is None:
        return False
    if user.role in (ROLE_MANAGER, ROLE_ADMIN):
        return True
    if getattr(smeta, "is_imported", False):
        # Импортированная админом смета по магазину: инженер магазина видит её,
        # даже если автор — администратор.
        return allowed_store_ids is None or smeta.zakazchik_id in allowed_store_ids
    if smeta.created_by != user.id:
        return False
    if allowed_store_ids is not None and smeta.zakazchik_id not in allowed_store_ids:
        return False
    return True


def can_edit_smeta(
    user: User | None, smeta: Smeta, allowed_store_ids: set[int] | None = None
) -> bool:
    if not can_access_smeta(user, smeta, allowed_store_ids):
        return False
    if smeta.status == "archived":
        return is_manager(user)
    if getattr(smeta, "is_locked", False):
        return False
    return True


def can_change_status(
    user: User | None, smeta: Smeta, allowed_store_ids: set[int] | None = None
) -> bool:
    if not can_access_smeta(user, smeta, allowed_store_ids):
        return False
    if smeta.status == "archived":
        return is_manager(user)
    return True


def can_delete_smeta(
    user: User | None, smeta: Smeta, allowed_store_ids: set[int] | None = None
) -> bool:
    if not can_access_smeta(user, smeta, allowed_store_ids):
        return False
    if getattr(smeta, "is_imported", False):
        # Импортированная смета: инженер магазина может её редактировать,
        # но удалять вправе только менеджер/администратор.
        return is_manager(user)
    if smeta.status == "archived":
        # Архивная смета не должна навсегда блокировать удаление договора:
        # менеджер/администратор может её удалить.
        return is_manager(user)
    if getattr(smeta, "is_locked", False):
        return is_manager(user)
    return True
