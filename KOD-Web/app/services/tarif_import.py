"""
Импорт каталога тарифа из Excel-файлов (tarif_smr.xlsx, tarif_inj.xlsx).

Используется при первом запуске дистрибутива (run_app.py): если база чистая,
каталог тарифа заполняется из Excel-файлов, упакованных внутрь программы.
Правила разбора повторяют scripts/import_tarif.py, но чтение файла идёт
через openpyxl (он уже входит в дистрибутив, в отличие от pandas).
"""

from datetime import datetime
from pathlib import Path

import openpyxl
from sqlalchemy.orm import Session

from app.models import Tarif, TarifVersion, NdsRate, Dogovor, Smeta, SmetaItem

# Соответствие заголовков Excel-колонок полям модели Tarif
COLUMN_MAPPING = {
    "№ каталога и строки": "catalog_line",
    "Имя поставщика": "contractor_name",
    "Отделение поставщика": "contractor_branch",
    "№ договора": "contract_number",
    "E-mail поставщика": "contractor_email",
    "Категория": "category",
    "Описание позиции": "description",
    "Код позиции LM": "lm_code",
    "Артикул поставщика": "supplier_article",
    "Услуга без артикула поставщика": "service_without_article",
    "Цена (без НДС)": "price",
    "Валюта": "currency",
    "Единица измерения": "unit",
    "Ставка НДС": "nds_rate",
    "№ поставщика": "supplier_number",
    "№ каталога": "catalog_number",
    "Описание каталога": "catalog_description",
    "Группа доступа каталога": "catalog_group",
    "Срок поставки (дн)": "delivery_days",
    "Комментарий": "comment",
    "Код ТНВЭД": "tnved_code",
    "Прослеживаемость": "traceability",
    "ОКПД2": "okpd2",
    "Страна происхождения": "country_origin",
}

# Поля, которые читаются как текст
TEXT_FIELDS = [
    "catalog_line", "contractor_name", "contractor_branch", "contract_number",
    "contractor_email", "category", "description", "lm_code", "supplier_article",
    "service_without_article", "currency", "unit", "supplier_number",
    "catalog_number", "catalog_description", "catalog_group", "comment",
    "tnved_code", "traceability", "okpd2", "country_origin",
]

# Визуально одинаковые латинские буквы, заменяемые на кириллицу
# ТОЛЬКО в строках, где уже есть кириллица (артикулы/бренды не трогаем)
_LATIN_TO_CYRILLIC = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
})


def normalize_latin_to_cyrillic(text: str) -> str:
    """Заменяет латиницу на кириллицу в строках, уже содержащих кириллицу.

    Против «Cпуск» с латинской C: такие позиции не находятся поиском.
    Строки без кириллицы (артикулы, бренды, коды) не трогаются.
    """
    if not text:
        return text
    if not any("\u0400" <= ch <= "\u04FF" for ch in text):
        return text
    return text.translate(_LATIN_TO_CYRILLIC)


def parse_nds_rate(value) -> float:
    """Преобразует ставку НДС из текста в число."""
    if value is None:
        return 7.0
    value_str = str(value).strip().lower()
    if "без ндс" in value_str or value_str == "0":
        return 0.0
    try:
        return float(value_str.replace(",", "."))
    except (ValueError, TypeError):
        return 7.0


