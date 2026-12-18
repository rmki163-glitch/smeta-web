"""
Модель Договора
"""

from sqlalchemy import Column, Integer, String, DateTime, ForeignKey
from sqlalchemy.orm import relationship

from datetime import datetime

from app.db import Base


class Dogovor(Base):
    __tablename__ = "dogovory"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(String(100), nullable=False, comment="Номер договора")
    contractor_name = Column(String(255), comment="Название подрядчика")
    contractor_branch = Column(String(50), comment="Отделение подрядчика")
    contractor_email = Column(String(100), comment="Email подрядчика")
    nds_rate_id = Column(Integer, ForeignKey("nds_rates.id"), comment="Ставка НДС")
    created_at = Column(DateTime, default=datetime.utcnow)

    nds_rate = relationship("NdsRate")
    smetas = relationship("Smeta", back_populates="dogovor")

    def __repr__(self):
        return f"<Dogovor(number='{self.number}')>"
