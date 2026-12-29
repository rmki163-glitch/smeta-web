"""Автозаполнение справочников при первой пустой базе (п.5 ТЗ).

Создаёт базовые записи НДС, единиц измерения и типов работ, если таблицы пусты.
Идемпотентно: вызываете сколько угодно раз — ничего не дублирует.
"""

from sqlalchemy.orm import Session

from app.models import NdsRate, Unit, WorkType

NDS_RATES = [
    (0, "0% (Без НДС)"),
    (7, "7%"),
    (20, "20%"),
]

UNITS = [
    "Штуки", "м2", "м", "м3", "кг", "час", "комплект", "услуга", "литр", "тонна", "смена",
]

WORK_TYPES = [
    ("СМР", "Строительно-монтажные работы"),
    ("ИНЖ", "Работы по инженерии"),
    ("ЭЛР", "Электромонтажные работы"),
    ("ДЕМ", "Демонтажные работы"),
]


def _seed_nds(db: Session) -> int:
    if db.query(NdsRate).count() > 0:
        return 0
    for rate, description in NDS_RATES:
        db.add(NdsRate(rate=rate, description=description))
    db.flush()
    return len(NDS_RATES)


def _seed_units(db: Session) -> int:
    if db.query(Unit).count() > 0:
        return 0
    for name in UNITS:
        db.add(Unit(name=name))
    db.flush()
    return len(UNITS)


def _seed_work_types(db: Session) -> int:
    if db.query(WorkType).count() > 0:
        return 0
    for code, name in WORK_TYPES:
        db.add(WorkType(code=code, name=name))
    db.flush()
    return len(WORK_TYPES)


def seed_reference_data(db: Session) -> dict:
    """Заполняет пустые справочники. Возвращает число созданных записей по разделам."""
    result = {
        "nds_rates": _seed_nds(db),
        "units": _seed_units(db),
        "work_types": _seed_work_types(db),
    }
    if any(result.values()):
        db.commit()
    return result
