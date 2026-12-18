"""
Магазины (заказчики), доступные инженеру.

Пустой набор привязок = без ограничений: инженер видит и создаёт сметы по всем
магазинам. Как только менеджер или администратор отмечает магазины, инженеру
доступны только они.
"""

from sqlalchemy.orm import Session

from app.models import ROLE_ENGINEER, User, UserStore, Zakazchik


def assigned_store_ids(db: Session, user_id: int) -> list[int]:
    return [
        row[0]
        for row in db.query(UserStore.zakazchik_id)
        .filter(UserStore.user_id == user_id)
        .all()
    ]


def allowed_store_ids(db: Session, user: User | None) -> set[int] | None:
    """None — ограничений нет; иначе набор доступных магазинов."""
    if user is None or user.role != ROLE_ENGINEER:
        return None
    ids = assigned_store_ids(db, user.id)
    if ids:
        return set(ids)
    return None


def set_engineer_stores(db: Session, user_id: int, store_ids: list[int]) -> int:
    """Заменяет список магазинов инженера. Возвращает итоговое количество."""
    valid_ids = (
        {
            row[0]
            for row in db.query(Zakazchik.id).filter(Zakazchik.id.in_(store_ids)).all()
        }
        if store_ids
        else set()
    )
    db.query(UserStore).filter(UserStore.user_id == user_id).delete(
        synchronize_session=False
    )
    for store_id in sorted(valid_ids):
        db.add(UserStore(user_id=user_id, zakazchik_id=store_id))
    db.commit()
    return len(valid_ids)


def store_labels(db: Session) -> list[dict]:
    """Список магазинов для фильтров и настроек доступа."""
    return [
        {
            "id": store.id,
            "label": f"{store.store_code or ''}{store.code} — {store.name}",
        }
        for store in db.query(Zakazchik).order_by(Zakazchik.name).all()
    ]
