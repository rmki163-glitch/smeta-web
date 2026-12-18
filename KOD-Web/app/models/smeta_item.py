"""
Модель Позиции сметы
"""

from sqlalchemy import (Column, Integer, String, Numeric, Boolean, ForeignKey,
                        Index)
from sqlalchemy.orm import relationship

from app.db import Base


class SmetaItem(Base):
    __tablename__ = "smeta_items"

    id = Column(Integer, primary_key=True, index=True)
    smeta_id = Column(Integer, ForeignKey("smeta.id"), nullable=False, index=True)
    is_from_tarif = Column(Boolean, default=False, comment="Из тарифа или ручная")
    tarif_item_id = Column(Integer, ForeignKey("tarif.id"), nullable=True)

    # Атрибуты позиции
    item_type = Column(String(20), default="work", comment="Тип: material/work")
    catalog_line = Column(String(50))
    contractor_name = Column(String(255))
    contractor_branch = Column(String(50))
    contract_number = Column(String(100))
    contractor_email = Column(String(200))
    category = Column(String(255))
    description = Column(String(500))
    catalog_description = Column(String(500))
    lm_code = Column(String(50), comment="Код позиции LM")
    supplier_article = Column(String(50), comment="Артикул поставщика")
    service_without_article = Column(String(10), comment="Услуга без артикула: ДА/НЕТ")

    # Цены
    price = Column(Numeric(15, 2), comment="Цена без НДС")
    currency = Column(String(10), default="RUR", comment="Валюта")
    unit = Column(String(50), comment="Единица измерения")
    nds_rate = Column(String(10), comment="Ставка НДС")
    quantity = Column(Numeric(15, 3), comment="Количество")
    total_without_nds = Column(Numeric(15, 2), comment="Всего без НДС")
    sort_order = Column(Integer, comment="Порядок в смете")

    # Связи
    smeta = relationship("Smeta", back_populates="items")

    tarif_item = relationship("Tarif", lazy="selectin")

    __table_args__ = (
        Index("idx_smeta_item_order", "smeta_id", "sort_order"),
    )

    def __repr__(self):
        desc = self.description or ""[:30]
        return f"<SmetaItem(id={self.id}, desc='{desc}...')>"
