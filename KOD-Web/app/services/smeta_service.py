"""
Сервис для работы со сметами.

Бизнес-правила (уточнение от 14.09.2026):
  - В общей смете (вкладка «Работы и материалы») вносятся ТОЛЬКО работы.
  - Материалы вносятся во вкладке «Расходы» (базовая цена ниже) и попадают
    в общую смету автоматически с коэффициентом (цена в смете = база × коэф).
  - Итог каждой позиции = кол-во × цена.

Исправление от 08.10.2026: сумма расхода (cost.amount) хранится БЕЗ наценки,
поэтому итог позиции сметы для материала восстанавливается как
кол-во × базовая цена × коэффициент.
"""

from datetime import date

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.models import Smeta, SmetaItem, Tarif, Zakazchik, WorkType, Dogovor
from app.models.smeta_cost import SmetaCost
from app.services.smeta_cost_service import sync_material_cost

# Коэффициент материалов по умолчанию (используется как запасной)
_DEFAULT_COEFFICIENT = 1.6


def get_all_smetas(db: Session) -> list:
    """Получает список всех смет с подгруженными позициями."""
    return db.query(Smeta).options(joinedload(Smeta.items)).all()


def get_smeta_by_id(db: Session, smeta_id: int) -> Smeta:
    """Получает одну смету по ID со всеми связями."""
    return (
        db.query(Smeta)
        .options(
            joinedload(Smeta.items),
            joinedload(Smeta.work_type),
            joinedload(Smeta.dogovor),
        )
        .filter(Smeta.id == smeta_id)
        .first()
    )


def get_smeta_totals_dict(db: Session, smeta_id: int) -> dict:
    """Итоги сметы в виде словаря (для AJAX-ответов)."""
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return {}
    return {
        "total_material": float(smeta.total_material or 0),
        "total_work": float(smeta.total_work or 0),
        "total_without_nds": float(smeta.total_without_nds or 0),
        "nds_amount": float(smeta.nds_amount or 0),
        "total_with_nds": float(smeta.total_with_nds or 0),
        "material_coefficient": float(smeta.material_coefficient or 1.6),
    }


def _linked_cost_amounts(db: Session, smeta_id: int) -> dict:
    """Карта: smeta_item_id → сумма позиции сметы С коэффициентом наценки.

    Сумма расхода (cost.amount) хранится без наценки (это фактические затраты),
    поэтому итог для сметы пересчитывается: кол-во × базовая цена × коэффициент.
    """
    rows = (
        db.query(
            SmetaCost.smeta_item_id,
            SmetaCost.quantity,
            SmetaCost.base_price,
            SmetaCost.coefficient,
        )
        .filter(
            SmetaCost.smeta_id == smeta_id,
            SmetaCost.item_type == "material",
            SmetaCost.smeta_item_id.isnot(None),
        )
        .all()
    )
    result = {}
    for item_id, quantity, base_price, coefficient in rows:
        coef = float(coefficient) if coefficient else _DEFAULT_COEFFICIENT
        if coef <= 0:
            coef = _DEFAULT_COEFFICIENT
        result[item_id] = round(
            float(quantity or 0) * float(base_price or 0) * coef, 2
        )
    return result


def _item_total(item: SmetaItem, linked_amounts: dict) -> float:
    """Итог позиции: для материалов из «Расходов» берётся сумма с коэффициентом,
    для остальных — кол-во × цена."""
    if item.id in linked_amounts:
        return round(linked_amounts[item.id], 2)
    return round(
        float(item.quantity or 0) * float(item.price or 0), 2
    )


