"""
Вспомогательные функции форматирования (используются как фильтры Jinja2).
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


def format_price(value: Any) -> str:
    """Цена с разделителем тысяч: 1500 -> '1 500.00'"""
    if value is None:
        return "0.00"
    try:
        return f"{float(value):,.2f}".replace(",", " ")
    except (TypeError, ValueError):
        return str(value)


def format_date(value: Any) -> str:
    """Дата в привычном формате: 2021-09-21 -> '21.09.2021'"""
    if isinstance(value, (date, datetime)):
        return value.strftime("%d.%m.%Y")
    if value is None:
        return ""
    return str(value)


def nds_rate_int(value: Any) -> int:
    """Ставка НДС как целое: Decimal('7.00')/'7.0'/'7%'/'5,0%' -> 7.

    None/мусор -> 0 (трактуется как «Без НДС»).
    """
    if value is None:
        return 0
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("%", "").replace(",", ".")
    if not text:
        return 0
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def format_nds(value: Any) -> str:
    """Ставка НДС единообразно: 7 -> '7%', 0 -> 'Без НДС', пусто/мусор -> '—'."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "—"
    try:
        rate = nds_rate_int(value)
    except (TypeError, ValueError):
        return str(value)
    if rate == 0:
        return "Без НДС"
    return f"{rate}%"
