"""
Управление учётными записями (ТЗ, модуль 2).

Пароли не возвращаются в UI: только установка/сброс временного пароля.
Деактивация вместо удаления; жёсткое удаление — только без связанных смет.
"""

import re

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import Smeta, User, UserSession, ROLE_ADMIN
from app.models.user import ROLE_CHOICES
from app.security import hash_password, password_error
from app.services import auth_service

USERNAME_RE = re.compile("^[A-Za-z0-9._-]{3,50}$")
EMAIL_RE = re.compile("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$")


def list_users(
    db: Session, role: str = "", status: str = "", search: str = ""
) -> list[User]:
    query = db.query(User)
    if role in ROLE_CHOICES:
        query = query.filter(User.role == role)
    if status == "active":
        query = query.filter(User.is_active.is_(True))
    elif status == "inactive":
        query = query.filter(User.is_active.is_(False))

    search = (search or "").strip()
    if search:
        mask = f"%{search}%"
        query = query.filter(or_(User.username.ilike(mask), User.full_name.ilike(mask)))

    return query.order_by(User.full_name, User.username).all()


def get_user(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def active_admin_count(db: Session, exclude_id: int | None = None) -> int:
    query = db.query(func.count(User.id)).filter(
        User.role == ROLE_ADMIN, User.is_active.is_(True)
    )
    if exclude_id is not None:
        query = query.filter(User.id != exclude_id)
    return int(query.scalar() or 0)


def smeta_count(db: Session, user_id: int) -> int:
    return int(
        db.query(func.count(Smeta.id)).filter(Smeta.created_by == user_id).scalar() or 0
    )


def _validate_common(
    username: str, full_name: str, role: str, email: str
) -> str | None:
    if not USERNAME_RE.match((username or "").strip()):
        return "Логин: 3–50 символов, латиница, цифры, точка, дефис или подчёркивание"
    if not (full_name or "").strip():
        return "Укажите ФИО сотрудника"
    if role not in ROLE_CHOICES:
        return "Недопустимая роль"
    if email and not EMAIL_RE.match(email.strip()):
        return "Некорректный e-mail"
    return None


DEFAULT_PASSWORD_SUFFIX = "12345"


def default_password_for(username: str) -> str:
    """Временный пароль по умолчанию: «логин12345» (сменить при первом входе)."""
    return f"{(username or '').strip()}{DEFAULT_PASSWORD_SUFFIX}"


def create_user(
    db: Session,
    *,
    username: str,
    full_name: str,
    role: str,
    password: str = "",
    email: str = "",
) -> User:
    """Создаёт пользователя. Если пароль не задан — «логин12345» со сменой при входе."""
    username = (username or "").strip()
    error = _validate_common(username, full_name, role, email)
    if error:
        raise ValueError(error)
    if not password:
        password = default_password_for(username)
    if password_error(password):
        raise ValueError(password_error(password))

    exists = (
        db.query(User).filter(func.lower(User.username) == username.lower()).first()
    )
    if exists:
        raise ValueError(f"Логин «{username}» уже занят")

    user = User(
        username=username,
        full_name=full_name.strip(),
        role=role,
        is_active=True,
        password_hash=hash_password(password),
        must_change_password=True,
        email=(email or "").strip() or None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def update_user(
    db: Session,
    user: User,
    *,
    actor: User,
    username: str,
    full_name: str,
    role: str,
    email: str = "",
    is_active: bool = True,
) -> User:
    username = (username or "").strip()
    error = _validate_common(username, full_name, role, email)
    if error:
        raise ValueError(error)

    if user.id == actor.id:
        if username.lower() != user.username.lower():
            raise ValueError("Нельзя менять собственный логин")
        if role != user.role:
            raise ValueError("Нельзя менять собственную роль")
        if not is_active:
            raise ValueError("Нельзя деактивировать собственную учётную запись")

    if user.role == ROLE_ADMIN and (role != ROLE_ADMIN or not is_active):
        if active_admin_count(db, exclude_id=user.id) == 0:
            raise ValueError("Нельзя оставить систему без активного администратора")

    clash = (
        db.query(User)
        .filter(
            func.lower(User.username) == username.lower(),
            User.id != user.id,
        )
        .first()
    )
    if clash:
        raise ValueError(f"Логин «{username}» уже занят")

    user.username = username
    user.full_name = full_name.strip()
    user.role = role
    user.email = (email or "").strip() or None

    if user.is_active and not is_active:
        user.is_active = False
        auth_service.destroy_user_sessions(db, user.id)
    else:
        user.is_active = bool(is_active)

    db.commit()
    db.refresh(user)
    return user


def set_active(db: Session, user: User, active: bool, *, actor: User) -> None:
    if user.id == actor.id and not active:
        raise ValueError("Нельзя деактивировать собственную учётную запись")
    if (
        not active
        and user.role == ROLE_ADMIN
        and active_admin_count(db, exclude_id=user.id) == 0
    ):
        raise ValueError("Нельзя оставить систему без активного администратора")
    user.is_active = bool(active)
    if not active:
        auth_service.destroy_user_sessions(db, user.id)
    db.commit()


def reset_password(db: Session, user: User, password: str) -> None:
    error = password_error(password)
    if error:
        raise ValueError(error)
    user.password_hash = hash_password(password)
    user.must_change_password = True
    auth_service.destroy_user_sessions(db, user.id)
    db.commit()


def delete_user(db: Session, user: User, *, actor: User) -> None:
    if user.id == actor.id:
        raise ValueError("Нельзя удалить собственную учётную запись")
    linked = smeta_count(db, user.id)
    if linked:
        raise ValueError(
            f"У пользователя {linked} смет(ы). Удаление запрещено — деактивируйте учётную запись."
        )
    db.query(UserSession).filter(UserSession.user_id == user.id).delete(
        synchronize_session=False
    )
    db.delete(user)
    db.commit()
