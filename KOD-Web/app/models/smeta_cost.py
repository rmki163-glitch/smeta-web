from sqlalchemy import Column, Integer, String, Numeric, Float, ForeignKey, Date, Index
from sqlalchemy.orm import relationship

from app.db import Base


class SmetaCost(Base):
    __tablename__ = "smeta_costs"

    id = Column(Integer, primary_key=True, index=True)
    smeta_id = Column(Integer, ForeignKey("smeta.id"), nullable=False)
    sort_order = Column(Integer, default=0, comment="Порядок сортировки")

    # Основные поля
    item_type = Column(String(20), comment="Вид расхода: material/work")
    name = Column(String(200), nullable=True, comment="Наименование расхода")
    unit = Column(String(50), nullable=True, comment="Ед. измерения")
    quantity = Column(Numeric(15, 3), nullable=True, comment="Количество")
    amount = Column(Numeric(15, 2), comment="Сумма с НДС")
    base_price = Column(Numeric(15, 2), default=0, comment="Базовая цена (из тарифа)")
    coefficient = Column(Float, default=1.6, server_default="1.6", comment="Коэффициент материала")
    smeta_item_id = Column(Integer, nullable=True,
                           comment="Связанная позиция сметы (для автосинхронизации)")

    # Оплата
    payment_type = Column(String(20), comment="Оплата: cash/non_cash")
    bank_account_number = Column(String(50), nullable=True, comment="№ счёта")
    bank_account_date = Column(Date, nullable=True, comment="Дата счёта")

    smeta = relationship("Smeta", back_populates="costs")
    __table_args__ = (Index("idx_smeta_cost_smeta", "smeta_id"),)

    def __repr__(self):
        return f"<SmetaCost(name='{self.name}', amount={self.amount})>"
