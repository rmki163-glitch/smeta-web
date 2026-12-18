"""
Модель Ставки НДС
"""

from sqlalchemy import Column, Integer, String, Numeric, Date

from app.db import Base


class NdsRate(Base):
    __tablename__ = "nds_rates"

    id = Column(Integer, primary_key=True, index=True)
    rate = Column(Numeric(5, 2), nullable=False, comment="Ставка НДС: 0, 7, 20")
    description = Column(String(50), comment="Описание")
    valid_from = Column(Date, comment="Действительна с")
    valid_to = Column(Date, nullable=True, comment="Действительна до")

    def __repr__(self):
        return f"<NdsRate(rate={self.rate})>"
