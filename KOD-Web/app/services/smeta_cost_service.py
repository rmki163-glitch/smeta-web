"""
Сервис для работы со структурой расходов, затрат и расчёта маржинальности сметы.

Бизнес-правила (уточнение от 14.09.2026, исправлено 08.10.2026):
  - Материалы вносятся ТОЛЬКО здесь, в «Расходах»: базовая цена, кол-во, коэффициент.
  - В общую смету материал попадает автоматически:
        Цена в смете  = Цена базовая × Коэффициент (по умолчанию 1.6 — выше, чем в расходах)
        Сумма в смете = Кол-во × Цена базовая × Коэффициент
  - СУММА РАСХОДА (фактические затраты) — БЕЗ коэффициента наценки:
        Сумма расхода = Кол-во × Цена базовая
  - Работы — это фактические расходы; в общую смету они не попадают.
"""

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import List

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.smeta_cost import SmetaCost
from app.models.smeta import Smeta
from app.models.smeta_item import SmetaItem

DEFAULT_COEFFICIENT = 1.6


def get_costs_by_smeta(db: Session, smeta_id: int) -> List[SmetaCost]:
    """Получить все расходы сметы списком объектов."""
    result = (
        db.query(SmetaCost)
        .filter(SmetaCost.smeta_id == smeta_id)
        .order_by(SmetaCost.id)
        .all()
    )
    return result if result else []


def _to_decimal(value="0", default: str = "0") -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sync_material_cost(db: Session, cost: SmetaCost) -> None:
    """Синхронизирует материал: строку расхода и связанную позицию общей сметы.

    Инварианты:
      cost.amount      = qty × base_price                 (расход БЕЗ наценки)
      item.price       = base_price × coefficient        (в смете цена ВЫШЕ, чем в расходах)
      item.total       = cost.amount × coefficient       (сумма в смете С наценкой)
    Если базовая цена не указана, но введена сумма — база вычисляется из суммы:
      base_price = amount / qty                        (сумма расхода — без наценки)
    Позиция в смете создаётся автоматически; при переводе расхода в «Работа»
    или обнулении — связанная позиция удаляется.
    """
    if cost is None or cost.item_type != "material":
        return

    coefficient = float(cost.coefficient or DEFAULT_COEFFICIENT)
    if coefficient <= 0:
        coefficient = DEFAULT_COEFFICIENT
        cost.coefficient = coefficient

    qty = float(cost.quantity or 0)
    base = float(cost.base_price or 0)
    amount = float(cost.amount or 0)

    if qty > 0 and base > 0:
        # Сумма расхода — фактические затраты, БЕЗ коэффициента наценки
        new_amount = round(qty * base, 2)
        cost.amount = _q2(new_amount)
    elif qty > 0 and amount > 0:
        # База вычисляется из введённой суммы (сумма расхода — без наценки)
        base = round(amount / qty, 2)
        cost.base_price = _q2(base)
        cost.amount = _q2(amount)
    else:
        base = 0.0
        cost.base_price = 0

    item = db.get(SmetaItem, cost.smeta_item_id) if cost.smeta_item_id else None

    if qty > 0 and base > 0:
        if item is None:
            max_order = (
                db.query(func.max(SmetaItem.sort_order))
                .filter(SmetaItem.smeta_id == cost.smeta_id)
                .scalar()
                or 0
            )
            item = SmetaItem(
                smeta_id=cost.smeta_id,
                is_from_tarif=False,
                tarif_item_id=None,
                item_type="material",
                currency="RUR",
                nds_rate="7",
                sort_order=max_order + 1,
            )
            db.add(item)
            db.flush()
            cost.smeta_item_id = item.id
        item.description = cost.name
        item.unit = cost.unit
        item.quantity = cost.quantity
        # В смете цена и сумма — С коэффициентом наценки
        item.price = _q2(base * coefficient)
        item.total_without_nds = _q2(float(cost.amount) * coefficient)
    else:
        if item is not None:
            db.delete(item)
            cost.smeta_item_id = None
    return


