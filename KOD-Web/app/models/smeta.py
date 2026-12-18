"""
Модель Сметы
"""

from sqlalchemy import (Column, Integer, String, Numeric, Float, DateTime, Text,
                        Boolean, ForeignKey, Index, func)
from sqlalchemy.orm import relationship

from app.db import Base


class Smeta(Base):
    __tablename__ = "smeta"

    id = Column(Integer, primary_key=True, index=True)
    zakazchik_id = Column(Integer, ForeignKey("zakazchiki.id"), nullable=False)
    work_type_id = Column(Integer, ForeignKey("work_types.id"), nullable=False)
    sequential_number = Column(Integer, nullable=True,
                               comment="Порядковый номер (присваивается при согласовании)")
    dogovor_id = Column(Integer, ForeignKey("dogovory.id"), nullable=True, comment="ID договора")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True,
                        comment="Автор сметы (инженер видит только свои)")

    # Шапка сметы
    object_name = Column(String(255), comment="Наименование объекта")
    object_address = Column(String(500), comment="Адрес объекта")
    work_name = Column(String(500), comment="Наименование работ")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="Дата составления")
    status = Column(String(20), default="draft", comment="Статус")

    # Итоги (пересчитываются автоматически)
    total_material = Column(Numeric(15, 2), default=0)
    total_work = Column(Numeric(15, 2), default=0)
    total_without_nds = Column(Numeric(15, 2), default=0)
    nds_amount = Column(Numeric(15, 2), default=0)
    total_with_nds = Column(Numeric(15, 2), default=0)
    note = Column(Text, nullable=True, comment="Примечание")
    material_coefficient = Column(Float, default=1.6, server_default="1.6",
                                  comment="Коэффициент материалов сметы (1.00–5.00)")
    is_locked = Column(Boolean, nullable=False, default=False, server_default="0",
                       comment="Смета составлена по архивной базе расценок — только просмотр")
    is_imported = Column(Boolean, nullable=False, default=False, server_default="0",
                         comment="Смета импортирована администратором — видна и редактируема инженерами магазина")

    # Связи
    zakazchik = relationship("Zakazchik", back_populates="smetas")
    work_type = relationship("WorkType", back_populates="smetas")

    dogovor = relationship("Dogovor", back_populates="smetas")
    author = relationship("User", foreign_keys=[created_by])
    items = relationship("SmetaItem", back_populates="smeta", cascade="all, delete-orphan")
    approvals = relationship("SmetaApproval", back_populates="smeta", cascade="all, delete-orphan")
    costs = relationship("SmetaCost", back_populates="smeta", cascade="all, delete-orphan")

    __table_args__ = (
        Index("idx_smeta_dogovor", "dogovor_id"),
        Index("idx_smeta_created_by", "created_by"),
    )

    @property
    def full_number(self) -> str:
        """Формирует полный номер сметы: СМ013/СМР001"""
        store_code = (self.zakazchik.store_code or "") if self.zakazchik else ""
        zakazchik_code = self.zakazchik.code if self.zakazchik else ""
        work_type_code = self.work_type.code if self.work_type else ""

        if self.sequential_number is None:
            return f"{store_code}{zakazchik_code}/{work_type_code}---"
        return f"{store_code}{zakazchik_code}/{work_type_code}{self.sequential_number:03d}"

    def __repr__(self):
        return f"<Smeta(id={self.id}, number='{self.full_number}')>"
