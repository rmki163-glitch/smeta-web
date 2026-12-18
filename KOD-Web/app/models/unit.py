"""
Модель Единиц измерения
"""

from sqlalchemy import Column, Integer, String

from app.db import Base


class Unit(Base):
    __tablename__ = "units"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True, nullable=False,
                  comment="Название единицы измерения (напр. Штуки, м2)")

    def __repr__(self):
        return f"<Unit(name='{self.name}')>"