def add_cost(
    db: Session,
    smeta_id: int,
    item_type: str,
    name: str,
    unit: str,
    quantity: float,
    amount: float,
    payment_type: str,
    bank_account_number: str,
    bank_account_date: date,
    base_price: float,
    coefficient: float,
) -> SmetaCost:
    """Добавить новую позицию расхода.

    Для материала: если задан base_price, сумма считается автоматически
    (qty × base_price, БЕЗ коэффициента); иначе — из введённой суммы.
    Материал сразу попадает в общую смету с коэффициентом.
    """
    smeta = db.get(Smeta, smeta_id)
    if coefficient is None:
        coefficient = (
            float(smeta.material_coefficient or DEFAULT_COEFFICIENT) if smeta else DEFAULT_COEFFICIENT
        )

    max_order = (
        db.query(func.max(SmetaCost.sort_order))
        .filter(SmetaCost.smeta_id == smeta_id)
        .scalar()
        or 0
    )

    new_cost = SmetaCost(
        smeta_id=smeta_id,
        sort_order=max_order + 1,
        item_type=item_type,
        name=name,
        unit=unit,
        quantity=_to_decimal(quantity),
        amount=_to_decimal(amount),
        base_price=_to_decimal(base_price),
        coefficient=float(coefficient),
        payment_type=payment_type,
        bank_account_number=bank_account_number or None,
        bank_account_date=bank_account_date,
    )
    db.add(new_cost)
    db.flush()

    if item_type == "material":
        sync_material_cost(db, new_cost)

    db.commit()
    db.refresh(new_cost)
    return new_cost


def update_cost(
    db: Session,
    cost_id: int,
    item_type: str,
    name: str,
    unit: str,
    quantity: float,
    amount: float,
    payment_type: str,
    bank_account_number: str,
    bank_account_date: date,
) -> bool:
    """Обновить существующую позицию расхода (полная форма — массовая форма).

    Для материала введённая сумма не теряется: если задано количество,
    базовая цена пересчитывается из суммы (amount / qty), как в patch_cost.
    """
    cost = db.get(SmetaCost, cost_id)
    if not cost:
        return False

    cost.item_type = item_type
    cost.name = name
    cost.unit = unit
    cost.quantity = _to_decimal(quantity)
    cost.amount = _to_decimal(amount)
    cost.payment_type = payment_type
    cost.bank_account_number = bank_account_number or None
    cost.bank_account_date = bank_account_date

    if item_type == "material":
        qty = float(cost.quantity or 0)
        if qty > 0 and float(cost.amount or 0) > 0:
            cost.base_price = _q2(float(cost.amount) / qty)
        sync_material_cost(db, cost)
    else:
        _drop_linked_item(db, cost)

    db.commit()
    return True


def _drop_linked_item(db: Session, cost: SmetaCost) -> None:
    """Удаляет позицию общей сметы, связанную с расходом (если была)."""
    if cost.smeta_item_id:
        item = db.get(SmetaItem, cost.smeta_item_id)
        if item:
            db.delete(item)
        cost.smeta_item_id = None
    return