def create_smeta(
    db: Session,
    zakazchik_id: int,
    work_type_id: int,
    dogovor_id: int,
    object_name: str,
    object_address: str = None,
    work_name: str = None,
    created_date: date = None,
    note: str = None,
    created_by: int = None,
) -> Smeta:
    """Создает новую смету. Номер присваивается позже, при согласовании."""
    from app.services.settings_service import get_setting

    try:
        default_coef = float(get_setting(db, "default_material_coefficient", "1.6"))
    except (TypeError, ValueError):
        default_coef = 1.6

    if db.get(Zakazchik, zakazchik_id) is None:
        raise ValueError(f"Заказчик с id={zakazchik_id} не найден")
    if db.get(WorkType, work_type_id) is None:
        raise ValueError(f"Тип работ с id={work_type_id} не найден")
    if db.get(Dogovor, dogovor_id) is None:
        raise ValueError(f"Договор с id={dogovor_id} не найден")

    new_smeta = Smeta(
        zakazchik_id=zakazchik_id,
        work_type_id=work_type_id,
        dogovor_id=dogovor_id,
        sequential_number=None,
        object_name=object_name,
        object_address=object_address,
        work_name=work_name,
        created_at=created_date or date.today(),
        note=note,
        status="draft",
        material_coefficient=default_coef,
        created_by=created_by,
    )
    db.add(new_smeta)
    db.commit()
    db.refresh(new_smeta)
    return new_smeta


def delete_smeta(db: Session, smeta_id: int) -> bool:
    """Удалить смету из базы данных"""
    smeta = db.query(Smeta).filter(Smeta.id == smeta_id).first()
    if not smeta:
        return False
    db.delete(smeta)
    db.commit()
    return True


def update_note(db: Session, smeta_id: int, note: str) -> bool:
    """Обновить примечание к смете"""
    smeta = db.query(Smeta).filter(Smeta.id == smeta_id).first()
    if not smeta:
        return False
    smeta.note = note
    db.commit()
    return True


def update_header(db: Session, smeta_id: int, fields: dict) -> Smeta:
    """Частичное обновление шапки сметы (PATCH /smeta/{id}/header).

    Разрешённые поля: object_name, object_address, work_name, note,
    created_at (ISO-строка), zakazchik_id, dogovor_id, work_type_id.
    """
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        raise ValueError(f"Смета с id={smeta_id} не найдена")

    allowed = {
        "object_name", "object_address", "work_name", "note",
        "created_at", "zakazchik_id", "dogovor_id", "work_type_id",
    }

    related_models = {
        "zakazchik_id": Zakazchik,
        "dogovor_id": Dogovor,
        "work_type_id": WorkType,
    }
    related_labels = {
        "zakazchik_id": "Заказчик",
        "dogovor_id": "Договор",
        "work_type_id": "Тип работ",
    }

    for key, value in fields.items():
        if key not in allowed:
            continue

        if key == "created_at":
            try:
                smeta.created_at = date.fromisoformat(str(value)[:10])
            except (TypeError, ValueError):
                continue
        elif key in related_models:
            try:
                new_id = int(value)
            except (TypeError, ValueError):
                continue
            if db.get(related_models[key], new_id) is None:
                raise ValueError(f"{related_labels[key]} с id={new_id} не найден")
            setattr(smeta, key, new_id)
        else:
            setattr(smeta, key, str(value) if value is not None else None)

    db.commit()
    db.refresh(smeta)
    _recalculate_smeta_totals(db, smeta_id)
    db.refresh(smeta)
    return smeta


def _recalculate_smeta_totals(db: Session, smeta_id: int) -> None:
    """Пересчитывает итоги сметы на основе её позиций с учётом ставки НДС договора.

    Итог каждой позиции = кол-во × цена. Для материалов, заведённых через
    «Расходы», сумма берётся с коэффициентом наценки (см. _linked_cost_amounts).
    """
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return None

    items = db.query(SmetaItem).filter(SmetaItem.smeta_id == smeta_id).all()
    linked_amounts = _linked_cost_amounts(db, smeta_id)

    total_work = 0.0
    total_material = 0.0

    for item in items:
        new_total = _item_total(item, linked_amounts)

        if float(item.total_without_nds or 0) != new_total:
            item.total_without_nds = new_total

        if item.item_type == "work":
            total_work += new_total
        else:
            total_material += new_total

    total_without_nds = round(total_work + total_material, 2)

    # НДС: из ставки договора, по умолчанию 7%
    nds_percent = 0.07
    if smeta.dogovor and smeta.dogovor.nds_rate:
        try:
            nds_percent = float(smeta.dogovor.nds_rate.rate) / 100.0
        except (TypeError, ValueError):
            pass

    nds_amount = round(total_without_nds * nds_percent, 2)
    total_with_nds = round(total_without_nds + nds_amount, 2)

    smeta.total_work = total_work
    smeta.total_material = total_material
    smeta.total_without_nds = total_without_nds
    smeta.nds_amount = nds_amount
    smeta.total_with_nds = total_with_nds
    db.commit()
    return None


