"""
Модель базы расценок (версии каталога тарифа).

Одна база — один импорт расценок по конкретному договору. При повторном
импорте того же договора предыдущая база переводится в архив, а сметы,
составленные по ней, остаются только для просмотра.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.db import Base


class TarifVersion(Base):
    __tablename__ = "tarif_versions"

    id = Column(Integer, primary_key=True, index=True)
    contract_number = Column(String(100), index=True, comment="№ договора из файла")
    dogovor_id = Column(Integer, ForeignKey("dogovory.id"), nullable=True, index=True)
    zakazchik_id = Column(Integer, ForeignKey("zakazchiki.id"), nullable=True)
    nds_rate_id = Column(Integer, ForeignKey("nds_rates.id"), nullable=True)
    file_name = Column(String(255), comment="Имя импортированного файла")
    positions_count = Column(Integer, default=0)
    is_archived = Column(Boolean, nullable=False, default=False, server_default="0")
    archived_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    dogovor = relationship("Dogovor")
    zakazchik = relationship("Zakazchik")
    nds_rate = relationship("NdsRate")

    @property
    def status_label(self) -> str:
        if self.is_archived:
            return "Архив"
        return "Актуальна"

    def __repr__(self):
        return f"<TarifVersion(id={self.id}, contract='{self.contract_number}', archived={self.is_archived})>"
