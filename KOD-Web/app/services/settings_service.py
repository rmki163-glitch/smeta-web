"""
Сервис настроек системы (таблица settings, key-value).
Часть настроек (позиция вкладок, режим рентабельности) — личные, с суффиксом #u<id>.
"""

from sqlalchemy.orm import Session

from app.models.setting import Setting

DEFAULTS = {
    "default_tab_position": "top",
    "default_material_coefficient": "1.6",
    "profit_display_mode": "embedded",
    "session_timeout_minutes": "480",
    "max_failed_logins": "5",
    "lockout_duration_minutes": "15",
    # Реквизиты фирмы (п.5 ТЗ): редактируются в «Утилитах», подставляются в форму договора и экспорт
    "company_name": "ВЭК СЕРВИС",
    "company_branch": "4074177000",
    "company_email": "mohovm@vekservis.ru",
    # Выплата подрядчику (п.4 ТЗ): значения по умолчанию; для конкретной сметы —
    # ключи contractor_payout#<smeta_id>#{price,percent,additional}
    "contractor_payout_price": "0",
    "contractor_payout_percent": "0",
    "contractor_payout_additional": "0",
}
ALLOWED_TAB_POSITIONS = ("top", "bottom", "left", "right")
ALLOWED_PROFIT_MODES = ("embedded", "modal")
PER_USER_KEYS = ("default_tab_position", "profit_display_mode")


def _storage_key(key: str, user_id: int | None) -> str:
    if user_id and key in PER_USER_KEYS:
        return f"{key}#u{user_id}"
    return key


def get_setting(db: Session, key: str, default: str = "", user_id: int | None = None) -> str:
    """Получить значение настройки; при отсутствии — из DEFAULTS или default."""
    row = db.get(Setting, _storage_key(key, user_id))
    if row and row.value is not None:
        return row.value
    return DEFAULTS.get(key, default)


def get_int_setting(db: Session, key: str, fallback: int) -> int:
    try:
        value = int(get_setting(db, key, str(fallback)))
    except (TypeError, ValueError):
        return fallback
    if value > 0:
        return value
    return fallback


def set_setting(db: Session, key: str, value: str, user_id: int | None = None) -> bool:
    """Сохранить настройку. Возвращает False, если ключ неизвестен."""
    if key not in DEFAULTS:
        return False
    storage_key = _storage_key(key, user_id)
    row = db.get(Setting, storage_key)
    if row:
        row.value = value
    else:
        row = Setting(key=storage_key, value=value)
        db.add(row)
    db.commit()
    return True
