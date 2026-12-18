"""
Серверные сессии и аутентификация (ТЗ, модули 1–2).

Cookie хранит случайный токен, БД — его SHA-256. Logout, деактивация
пользователя и сброс пароля удаляют сессии на сервере.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models import Smeta, User, UserSession, ROLE_ADMIN
from app.models.user import ROLE_CHOICES
from app.security import (
    generate_password,
    hash_password,
    new_token,
    password_error,
    token_digest,
    verify_password,
)
from app.services import settings_service

logger = logging.getLogger(__name__)

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin12345"
TOUCH_INTERVAL_SECONDS = 60


def utcnow() -> datetime:
    """Naive UTC — единый формат для SQLite DateTime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def session_timeout_minutes(db: Session) -> int:
    return settings_service.get_int_setting(db, "session_timeout_minutes", 480)


def max_failed_logins(db: Session) -> int:
    return settings_service.get_int_setting(db, "max_failed_logins", 5)


def lockout_minutes(db: Session) -> int:
    return settings_service.get_int_setting(db, "lockout_duration_minutes", 15)


def create_session(db: Session, user_id: int | None = None) -> tuple[UserSession, str]:
    raw_token = new_token()
    timeout = session_timeout_minutes(db)
    now = utcnow()
    session = UserSession(
        token_hash=token_digest(raw_token),
        user_id=user_id,
        csrf_token=new_token(),
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(minutes=timeout),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session, raw_token


def get_session(db: Session, raw_token: str | None) -> UserSession | None:
    if not raw_token:
        return None
    session = (
        db.query(UserSession)
        .filter(UserSession.token_hash == token_digest(raw_token))
        .first()
    )
    if session is None:
        return None
    if session.expires_at <= utcnow():
        db.delete(session)
        db.commit()
        return None
    return session


def touch_session(db: Session, session: UserSession) -> None:
    """Продлевает сессию, но пишет в БД не чаще раза в минуту."""
    now = utcnow()
    if (now - session.last_seen_at).total_seconds() < TOUCH_INTERVAL_SECONDS:
        return
    session.last_seen_at = now
    session.expires_at = now + timedelta(minutes=session_timeout_minutes(db))
    db.commit()


def destroy_session(db: Session, session: UserSession | None) -> None:
    if session is not None:
        db.delete(session)
        db.commit()


def destroy_user_sessions(
    db: Session, user_id: int, keep_token_hash: str | None = None
) -> None:
    query = db.query(UserSession).filter(UserSession.user_id == user_id)
    if keep_token_hash:
        query = query.filter(UserSession.token_hash != keep_token_hash)
    for session in query.all():
        db.delete(session)
    db.commit()


def cleanup_expired_sessions(db: Session) -> int:
    deleted = (
        db.query(UserSession)
        .filter(UserSession.expires_at <= utcnow())
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(deleted or 0)


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.query(User).filter(User.username == (username or "").strip()).first()
    if (
        user is None
        or not user.is_active
        or not verify_password(user.password_hash, password)
    ):
        return None
    user.last_login_at = utcnow()
    db.commit()
    return user


def change_password(db: Session, user: User, new_password: str) -> str | None:
    error = password_error(new_password)
    if error:
        return error
    target = db.get(User, user.id)
    if target is None:
        return "Пользователь не найден"
    target.password_hash = hash_password(new_password)
    target.must_change_password = False
    db.commit()
    return None


def ensure_default_admin(db: Session) -> tuple[User | None, str | None]:
    """Первый Admin создаётся при инициализации базы (ТЗ, п. 1.5).

    Возвращает (пользователь, временный пароль) — пароль печатается в консоль
    вызывающим кодом однократно; в журналы он не попадает.
    """
    if db.query(User).count() > 0:
        return None, None
    password = DEFAULT_ADMIN_PASSWORD
    admin = User(
        username=DEFAULT_ADMIN_USERNAME,
        full_name="Администратор",
        role=ROLE_ADMIN,
        is_active=True,
        password_hash=hash_password(password),
        must_change_password=True,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    db.query(Smeta).filter(Smeta.created_by.is_(None)).update(
        {Smeta.created_by: admin.id}, synchronize_session=False
    )
    db.commit()
    logger.info(
        "Создан первый администратор «%s»; временный пароль выдан в консоль при старте.",
        admin.username,
    )
    return admin, password


def validate_role(role: str) -> bool:
    return role in ROLE_CHOICES


def generate_temp_password() -> str:
    return generate_password(12)