def parse_price(value) -> float:
    """Преобразует цену из текста в число (пробелы-разделители, запятая)."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    value_str = str(value).strip()
    if not value_str:
        return 0.0
    value_str = value_str.replace(" ", "").replace("\xa0", "")
    if "," in value_str and "." not in value_str:
        value_str = value_str.replace(",", ".")
    try:
        return float(value_str)
    except ValueError:
        return 0.0


def _cell_str(value) -> str:
    """Читает ячейку как аккуратную строку ('' вместо None/nan)."""
    if value is None:
        return ""
    text = str(value).strip()
    if text == "nan":
        return ""
    return text


def parse_tarif_file(file_path):
    """Разбирает Excel-файл тарифа.

    file_path — путь к файлу или файловый объект (например, UploadFile.file).
    Возвращает кортеж (records, dogovor_info): список записей для модели Tarif
    и данные договоров из файла — уникальные № договора с первыми непустыми
    реквизитами (поставщик, отделение, e-mail).
    """
    if hasattr(file_path, "read"):
        file_name = getattr(file_path, "name", "Excel-файл")
    else:
        file_path = Path(file_path)
        if not file_path.exists():
            print(f"  Файл не найден, пропуск: {file_path.name}")
            return [], {}
        file_name = file_path.name

    print(f"  Чтение файла: {file_name}")
    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    sheet = workbook.active
    rows = sheet.iter_rows(values_only=True)

    headers = next(rows, None)
    if headers is None:
        workbook.close()
        print(f"  Файл пуст: {file_name}")
        return [], {}

    header_fields = []
    for header in headers:
        clean = str(header).strip() if header is not None else ""
        header_fields.append(COLUMN_MAPPING.get(clean))

    records = []
    skipped = 0
    for row in rows:
        if row is None:
            continue
        values = dict(zip(header_fields, row))

        description = _cell_str(values.get("description"))
        if not description:
            skipped += 1
            continue

        record = {field: normalize_latin_to_cyrillic(_cell_str(values.get(field))) for field in TEXT_FIELDS}
        record["price"] = parse_price(values.get("price"))
        record["nds_rate"] = parse_nds_rate(values.get("nds_rate"))
        record["item_type"] = "material"
        record["sort_order"] = len(records) + 1

        raw_days = values.get("delivery_days")
        try:
            record["delivery_days"] = (
                int(float(raw_days)) if raw_days not in (None, "") else 0
            )
        except (ValueError, TypeError):
            record["delivery_days"] = 0

        records.append(record)

    workbook.close()

    print(
        f"    Подготовлено записей: {len(records)}"
        f" (пропущено пустых: {skipped})"
    )

    groups = {}
    for record in records:
        number = record.get("contract_number", "").strip()
        if not number:
            continue
        group = groups.setdefault(number, {})
        if "nds_rate" not in group:
            group["nds_rate"] = record.get("nds_rate")
        for field in ("contractor_name", "contractor_branch", "contractor_email"):
            if group.get(field):
                continue
            value = record.get(field, "").strip()
            if not value:
                continue
            group[field] = value

    dogovor_info = [
        {"contract_number": number, **fields}
        for number, fields in groups.items()
    ]
    return records, dogovor_info


def _record_key(number, line, description, unit) -> tuple:
    """Ключ уникальности позиции: договор + строка каталога.

    Если номер строки пуст, опираемся на договор + описание + единицу измерения.
    """
    if line:
        return "line", number, line
    return (
        "text", number, (description or "").strip().lower(), (unit or "").strip()
    )


def _insert_records(db: Session, records: list, version_id: int, batch_size: int = 500) -> int:
    """Добавляет позиции в базу расценок, пропуская дубли внутри файла."""
    seen = set()
    unique_records = []
    for record in records:
        number = str(record.get("contract_number") or "").strip()
        line = str(record.get("catalog_line") or "").strip()
        key = _record_key(
            number, line, record.get("description"), record.get("unit")
        )
        if key in seen:
            continue
        seen.add(key)
        data = dict(record)
        if not line:
            data["catalog_line"] = None
        data["version_id"] = version_id
        unique_records.append(data)

    imported = 0
    for i in range(0, len(unique_records), batch_size):
        db.bulk_insert_mappings(Tarif, unique_records[i:i + batch_size])
        db.commit()
        imported += len(unique_records[i:i + batch_size])
    return imported


def lock_smetas_for_version(db: Session, version: "TarifVersion") -> int:
    """Переводит сметы, составленные по базе расценок, в режим «только просмотр»."""
    smeta_ids = set()
    if version.dogovor_id:
        smeta_ids.update(
            row[0] for row in db.query(Smeta.id)
            .filter(Smeta.dogovor_id == version.dogovor_id)
            .all()
        )
    smeta_ids.update(
        row[0] for row in db.query(SmetaItem.smeta_id)
        .join(Tarif, SmetaItem.tarif_item_id == Tarif.id)
        .filter(Tarif.version_id == version.id)
        .distinct()
        .all()
    )
    if not smeta_ids:
        return 0
    return (
        db.query(Smeta)
        .filter(Smeta.id.in_(smeta_ids), Smeta.is_locked.is_(False))
        .update({Smeta.is_locked: True}, synchronize_session=False)
    )


def _resolve_dogovory(db: Session, groups: dict, dogovor_info: list, nds_rate_id, create_dogovory: bool):
    """Сопоставляет № договоров из файла со справочником; при необходимости создаёт."""
    dogovors = {}
    created, existed = [], 0
    for info in dogovor_info:
        number = (info.get("contract_number") or "").strip()
        if not number:
            continue
        dogovor = db.query(Dogovor).filter(Dogovor.number == number).first()
        if dogovor is None and create_dogovory:
            rate_id = nds_rate_id
            if rate_id is None:
                rate = (
                    db.query(NdsRate)
                    .filter(NdsRate.rate == info.get("nds_rate"))
                    .first()
                )
                rate = rate or db.query(NdsRate).first()
                rate_id = rate.id if rate else None
            dogovor = Dogovor(
                number=number,
                contractor_name=info.get("contractor_name", ""),
                contractor_branch=info.get("contractor_branch", ""),
                contractor_email=info.get("contractor_email", ""),
                nds_rate_id=rate_id,
            )
            db.add(dogovor)
            db.flush()
            created.append(number)
        elif dogovor is not None:
            existed += 1
        if dogovor is None:
            continue
        dogovors[number] = dogovor
    for number in groups:
        if not number:
            continue
        if number not in dogovors:
            dogovor = db.query(Dogovor).filter(Dogovor.number == number).first()
            if dogovor is not None:
                dogovors[number] = dogovor
    return dogovors, created, existed


def import_tarif_versioned(
    db: Session,
    records: list,
    dogovor_info: list,
    *,
    file_name: str = "",
    nds_rate_id: int | None = None,
    zakazchik_id: int | None = None,
    created_by: int | None = None,
    create_dogovory: bool = True,
    archive_existing: bool = True,
) -> dict:
    """Импортирует расценки как новые базы расценок.

    На каждый № договора создаётся база. Если по договору уже есть актуальная
    база, она переводится в архив, а её сметы становятся доступны только для просмотра.
    """
    result = {
        "imported": 0,
        "versions": 0,
        "archived": 0,
        "locked": 0,
        "dogovory_created": [],
        "dogovory_existed": 0,
    }
    if not records:
        return result

    groups = {}
    for record in records:
        number = str(record.get("contract_number") or "").strip()
        groups.setdefault(number, []).append(record)

    dogovors, created, existed = _resolve_dogovory(
        db, groups, dogovor_info, nds_rate_id, create_dogovory
    )
    result["dogovory_created"] = created
    result["dogovory_existed"] = existed

    for number, rows in groups.items():
        dogovor = dogovors.get(number)

        if archive_existing:
            query = db.query(TarifVersion).filter(TarifVersion.is_archived.is_(False))
            if dogovor is not None:
                query = query.filter(TarifVersion.dogovor_id == dogovor.id)
            else:
                query = query.filter(
                    TarifVersion.dogovor_id.is_(None),
                    TarifVersion.contract_number == number,
                )
            for old_version in query.all():
                old_version.is_archived = True
                old_version.archived_at = datetime.utcnow()
                result["archived"] += 1
                result["locked"] += lock_smetas_for_version(db, old_version)

        version = TarifVersion(
            contract_number=number,
            dogovor_id=dogovor.id if dogovor is not None else None,
            zakazchik_id=zakazchik_id,
            nds_rate_id=nds_rate_id,
            file_name=(file_name or "")[:255],
            created_by=created_by,
        )
        db.add(version)
        db.flush()
        count = _insert_records(db, rows, version.id)
        version.positions_count = count
        result["imported"] += count
        result["versions"] += 1

    db.commit()
    return result


def ensure_tarif_imported(db: Session, files: list) -> int:
    """Заполняет тариф из Excel-файлов, только если он пуст.

    files — список пар (путь, название). Возвращает число добавленных позиций.
    """
    if db.query(Tarif).count() > 0:
        return 0

    total = 0
    for file_path, name in files:
        print(f"  Источник: {name}")
        records, dogovor_info = parse_tarif_file(file_path)
        result = import_tarif_versioned(
            db, records,
            dogovor_info,
            file_name=name, create_dogovory=True, archive_existing=False,
        )
        total += result["imported"]
        if result["dogovory_created"]:
            print(f"    Создано договоров: {len(result['dogovory_created'])}")
        print(f"    Импортировано: {result['imported']}")

    if total:
        print(f"  Каталог тарифа загружен: {total} позиций")
    return total
