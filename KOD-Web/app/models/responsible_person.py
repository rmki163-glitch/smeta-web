"""
Модель Ответственного лица
"""

from sqlalchemy import Column, Integer, String, ForeignKey
from sqlalchemy.orm import relationship

from app.db import Base


class ResponsiblePerson(Base):
    __tablename__ = "responsible_persons"

    id = Column(Integer, primary_key=True, index=True)
    zakazchik_id = Column(Integer, ForeignKey("zakazchiki.id"), nullable=False)
    full_name = Column(String(255), comment="ФИО")
    position = Column(String(100), comment="Должность")
    phone = Column(String(50), comment="Телефон")
    email = Column(String(100), comment="Email")

    zakazchik = relationship("Zakazchik", back_populates="responsible_persons")

    def __repr__(self):
        return f"<ResponsiblePerson(full_name='{self.full_name}')>"
