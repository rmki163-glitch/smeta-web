"""
Модель Типа работ
"""

from sqlalchemy import Column, Integer, String, Text
from sqlalchemy.orm import relationship

from app.db import Base


class WorkType(Base):
    __tablename__ = "work_types"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(10), unique=True, nullable=False,
                  comment="Код типа работ: СМР, МНР, ЭЛР, ДЕМ")
    name = Column(String(255), nullable=False, comment="Название типа работ")
    description = Column(Text, nullable=True, comment="Описание")

    smetas = relationship("Smeta", back_populates="work_type")

    def __repr__(self):
        return f"<WorkType(code='{self.code}', name='{self.name}')>"
