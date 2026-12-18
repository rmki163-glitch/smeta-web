"""
Модель настроек системы (key-value).
Используется для параметров интерфейса: позиция вкладок, вариант рентабельности и т.д.
"""

from sqlalchemy import Column, String

from app.db import Base


class Setting(Base):
    __tablename__ = "settings"

    key = Column(String(100), primary_key=True)
    value = Column(String(255), nullable=True)

    def __repr__(self):
        return f"<Setting('{self.key}' = '{self.value}')>"
