"""
Модель Каталога позиций (Тариф)
"""

from sqlalchemy import Column, Integer, String, Numeric, Index, ForeignKey

from app.db import Base


class Tarif(Base):
    __tablename__ = "tarif"

    id = Column(Integer, primary_key=True, index=True)
    version_id = Column(Integer, ForeignKey("tarif_versions.id"), nullable=True,
                        index=True, comment="База расценок, к которой относится позиция")
    catalog_line = Column(String(50), comment="№ каталога и строки")
    contractor_name = Column(String(255), comment="Имя поставщика")
    contractor_branch = Column(String(50), comment="Отделение поставщика")
    contract_number = Column(String(100), comment="№ договора")
    contractor_email = Column(String(200), comment="E-mail поставщика")
    category = Column(String(255), comment="Категория")
    description = Column(String(500), comment="Описание позиции")
    lm_code = Column(String(50), comment="Код позиции LM")
    supplier_article = Column(String(50), comment="Артикул поставщика")
    service_without_article = Column(String(10), comment="Услуга без артикула: ДА/НЕТ")
    price = Column(Numeric(15, 2), comment="Цена (без НДС)")
    currency = Column(String(10), comment="Валюта")
    unit = Column(String(50), comment="Единица измерения")
    nds_rate = Column(String(10), comment="Ставка НДС")
    supplier_number = Column(String(50), comment="№ поставщика")
    catalog_number = Column(String(50), comment="№ каталога")
    catalog_description = Column(String(500), comment="Описание каталога")
    catalog_group = Column(String(100), comment="Группа доступа каталога")
    delivery_days = Column(Integer, comment="Срок поставки (дн)")
    comment = Column(String(500), nullable=True, comment="Комментарий")
    tnved_code = Column(String(50), nullable=True, comment="Код ТНВЭД")
    traceability = Column(String(50), nullable=True, comment="Прослеживаемость")
    okpd2 = Column(String(50), nullable=True, comment="ОКПД2")
    country_origin = Column(String(100), nullable=True, comment="Страна происхождения")

    __table_args__ = (
        Index("idx_category", "category"),
        Index("idx_description", "description"),
        Index("idx_catalog_description", "catalog_description"),
        Index("idx_tarif_contract", "contract_number"),
        Index("ux_tarif_version_line", "version_id", "contract_number",
              "catalog_line", unique=True),
    )

    def __repr__(self):
        return f"<Tarif(catalog_line='{self.catalog_line}', category='{self.category}')>"