def patch_cost(db: Session, cost_id: int, fields: dict) -> SmetaCost:
    """Частичное обновление расхода (PATCH /smeta/{id}/costs/{cost_id}).

    Поддерживаемые поля: item_type, name, unit, quantity, base_price,
    coefficient, amount, payment_type, bank_account_number, bank_account_date.
    Материалы после сохранения синхронизируются с общей сметой.

    Возвращает обновлённый расход.
    """
    cost = db.get(SmetaCost, cost_id)
    if not cost:
        raise ValueError(f"Расход с id={cost_id} не найден")

    if "item_type" in fields and fields["item_type"] in ("work", "material"):
        cost.item_type = fields["item_type"]

    if "name" in fields and fields["name"] is not None:
        cost.name = str(fields["name"])

    if "unit" in fields and fields["unit"] is not None:
        cost.unit = str(fields["unit"])

    if "quantity" in fields:
        cost.quantity = _to_decimal(fields["quantity"])

    if "base_price" in fields:
        cost.base_price = _to_decimal(fields["base_price"])

    if "coefficient" in fields:
        coef = max(1.0, min(5.0, float(fields["coefficient"] or DEFAULT_COEFFICIENT)))
        cost.coefficient = coef

    if "payment_type" in fields and fields["payment_type"] in ("cash", "non_cash"):
        cost.payment_type = fields["payment_type"]

    if "bank_account_number" in fields:
        cost.bank_account_number = str(fields["bank_account_number"]) or None

    if "bank_account_date" in fields:
        value = fields.get("bank_account_date")
        if value:
            try:
                cost.bank_account_date = date.fromisoformat(str(value)[:10])
            except (TypeError, ValueError):
                pass
        else:
            cost.bank_account_date = None

    if "amount" in fields and fields.get("amount") is not None:
        cost.amount = _to_decimal(fields["amount"])
        if cost.item_type == "material" and "base_price" not in fields:
            qty = float(cost.quantity or 0)
            if qty > 0:
                cost.base_price = _q2(float(cost.amount) / qty)

    if cost.item_type == "material":
        sync_material_cost(db, cost)
    else:
        _drop_linked_item(db, cost)

    db.commit()
    db.refresh(cost)
    return cost


def delete_cost(db: Session, cost_id: int) -> bool:
    """Удалить позицию расхода (и связанную позицию материала в общей смете)."""
    cost = db.get(SmetaCost, cost_id)
    if not cost:
        return False

    _drop_linked_item(db, cost)
    db.delete(cost)
    db.commit()
    return True


# Доля безнала, остающаяся после налогов/обязательных платежей
CASH_RETENTION_RATE = 0.83


def calculate_profitability(db: Session, smeta_id: int) -> dict:
    """
    Рассчитать рентабельность по бизнес-формуле.

    Формула: (((Итого без НДС - Безнал) * КОЭФ_БЕЗНАЛ - Нал) / Итого без НДС) * 100
    где КОЭФ_БЕЗНАЛ = 0.83 (учёт налога на прибыль/обязательных платежей с безналичной выручки)
    """
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return {
            "total_revenue": 0.0,
            "smeta_total_with_nds": 0.0,
            "cash_expenses": 0.0,
            "non_cash_expenses": 0.0,
            "total_expenses": 0.0,
            "non_cash_weighted": 0.0,
            "weighted_cost": 0.0,
            "profit_amount": 0.0,
            "profitability_percent": 0.0,
        }

    # Выручка — итог сметы без НДС
    total_without_nds = float(smeta.total_without_nds or 0)

    # Расходы — только с суммой > 0
    costs = (
        db.query(SmetaCost)
        .filter(
            SmetaCost.smeta_id == smeta_id,
            SmetaCost.amount > 0,
        )
        .all()
    )

    cash_expenses = 0.0
    non_cash_expenses = 0.0
    for cost in costs:
        amount = float(cost.amount or 0)
        if cost.payment_type == "cash":
            cash_expenses += amount
        elif cost.payment_type == "non_cash":
            non_cash_expenses += amount

    if total_without_nds > 0:
        # Взвешенная себестоимость: безнал корректируется на налоговую нагрузку
        weighted_cost = (total_without_nds - non_cash_expenses) * CASH_RETENTION_RATE
        profit_amount = weighted_cost - cash_expenses
        profitability_percent = profit_amount / total_without_nds * 100
    else:
        weighted_cost = 0.0
        profit_amount = 0.0
        profitability_percent = 0.0

    return {
        "total_revenue": round(total_without_nds, 2),
        "smeta_total_with_nds": round(float(smeta.total_with_nds or 0), 2),
        "cash_expenses": round(cash_expenses, 2),
        "non_cash_expenses": round(non_cash_expenses, 2),
        "total_expenses": round(cash_expenses + non_cash_expenses, 2),
        "non_cash_weighted": round(non_cash_expenses * CASH_RETENTION_RATE, 2),
        "weighted_cost": round(weighted_cost, 2),
        "profit_amount": round(profit_amount, 2),
        "profitability_percent": round(profitability_percent, 2),
    }


