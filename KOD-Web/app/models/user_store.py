"""
Доступ инженеров к магазинам (заказчикам).

Пустой список у инженера означает «все магазины» — ограничение включается,
как только менеджер или администратор отметит хотя бы один магазин.
"""

from sqlalchemy import Column, ForeignKey, Integer, UniqueConstraint

from app.db import Base


class UserStore(Base):
    __tablename__ = "user_stores"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    zakazchik_id = Column(Integer, ForeignKey("zakazchiki.id", ondelete="CASCADE"),
                          nullable=False, index=True)

    __table_args__ = (UniqueConstraint("user_id", "zakazchik_id", name="ux_user_store"),)
