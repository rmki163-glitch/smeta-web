"""Сервис «Группы доступа каталога» (п.B3-B6 ТЗ 27.12).

Справочник кодов catalog_group тарифа и их связь с заказчиками.
Все выборки позиций — только активная версия тарифа (active_tarif_query).
"""

from sqlalchemy import func, and_, exists
from sqlalchemy.orm import Session

from app.models import CatalogGroup, Tarif, TarifVersion, ZakazchikCatalogGroup, Zakazchik


def get_all_groups(db: Session, only_active: bool = False) -> list:
    query = db.query(CatalogGroup)
    if only_active:
        query = query.filter(CatalogGroup.is_active.is_(True))
    return query.order_by(CatalogGroup.code).all()


def get_group_by_code(db: Session, code: str) -> CatalogGroup | None:
    return db.query(CatalogGroup).filter(CatalogGroup.code == (code or "").strip()).first()


def get_or_create_group(db: Session, code: str, name: str | None = None) -> CatalogGroup:
    """Находит группу по коду или создаёт (идемпотентно)."""
    code = (code or "").strip()
    if not code:
        raise ValueError("Код группы не может быть пустым")
    group = get_group_by_code(db, code)
    if group is None:
        group = CatalogGroup(code=code, name=(name or "").strip() or None, is_active=True)
        db.add(group)
        db.flush()
    elif name and not group.name:
        group.name = name.strip()
    return group


def ensure_groups_from_tarif(db: Session) -> list:
    """Создаёт отсутствующие группы из DISTINCT catalog_group АКТИВНОЙ версии.

    Возвращает список созданных групп (для уведомления п.B7).
    """
    archived = exists().where(
        and_(
            TarifVersion.id == Tarif.version_id,
            TarifVersion.is_archived.is_(True),
        )
    )
    codes = [
        r[0]
        for r in db.query(Tarif.catalog_group)
        .filter(Tarif.catalog_group.isnot(None))
        .filter(func.trim(Tarif.catalog_group) != "")
        .filter(~archived)
        .distinct()
        .all()
    ]
    created = []
    for code in codes:
        code = (code or "").strip()
        if not code:
            continue
        if get_group_by_code(db, code) is None:
            created.append(get_or_create_group(db, code))
    if created:
        db.commit()
    return created


def get_zakazchik_groups(db: Session, zakazchik_id: int) -> list:
    """Активные группы заказчика (сортировка по коду)."""
    return (
        db.query(CatalogGroup)
        .join(ZakazchikCatalogGroup, ZakazchikCatalogGroup.catalog_group_id == CatalogGroup.id)
        .filter(
            ZakazchikCatalogGroup.zakazchik_id == zakazchik_id,
            CatalogGroup.is_active.is_(True),
        )
        .order_by(CatalogGroup.code)
        .all()
    )


def get_zakazchik_group_codes(db: Session, zakazchik_id: int) -> list:
    """Коды групп заказчика (для IN-фильтра тарифа и ключа кэша)."""
    return [g.code for g in get_zakazchik_groups(db, zakazchik_id)]


def set_zakazchik_groups(db: Session, zakazchik_id: int, group_ids: list) -> None:
    """Атомарное сохранение привязок: удалить лишние, добавить выбранные."""
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if zakazchik is None:
        raise ValueError(f"Заказчик с id={zakazchik_id} не найден")
    wanted = {int(gid) for gid in (group_ids or [])}
    current = {
        row.catalog_group_id
        for row in db.query(ZakazchikCatalogGroup)
        .filter(ZakazchikCatalogGroup.zakazchik_id == zakazchik_id)
        .all()
    }
    for gid in current - wanted:
        db.query(ZakazchikCatalogGroup).filter(
            ZakazchikCatalogGroup.zakazchik_id == zakazchik_id,
            ZakazchikCatalogGroup.catalog_group_id == gid,
        ).delete()
    for gid in wanted - current:
        group = db.get(CatalogGroup, gid)
        if group is None:
            continue
        db.add(ZakazchikCatalogGroup(zakazchik_id=zakazchik_id, catalog_group_id=gid))
    db.commit()


def groups_usage(db: Session) -> dict:
    """Для страницы справочника: число позиций тарифа (активная версия) и
    привязанные заказчики по каждой группе."""
    archived = exists().where(
        and_(
            TarifVersion.id == Tarif.version_id,
            TarifVersion.is_archived.is_(True),
        )
    )
    counts = dict(
        db.query(Tarif.catalog_group, func.count(Tarif.id))
        .filter(Tarif.catalog_group.isnot(None))
        .filter(func.trim(Tarif.catalog_group) != "")
        .filter(~archived)
        .group_by(Tarif.catalog_group)
        .all()
    )
    links = (
        db.query(ZakazchikCatalogGroup.catalog_group_id, Zakazchik)
        .join(Zakazchik, Zakazchik.id == ZakazchikCatalogGroup.zakazchik_id)
        .all()
    )
    zak_by_group: dict = {}
    for group_id, zak in links:
        zak_by_group.setdefault(group_id, []).append(zak)
    return {"counts": counts, "zak_by_group": zak_by_group}


def zakazchiki_with_groups(db: Session) -> list:
    """Заказчики, у которых есть хотя бы одна активная группа (по имени)."""
    return (
        db.query(Zakazchik)
        .join(ZakazchikCatalogGroup, ZakazchikCatalogGroup.zakazchik_id == Zakazchik.id)
        .join(CatalogGroup, CatalogGroup.id == ZakazchikCatalogGroup.catalog_group_id)
        .filter(CatalogGroup.is_active.is_(True))
        .distinct()
        .order_by(Zakazchik.name)
        .all()
    )