# ==================== ВЫПЛАТА ПОДРЯДЧИКУ (п.4 ТЗ) ====================

# Доля безнала, остающаяся после налогов при расчёте выплаты
PAYOUT_RETENTION_RATE = 0.83


# ==================== ПЕРЕВОД ПОДРЯДЧИКАМ (п.4 ТЗ) ====================

# Целевой процент рентабельности по умолчанию (настройка contractor_margin_percent)
DEFAULT_CONTRACTOR_RATE = 30.0


def get_contractor_margin(db: Session) -> float:
    """Целевой процент рентабельности из settings (contractor_margin_percent).

    Значение хранится строкой — приведение к float обязательно (источник 500-й
    ошибки в настольной версии). Clamp 0–95; при ошибке — дефолт. Глобальная
    настройка (не в PER_USER_KEYS).
    """
    from app.services.settings_service import get_setting

    raw = get_setting(db, "contractor_margin_percent", "")
    try:
        value = float(str(raw).replace(",", "."))
    except (TypeError, ValueError):
        return DEFAULT_CONTRACTOR_RATE
    return max(0.0, min(95.0, value))


def calculate_contractor_payout(db: Session, smeta_id: int, target_margin_percent: float = None) -> dict:
    """Блок «Перевод подрядчикам» по формуле ТЗ (п.4):

        Лимит = Всего − Всего × (Рент% / 100) / 0.83
        Остаток к переводу = Лимит − (Нал + Безнал)
        Фактическая рентабельность = ((Всего − Безнал) × 0.83 − Нал) / Всего × 100

    Все суммы без НДС; целевой % — из settings либо аргументом (clamp 0–95).
    """
    smeta = db.get(Smeta, smeta_id)
    if target_margin_percent is None:
        target_margin_percent = get_contractor_margin(db)
    else:
        try:
            target_margin_percent = float(target_margin_percent)
        except (TypeError, ValueError):
            target_margin_percent = get_contractor_margin(db)
    target_margin_percent = max(0.0, min(95.0, target_margin_percent))

    empty = {
        "total_revenue": 0.0,
        "cash_expenses": 0.0,
        "non_cash_expenses": 0.0,
        "total_expenses": 0.0,
        "target_margin_percent": round(target_margin_percent, 2),
        "payout_limit": 0.0,
        "contractor_payout": 0.0,
        "actual_margin_percent": 0.0,
    }
    if not smeta:
        return empty

    total_revenue = float(smeta.total_without_nds or 0)

    costs = (
        db.query(SmetaCost)
        .filter(
            SmetaCost.smeta_id == smeta_id,
            SmetaCost.amount > 0,
        )
        .all()
    )
    cash_expenses = 0.0
    non_cash_expenses = 0.0
    for cost in costs:
        amount = float(cost.amount or 0)
        if cost.payment_type == "cash":
            cash_expenses += amount
        elif cost.payment_type == "non_cash":
            non_cash_expenses += amount

    if total_revenue > 0:
        payout_limit = total_revenue - total_revenue * (target_margin_percent / 100.0) / 0.83
        contractor_payout = payout_limit - (cash_expenses + non_cash_expenses)
        actual_margin = ((total_revenue - non_cash_expenses) * 0.83 - cash_expenses) / total_revenue * 100
    else:
        payout_limit = 0.0
        contractor_payout = 0.0
        actual_margin = 0.0

    return {
        "total_revenue": round(total_revenue, 2),
        "cash_expenses": round(cash_expenses, 2),
        "non_cash_expenses": round(non_cash_expenses, 2),
        "total_expenses": round(cash_expenses + non_cash_expenses, 2),
        "target_margin_percent": round(target_margin_percent, 2),
        "payout_limit": round(payout_limit, 2),
        "contractor_payout": round(contractor_payout, 2),
        "actual_margin_percent": round(actual_margin, 2),
    }
