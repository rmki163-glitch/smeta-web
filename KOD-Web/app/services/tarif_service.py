"""
Сервис для работы с тарифом (поиск с фильтрами)
"""

import re
from typing import List

from sqlalchemy.orm import Session
from sqlalchemy import or_, and_, exists, false as sqlalchemy_false, func

from app.models import Tarif, TarifVersion


def _active_only(query):
    """Исключает позиции архивных баз расценок из каталога и поиска."""
    archived = exists().where(
        and_(
            TarifVersion.id == Tarif.version_id,
            TarifVersion.is_archived.is_(True),
        )
    )
    return query.filter(~archived)


def active_tarif_query(db: Session):
    """Запрос по актуальным (не архивным) позициям каталога."""
    return _active_only(db.query(Tarif))


def _smeta_lower(field):
    """Регистронезависимое сравнение с учётом кириллицы (func.smeta_lower)."""
    return func.smeta_lower(field)


def _like_ci(field, term: str):
    """Регистронезависимый LIKE по подстроке (кириллица — через smeta_lower)."""
    return _smeta_lower(field).like(f"%{(term or '').strip()}%".lower())


def _contract_variants(contract_number: str) -> set:
    """Варианты написания номера договора для надёжного сопоставления с тарифом.

    Номера в справочнике и в договорах могут отличаться приписками в конце:
    «№01/846 от 21.09.2021г.» в договоре и «№01/846 от 21.09.2021» в тарифе.
    Отрезаем хвостовые «года», «г.», «г», точки и пробелы и ищем по всем вариантам.
    """
    if not contract_number:
        return set()

    def normalize(value: str) -> str:
        value = value.strip()
        value = re.sub(r"(?:\s*(?:года|г\.|г)\s*)+$", "", value, flags=re.IGNORECASE)
        return value.rstrip(" .").strip()

    variants = {contract_number.strip()}
    for value in list(variants):
        normalized = normalize(value)
        if not normalized:
            continue
        variants.add(normalized)
    return variants


def get_unique_categories(db: Session) -> list:
    """Возвращает отсортированный список уникальных категорий"""
    results = _active_only(db.query(Tarif.category)).distinct().all()
    return sorted([r[0] for r in results if r[0]])


def get_unique_categories_by_contract(db: Session, contract_number: str) -> list:
    """Возвращает категории ТОЛЬКО для конкретного договора (или все, если пусто)"""
    if not contract_number:
        return get_unique_categories(db)

    variants = _contract_variants(contract_number)
    if not variants:
        return []

    results = (
        _active_only(db.query(Tarif.category))
        .filter(Tarif.contract_number.in_(variants))
        .distinct()
        .all()
    )
    return sorted([r[0] for r in results if r[0]])


def get_unique_contract_numbers(db: Session) -> list:
    """Все непустые номера договоров активного каталога (для фильтра «№ договора»)."""
    results = (
        _active_only(
            db.query(Tarif.contract_number)
            .filter(Tarif.contract_number.isnot(None))
            .filter(Tarif.contract_number != "")
        )
        .distinct()
        .all()
    )
    return sorted([r[0].strip() for r in results if r[0] and r[0].strip()])


def search_tarif(
    db: Session,
    category: str,
    catalog_description: str = None,
    price_from: float = None,
    price_to: float = None,
    price_exact: float = None,
    limit: int = 100,
) -> list:
    """Поиск по тарифу с ограничением на 3 фильтра (без привязки к договору)"""
    query = _active_only(db.query(Tarif))
    filters_count = 0

    if category and category.strip():
        query = query.filter(Tarif.category == category.strip())
        filters_count += 1

    if catalog_description and catalog_description.strip():
        query = query.filter(
            or_(
                _like_ci(Tarif.catalog_description, catalog_description),
                _like_ci(Tarif.description, catalog_description),
            )
        )
        filters_count += 1

    if price_exact is not None and price_exact > 0:
        query = query.filter(Tarif.price == price_exact)
        filters_count += 1
    else:
        if price_from is not None and price_from >= 0:
            query = query.filter(Tarif.price >= price_from)
            filters_count += 1
        if price_to is not None and price_to > 0:
            query = query.filter(Tarif.price <= price_to)
            filters_count += 1

    if filters_count > 3:
        raise ValueError("Можно использовать не более 3 фильтров одновременно")

    return query.order_by(Tarif.id).limit(limit).all()


def search_tarif_by_contract(
    db: Session,
    contract_number: str,
    category: str,
    catalog_description: str,
    description: str = None,
    price_from: float = None,
    price_to: float = None,
    price_exact: float = None,
    limit: int = 100,
    catalog_group_codes: list = None,
) -> List[Tarif]:
    """Поиск по тарифу с жёсткой фильтрацией по конкретному договору.

    catalog_group_codes — группы доступа заказчика (п.B6 ТЗ 27.12): если
    заданы, показываются только позиции этих групп; если пусто/None —
    фильтра по группе нет (заказчик без групп).
    """
    query = _active_only(db.query(Tarif))

    if catalog_group_codes:
        query = query.filter(Tarif.catalog_group.in_(catalog_group_codes))

    variants = _contract_variants(contract_number)
    if variants:
        query = query.filter(Tarif.contract_number.in_(variants))
    else:
        query = query.filter(sqlalchemy_false())

    if category and category.strip():
        query = query.filter(Tarif.category == category.strip())
    if catalog_description and catalog_description.strip():
        query = query.filter(_like_ci(Tarif.catalog_description, catalog_description))
    if description and description.strip():
        query = query.filter(_like_ci(Tarif.description, description))
    if price_from is not None:
        query = query.filter(Tarif.price >= price_from)
    if price_to is not None:
        query = query.filter(Tarif.price <= price_to)
    if price_exact is not None:
        query = query.filter(Tarif.price == price_exact)

    return query.order_by(Tarif.id).limit(limit).all()