def recalculate_dogovor_smetas(db: Session, dogovor_id: int) -> int:
    """Пересчитывает итоги всех смет договора (например, после смены ставки НДС)."""
    smeta_ids = [
        row[0]
        for row in db.query(Smeta.id).filter(Smeta.dogovor_id == dogovor_id).all()
    ]
    for smeta_id in smeta_ids:
        _recalculate_smeta_totals(db, smeta_id)
    return len(smeta_ids)


def _ensure_not_material(db: Session, item: SmetaItem) -> None:
    """Материалы редактируются только во вкладке «Расходы»."""
    if item is None:
        return
    linked = db.query(SmetaCost).filter(SmetaCost.smeta_item_id == item.id).first()
    if item.item_type == "material" or linked:
        raise ValueError(
            "Материал редактируется во вкладке «Расходы». В общей смете вносятся только работы."
        )


def add_item_from_tarif(
    db: Session,
    smeta_id: int,
    tarif_item_id: int,
    quantity: float,
    item_type: str = "work",
) -> SmetaItem:
    """Добавляет позицию из тарифа в смету и делает исторический снимок.

    В общую смету из тарифа добавляются только РАБОТЫ. Материалы вносятся
    во вкладке «Расходы» — они попадают в смету автоматически с коэффициентом.
    """
    tarif_item = db.query(Tarif).filter(Tarif.id == tarif_item_id).first()
    if not tarif_item:
        raise ValueError(f"Тарифная позиция с id={tarif_item_id} не найдена")

    max_order = (
        db.query(func.max(SmetaItem.sort_order))
        .filter(SmetaItem.smeta_id == smeta_id)
        .scalar()
        or 0
    )

    price = float(tarif_item.price or 0)
    qty = float(quantity or 0)
    total = round(price * qty, 2)

    new_item = SmetaItem(
        smeta_id=smeta_id,
        is_from_tarif=True,
        tarif_item_id=tarif_item_id,
        item_type="work",  # из тарифа — всегда работа
        catalog_line=tarif_item.catalog_line,
        contractor_name=tarif_item.contractor_name,
        contractor_branch=tarif_item.contractor_branch,
        contract_number=tarif_item.contract_number,
        contractor_email=tarif_item.contractor_email,
        category=tarif_item.category,
        description=tarif_item.description,
        catalog_description=tarif_item.catalog_description,
        lm_code=tarif_item.lm_code,
        supplier_article=tarif_item.supplier_article,
        service_without_article=tarif_item.service_without_article,
        price=price,
        currency=tarif_item.currency or "RUR",
        unit=tarif_item.unit,
        nds_rate=tarif_item.nds_rate or "7",
        quantity=qty,
        total_without_nds=total,
        sort_order=max_order + 1,
    )

    db.add(new_item)
    db.commit()
    db.refresh(new_item)
    _recalculate_smeta_totals(db, smeta_id)
    return new_item


def add_manual_item(
    db: Session,
    smeta_id: int,
    description: str,
    price: float = None,
    unit: str = None,
    quantity: float = 0,
    item_type: str = "work",
) -> SmetaItem:
    """Добавляет в смету позицию, вписанную пользователем вручную (только работы)."""
    max_order = (
        db.query(func.max(SmetaItem.sort_order))
        .filter(SmetaItem.smeta_id == smeta_id)
        .scalar()
        or 0
    )
    qty = float(quantity or 0)
    prc = float(price or 0)
    total = round(qty * prc, 2)

    new_item = SmetaItem(
        smeta_id=smeta_id,
        is_from_tarif=False,
        tarif_item_id=None,
        item_type="work",  # вручную — всегда работа
        catalog_line=None,
        description=description.strip(),
        price=prc,
        unit=unit,
        quantity=qty,
        total_without_nds=total,
        currency="RUR",
        nds_rate="7",
        sort_order=max_order + 1,
    )
    db.add(new_item)
    db.commit()
    db.refresh(new_item)
    _recalculate_smeta_totals(db, smeta_id)
    return new_item


