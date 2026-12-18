"""
Модель Согласования сметы
"""

from sqlalchemy import Column, Integer, String, Date, ForeignKey, Index
from sqlalchemy.orm import relationship

from app.db import Base


class SmetaApproval(Base):
    __tablename__ = "smeta_approvals"

    id = Column(Integer, primary_key=True, index=True)
    smeta_id = Column(Integer, ForeignKey("smeta.id"), nullable=False)
    approval_number = Column(String(50), comment="Номер согласования (буквенно-цифровой)")
    received_date = Column(Date, comment="Дата поступления согласования")
    approved_date = Column(Date, nullable=True, comment="Дата фактического согласования")

    smeta = relationship("Smeta", back_populates="approvals")
    __table_args__ = (Index("idx_smeta_approval_smeta", "smeta_id"),)

    def __repr__(self):
        return f"<SmetaApproval(number='{self.approval_number}')>"
