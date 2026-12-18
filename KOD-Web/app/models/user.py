"""
Пользователи и серверные сессии (ТЗ, модули 1–2).

Пароли хранятся только как Argon2id-хеш. Сессии — серверные: cookie содержит
случайный токен, в БД лежит только его SHA-256, поэтому logout и деактивация
пользователя действительно уничтожают сессию.
"""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, func

from app.db import Base

ROLE_ENGINEER = "engineer"
ROLE_MANAGER = "manager"
ROLE_ADMIN = "admin"
ROLE_CHOICES = (ROLE_ENGINEER, ROLE_MANAGER, ROLE_ADMIN)
ROLE_LABELS = {
    ROLE_ENGINEER: "Инженер",
    ROLE_MANAGER: "Менеджер",
    ROLE_ADMIN: "Администратор",
}


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True, comment="Логин")
    full_name = Column(String(200), nullable=False, default="", comment="ФИО для подписей")
    role = Column(String(20), nullable=False, default=ROLE_ENGINEER, comment="Роль")
    is_active = Column(Boolean, nullable=False, default=True,
                       comment="Активна ли учётная запись")
    password_hash = Column(String(255), nullable=False, comment="Argon2id-хеш пароля")
    must_change_password = Column(Boolean, nullable=False, default=True,
                                  comment="Обязательная смена пароля при входе")
    email = Column(String(200), nullable=True, comment="E-mail для уведомлений")
    created_at = Column(DateTime, server_default=func.now(), comment="Дата регистрации")
    last_login_at = Column(DateTime, nullable=True, comment="Время последнего входа")

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, self.role)

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def can_manage(self) -> bool:
        """Менеджер и админ: все сметы, справочники, согласование."""
        return self.role in (ROLE_MANAGER, ROLE_ADMIN)

    def __repr__(self):
        return f"<User(id={self.id}, username='{self.username}', role='{self.role}')>"


class UserSession(Base):
    __tablename__ = "user_sessions"

    id = Column(Integer, primary_key=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True,
                        comment="SHA-256 токена из cookie")
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True,
                     comment="NULL — анонимная сессия (страница входа)")
    csrf_token = Column(String(64), nullable=False, comment="CSRF-токен сессии")
    created_at = Column(DateTime, server_default=func.now())
    last_seen_at = Column(DateTime, server_default=func.now())
    expires_at = Column(DateTime, nullable=False)

    __table_args__ = (
        Index("idx_user_sessions_expires", "expires_at"),
    )

    def __repr__(self):
        return f"<UserSession(id={self.id}, user_id={self.user_id})>"