def delete_item(db: Session, item_id: int) -> bool:
    """Удаляет позицию-работу из сметы и обновляет итоговые бюджеты.

    Материалы удаляются во вкладке «Расходы» (вместе со строкой расхода).
    """
    item = db.query(SmetaItem).filter(SmetaItem.id == item_id).first()
    _ensure_not_material(db, item)
    if item:
        smeta_id = item.smeta_id
        db.delete(item)
        db.commit()
        _recalculate_smeta_totals(db, smeta_id)
        return True
    return False


def update_item(
    db: Session,
    item_id: int,
    description: str,
    price: float = None,
    unit: str = None,
    quantity: float = 0,
    item_type: str = "work",
) -> bool:
    """Обновляет параметры конкретной строки-работы сметы."""
    item = db.query(SmetaItem).filter(SmetaItem.id == item_id).first()
    _ensure_not_material(db, item)
    if item:
        item.description = description.strip()
        item.price = float(price or 0)
        item.unit = unit
        item.quantity = float(quantity or 0)
        item.item_type = "work"
        item.total_without_nds = round(item.price * item.quantity, 2)
        db.commit()
        _recalculate_smeta_totals(db, item.smeta_id)
        return True
    return False


def patch_item(db: Session, item_id: int, fields: dict) -> SmetaItem:
    """Частичное обновление позиции-работы (PATCH /smeta/{id}/items/{item_id})."""
    item = db.get(SmetaItem, item_id)
    if item is None:
        raise ValueError(f"Позиция с id={item_id} не найдена")
    _ensure_not_material(db, item)

    if "description" in fields and fields["description"] is not None:
        item.description = str(fields["description"]).strip()

    if "price" in fields:
        try:
            item.price = float(fields["price"] or 0)
        except (TypeError, ValueError):
            pass

    if "quantity" in fields:
        try:
            item.quantity = float(fields["quantity"] or 0)
        except (TypeError, ValueError):
            pass

    if "unit" in fields and fields["unit"]:
        item.unit = str(fields["unit"])

    item.total_without_nds = round(
        float(item.quantity or 0) * float(item.price or 0), 2
    )

    db.commit()
    _recalculate_smeta_totals(db, item.smeta_id)
    db.refresh(item)
    return item


def set_material_coefficient(db: Session, smeta_id: int, coefficient: float, apply_all=True):
    """Устанавливает коэффициент материалов сметы (вкладка «Расходы»).

    apply_all=True — «Применить ко всем материалам»: коэффициент записывается
    в каждый расход-материал, суммы и связанные позиции общей сметы
    пересчитываются (цена в смете = база × новый коэффициент).
    """
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        raise ValueError(f"Смета с id={smeta_id} не найдена")

    coef = max(1.0, min(5.0, float(coefficient or 1.6)))
    smeta.material_coefficient = coef

    if apply_all:
        costs = (
            db.query(SmetaCost)
            .filter(SmetaCost.smeta_id == smeta_id, SmetaCost.item_type == "material")
            .all()
        )
        for cost in costs:
            cost.coefficient = coef
            sync_material_cost(db, cost)

    db.commit()
    _recalculate_smeta_totals(db, smeta_id)
    db.refresh(smeta)
    return smeta


def assign_smeta_number(db: Session, smeta_id: int, custom_number: int = None) -> Smeta:
    """Присваивает номер сметы (авто или ручной) и переводит её в статус «Согласована»."""
    smeta = db.query(Smeta).filter(Smeta.id == smeta_id).first()
    if not smeta:
        raise ValueError(f"Смета с id={smeta_id} не найдена")

    if custom_number is not None and custom_number > 0:
        duplicate = (
            db.query(Smeta)
            .filter(
                Smeta.zakazchik_id == smeta.zakazchik_id,
                Smeta.work_type_id == smeta.work_type_id,
                Smeta.sequential_number == custom_number,
                Smeta.id != smeta.id,
            )
            .first()
        )
        if duplicate:
            raise ValueError(
                f"Номер {custom_number:03d} уже присвоен смете «{duplicate.full_number}»"
            )
        smeta.sequential_number = custom_number
    else:
        max_seq = db.query(func.max(Smeta.sequential_number)).scalar()
        new_num = (max_seq or 0) + 1
        smeta.sequential_number = new_num

    smeta.status = "approved"
    db.commit()
    db.refresh(smeta)
    return smeta
