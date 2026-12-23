"""
Подключение к базе данных SQLite с оптимизацией под FastAPI
"""

from typing import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, declarative_base

from app.config import DATABASE_URL

_connect_args = {}
if DATABASE_URL.startswith("sqlite"):
    _connect_args = {"check_same_thread": False, "timeout": 15}

engine = create_engine(DATABASE_URL, connect_args=_connect_args)


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if DATABASE_URL.startswith("sqlite"):
        # Регистронезависимый поиск по кириллице: встроенный lower() SQLite
        # приводит регистр только ASCII, поэтому регистрируем свою функцию
        cursor = dbapi_connection.cursor()
        dbapi_connection.create_function(
            "smeta_lower", 1,
            lambda value: value.lower() if isinstance(value, str) else value,
            deterministic=True,
        )
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL-журнал: устойчивость к одновременным чтению и записи
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


# Фабрика сессий SQLAlchemy
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

Base = declarative_base()


def get_db() -> Generator:
    """Зависимость FastAPI для управления транзакциями сессии."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
