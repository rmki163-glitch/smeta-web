"""
Модели «Группы доступа каталога» (п.B1-B2 ТЗ 27.12).

Группа — код города/объекта из колонки catalog_group тарифа. Связь с
заказчиком многие-ко-многим: у заказчика несколько групп (сеть объектов),
у группы несколько заказчиков. Прямой колонки у zakazchiki нет.
"""

from sqlalchemy import Column, Integer, String, Boolean, Table, ForeignKey
from sqlalchemy.orm import relationship

from app.db import Base


class CatalogGroup(Base):
    __tablename__ = "catalog_groups"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(100), unique=True, nullable=False,
                  comment="Код группы как в тарифе (например '8.ПФО')")
    name = Column(String(255), comment="Человекочитаемое имя (город/объект)")
    is_active = Column(Boolean, nullable=False, default=True, comment="Активна")

    zakazchiki = relationship(
        "Zakazchik",
        secondary="zakazchik_catalog_groups",
        back_populates="catalog_groups",
    )

    def __repr__(self):
        return f"<CatalogGroup(code='{self.code}')>"


class ZakazchikCatalogGroup(Base):
    """Связь заказчик ↔ группа доступа (ассоциационная таблица)."""

    __tablename__ = "zakazchik_catalog_groups"

    zakazchik_id = Column(
        Integer, ForeignKey("zakazchiki.id", ondelete="CASCADE"), primary_key=True
    )
    catalog_group_id = Column(
        Integer, ForeignKey("catalog_groups.id", ondelete="CASCADE"), primary_key=True
    )

    def __repr__(self):
        return f"<ZakazchikCatalogGroup(z={self.zakazchik_id}, g={self.catalog_group_id})>"
