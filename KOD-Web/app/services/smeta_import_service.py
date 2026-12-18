"""Импорт смет из Excel-файлов (закладка «Утилиты», доступ — только администратор).

Файл — экспорт программы (шаблон smeta_template.xlsx), заполненный вручную:
  - шапка в строках 1-12: {{КОД}}/{{ШИФР}} в J7, {{ДАТА}} в R7 (кол. 18),
    {{НАИМЕНОВАНИЕ_РАБОТ}} в H9, {{НАИМЕНОВАНИЕ ОБЪЕКТА}}+{{АДРЕС ОБЪЕКТА}} в H10,
    договор в S1 ({{ДОГОВОР}});
  - позиции начиная со строки 14 (SmetaExporter.start_row), 19 колонок:
    № п/п, № каталога, № строки (530724 = ручная позиция), поставщик, отделение,
    № договора, e-mail, категория, описание, LM-код, артикул, услуга без
    артикула, цена, валюта, ед.изм., ставка НДС, пусто, кол-во, всего без НДС;
  - блок итогов «ИТОГО …/НДС …» (подпись в колонке A, сумма в S) и примечание.

Синхронизация с программой (решение от 12.12.2026):
  - договор из файла не создаётся вслепую: маршрут показывает шаг подтверждения,
    где договор выбирается из справочника программы (автопоиск по нормализованному
    номеру — без «№», пробелов и регистра) или создаётся с исправленным именем;
  - ставка НДС из файла НЕ применяется (в файлах встречается устаревшая 5%):
    итоги всегда пересчитываются по ставке договора из программы (по умолчанию 7%),
    расхождение со ставкой из файла попадает в предупреждения.
"""

import re
from datetime import date, datetime
from pathlib import Path

import openpyxl
from sqlalchemy.orm import Session

from app.models import Dogovor, NdsRate, Smeta, SmetaItem, WorkType, Zakazchik

START_ROW = 14

COL = {
    "pos": 1,
    "catalog_number": 2,
    "catalog_line": 3,
    "contractor_name": 4,
    "contractor_branch": 5,
    "contract_number": 6,
    "contractor_email": 7,
    "category": 8,
    "description": 9,
    "lm_code": 10,
    "supplier_article": 11,
    "service_without_article": 12,
    "price": 13,
    "currency": 14,
    "unit": 15,
    "nds_rate": 16,
    "quantity": 18,
    "total": 19,
}

MANUAL_LINE_CODE = "530724"

DEFAULT_NDS_RATE = 7.0

TOTAL_PATTERNS = (
    ("total_work", "ИТОГО РАБОТА"),
    ("total_material", "ИТОГО МАТЕРИАЛ"),
    ("total_without_nds", "ИТОГО ВСЕГО БЕЗ НДС"),
    ("total_with_nds", "ИТОГО ВСЕГО С НДС"),
)

CODES_RE = re.compile(
    r"^\s*(?P<left>[A-ZА-ЯЁ]{1,6}\d{1,4}|[A-ZА-ЯЁ]{2,10})"
    r"\s*/\s*(?P<wt>[A-ZА-ЯЁ]{2,10})?(?:(?P<num>\d{1,3})|(?P<dash>-{2,}))?\s*$"
)

STORE_RE = re.compile(r"^(?P<store>[A-ZА-ЯЁ]{1,4})(?P<code>\d{1,4})$")

NDS_LABEL_RE = re.compile(r"НДС\s*(?P<rate>[0-9]+(?:[.,][0-9]+)?)")

# Символы, игнорируемые при сопоставлении номеров договоров с программой
_NORM_STRIP = ("№", " ", "\xa0", "\t", '"', "'", "«", "»", "`")


class ImportReport:
    """Сводка одного импорта для сообщения на странице."""

    def __init__(self):
        self.smetas_created = 0
        self.items_created = 0
        self.zakazchik_created = False
        self.dogovor_created = False
        self.work_type_created = ""
        self.skipped_rows = 0
        self.totals_mismatch = []
        self.warnings = []

    def message(self) -> str:
        parts = ["Импортирована смета" if self.smetas_created == 1 else "Смета не импортирована"]
        if self.smetas_created:
            parts.append(f"позиций: {self.items_created}")
        if self.zakazchik_created:
            parts.append("создан новый заказчик")
        if self.dogovor_created:
            parts.append("создан новый договор")
        if self.work_type_created:
            parts.append(f"создан тип работ «{self.work_type_created}»")
        if self.skipped_rows:
            parts.append(f"пропущено строк: {self.skipped_rows}")
        if self.totals_mismatch:
            parts.append("не совпали итоги файла: " + ", ".join(self.totals_mismatch))
        if self.warnings:
            parts.append("замечания: " + "; ".join(self.warnings[:5]))
        return ". ".join(parts) + "."


def _cell_str(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in ("nan", "none"):
        return ""
    return text


def _parse_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(" ", "").replace("\xa0", "")
    if not text:
        return None
    if "," in text and "." not in text:
        text = text.replace(",", ".")
    text = text.rstrip("%")
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _cell_str(value)
    if not text:
        return None
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_codes(full_number: str):
    """«СМ013/ИНЖ---» → (заказчик «СМ013», тип «ИНЖ», номер); store-префикс отдельно."""
    match = CODES_RE.match(full_number or "")
    if not match:
        return None, None, None
    left = match.group("left")
    wt_code = match.group("wt")
    num_text = match.group("num")
    sequential = int(num_text) if num_text else None
    zakazchik_code = left
    return zakazchik_code, wt_code, sequential


def _split_zakazchik_code(code: str):
    """«СМ013» → («СМ», «013») — код магазина + код заказчика (если видно)."""
    match = STORE_RE.match(code or "")
    if match:
        return match.group("store"), match.group("code")
    return None, code


def normalize_dogovor_number(value: str) -> str:
    """«№ТОиР ИС 2023 / …» и «ТОиР ИС 2023 / …» дают одинаковую строку."""
    text = (value or "").strip().lower()
    for ch in _NORM_STRIP:
        text = text.replace(ch, "")
    return text


def find_dogovor_match(db: Session, number: str):
    """Договор программы с тем же номером (без учёта «№», пробелов и регистра)."""
    norm = normalize_dogovor_number(number)
    if not norm:
        return None
    for dogovor in db.query(Dogovor).all():
        if normalize_dogovor_number(dogovor.number or "") == norm:
            return dogovor
    return None


def dogovor_nds_rate(dogovor) -> float:
    """Ставка НДС договора (для пересчёта итогов); по умолчанию 7%."""
    if dogovor is not None and dogovor.nds_rate is not None:
        try:
            return float(dogovor.nds_rate.rate)
        except (TypeError, ValueError):
            pass
    return DEFAULT_NDS_RATE


def _find_after_marker(ws, markers):
    """Значение, дописанное после маркера {{…}} в шапке (строки 1-12)."""
    for row in range(1, 13):
        for col in range(1, 21):
            text = _cell_str(ws.cell(row=row, column=col).value)
            if not text:
                continue
            for marker in markers:
                idx = text.find(marker)
                if idx >= 0:
                    rest = text[idx + len(marker):].strip().lstrip("+").strip()
                    if rest:
                        return rest
    return ""


def _find_after_label(ws, label):
    """Значение после текстовой метки («Работы:», «Объект:») в строках 1-12."""
    upper = label.upper()
    for row in range(1, 13):
        for col in range(1, 8):
            text = _cell_str(ws.cell(row=row, column=col).value)
            if not text.upper().startswith(upper):
                continue
            rest = text[len(label):].strip()
            if rest:
                return rest
            for next_col in range(col + 1, 21):
                rest = _cell_str(ws.cell(row=row, column=next_col).value)
                if rest:
                    return rest
    return ""


def _read_header(ws) -> dict:
    header = {
        "full_number": "",
        "zakazchik_code": None,
        "work_type_code": None,
        "sequential_number": None,
        "created_date": None,
        "work_name": "",
        "object_name": "",
        "object_address": "",
        "note": "",
        "dogovor_str": "",
        "dogovor_number": "",
    }

    raw = _cell_str(ws.cell(row=7, column=10).value)
    header["full_number"] = raw
    code, wt_code, seq = _parse_codes(raw)
    header["zakazchik_code"] = code
    header["work_type_code"] = wt_code
    header["sequential_number"] = seq

    header["created_date"] = _parse_date(ws.cell(row=7, column=18).value)

    header["work_name"] = _find_after_marker(ws, ("{{НАИМЕНОВАНИЕ_РАБОТ}}",)) \
        or _find_after_label(ws, "Работы:")

    obj = _find_after_marker(
        ws,
        ("{{НАИМЕНОВАНИЕ ОБЪЕКТА}}+{{АДРЕС ОБЪЕКТА}}", "{{НАИМЕНОВАНИЕ ОБЪЕКТА}}"),
    ) or _find_after_label(ws, "Объект:")
    if obj:
        parts = [p.strip() for p in obj.split(",") if p.strip()]
        header["object_name"] = parts[0] if parts else ""
        header["object_address"] = ", ".join(parts[1:]) if len(parts) > 1 else ""

    header["note"] = _find_after_marker(ws, ("{{ПРИМЕЧАНИЕ}}",))

    header["dogovor_str"] = _cell_str(ws.cell(row=1, column=19).value)
    num_match = re.search(r"№\s*([^,;]+)", header["dogovor_str"])
    if num_match:
        header["dogovor_number"] = num_match.group(1).strip()
    return header


def _row_has_item_numbers(ws, row: int) -> bool:
    """У позиции заполнены цена/кол-во; у строки итогов их нет."""
    for col in (COL["price"], COL["quantity"]):
        if _parse_float(ws.cell(row=row, column=col).value) is not None:
            return True
    return False


def parse_smeta_file(file_path) -> dict:
    """Разбирает Excel-файл сметы.

    Возвращает словарь: file_name, header, items, totals, totals_found,
    file_nds_rate, skipped, errors.
    """
    result = {
        "file_name": "",
        "header": {},
        "items": [],
        "totals": {},
        "totals_found": False,
        "file_nds_rate": None,
        "skipped": 0,
        "errors": [],
    }
    if hasattr(file_path, "read"):
        file_name = getattr(file_path, "name", "Excel-файл")
    else:
        file_path = Path(file_path)
        if not file_path.exists():
            result["errors"].append("Файл не найден")
            return result
        file_name = file_path.name
    result["file_name"] = file_name

    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        ws = workbook.active
        result["header"] = _read_header(ws)
        items, totals, totals_found, skipped, file_nds = _read_items_and_totals(ws)
        result["items"] = items
        result["totals"] = totals
        result["totals_found"] = totals_found
        result["file_nds_rate"] = file_nds
        result["skipped"] = skipped
    except Exception as exc:
        result["errors"].append(f"Ошибка чтения файла: {exc}")
    finally:
        workbook.close()
    return result


def _read_items_and_totals(ws):
    items = []
    totals = {}
    totals_found = False
    skipped = 0
    file_nds_rate = None
    item_nds_values = []
    max_row = ws.max_row or START_ROW

    for row in range(START_ROW, max_row + 1):
        description = _cell_str(ws.cell(row=row, column=COL["description"]).value)
        total_cell = ws.cell(row=row, column=COL["total"]).value
        col_a = _cell_str(ws.cell(row=row, column=1).value)
        label = description.upper() or col_a.upper()

        if label and not _row_has_item_numbers(ws, row):
            matched = next((pat for _, pat in TOTAL_PATTERNS if pat in label), None)
            if matched is not None or "НДС" in label or "ИТОГО" in label:
                totals_found = True
                if matched is not None:
                    for key, pat in TOTAL_PATTERNS:
                        if pat in label:
                            value = _parse_float(total_cell)
                            if value is not None:
                                totals[key] = value
                            break
                elif "НДС" in label:
                    rate_match = NDS_LABEL_RE.search(label)
                    if rate_match:
                        try:
                            file_nds_rate = float(rate_match.group("rate").replace(",", "."))
                        except (TypeError, ValueError):
                            pass
                    amount = _parse_float(total_cell)
                    if amount is not None:
                        totals["nds_amount"] = amount
                continue

        if not description or totals_found:
            skipped += 1
            continue

        price = _parse_float(ws.cell(row=row, column=COL["price"]).value)
        quantity = _parse_float(ws.cell(row=row, column=COL["quantity"]).value)
        if price is None and quantity is None and _parse_float(total_cell) is None:
            skipped += 1
            continue

        catalog_line = _cell_str(ws.cell(row=row, column=COL["catalog_line"]).value)
        catalog_number = _cell_str(ws.cell(row=row, column=COL["catalog_number"]).value)
        is_manual_code = catalog_line.upper() == MANUAL_LINE_CODE
        is_tarif = bool(catalog_number) and not is_manual_code

        category = _cell_str(ws.cell(row=row, column=COL["category"]).value)
        item_type = "material" if (not is_tarif and category) else "work"

        nds_cell = _cell_str(ws.cell(row=row, column=COL["nds_rate"]).value)
        nds_value = _parse_float(nds_cell)
        if nds_value is not None:
            item_nds_values.append(nds_value)

        total = _parse_float(total_cell)
        if total is None:
            total = round((price or 0.0) * (quantity or 0.0), 2)

        items.append({
            "is_from_tarif": is_tarif,
            "tarif_item_id": None,
            "item_type": item_type,
            "catalog_line": catalog_number if is_tarif else None,
            "contractor_name": _cell_str(ws.cell(row=row, column=COL["contractor_name"]).value) or None,
            "contractor_branch": _cell_str(ws.cell(row=row, column=COL["contractor_branch"]).value) or None,
            "contract_number": _cell_str(ws.cell(row=row, column=COL["contract_number"]).value) or None,
            "contractor_email": _cell_str(ws.cell(row=row, column=COL["contractor_email"]).value) or None,
            "category": category or None,
            "description": description,
            "lm_code": _cell_str(ws.cell(row=row, column=COL["lm_code"]).value) or None,
            "supplier_article": _cell_str(ws.cell(row=row, column=COL["supplier_article"]).value) or None,
            "service_without_article": _cell_str(ws.cell(row=row, column=COL["service_without_article"]).value) or None,
            "price": price or 0.0,
            "currency": _cell_str(ws.cell(row=row, column=COL["currency"]).value) or "RUR",
            "unit": _cell_str(ws.cell(row=row, column=COL["unit"]).value) or None,
            "nds_rate": nds_cell or "7",
            "quantity": quantity or 0.0,
            "total_without_nds": total,
            "sort_order": len(items) + 1,
        })

    if file_nds_rate is None and item_nds_values:
        file_nds_rate = max(set(item_nds_values), key=item_nds_values.count)

    return items, totals, totals_found, skipped, file_nds_rate


def _resolve_zakazchik(db: Session, header: dict):
    """Заказчик по коду из шифра; при отсутствии — создаётся (store_code из префикса)."""
    raw = (header.get("zakazchik_code") or "").strip()
    if not raw:
        return None, False
    store_code, code = _split_zakazchik_code(raw)
    zakazchik = db.query(Zakazchik).filter(Zakazchik.code == code).first()
    if zakazchik is not None:
        return zakazchik, False
    zakazchik = Zakazchik(
        code=code[:10],
        store_code=(store_code or "")[:10] or None,
        name=f"Заказчик {code} (импорт)",
    )
    db.add(zakazchik)
    db.flush()
    return zakazchik, True


def _resolve_work_type(db: Session, wt_code):
    """Тип работ по коду; при отсутствии — создаётся (по умолчанию СМР)."""
    code = (wt_code or "").strip() or "СМР"
    work_type = db.query(WorkType).filter(WorkType.code == code).first()
    if work_type is not None:
        return work_type, False
    work_type = WorkType(code=code[:10], name=f"Тип работ {code} (импорт)")
    db.add(work_type)
    db.flush()
    return work_type, True


def _resolve_dogovor(db: Session, header: dict):
    """Договор по номеру из шапки (S1); при отсутствии — создаётся.

    Вызывается только в режиме «авто» (без шага подтверждения).
    """
    number = (header.get("dogovor_number") or "").strip()
    if not number:
        return None, False
    dogovor = find_dogovor_match(db, number)
    if dogovor is not None:
        return dogovor, False
    rate = _default_nds_rate(db)
    dogovor = Dogovor(
        number=number[:100],
        contractor_name="ВЭК СЕРВИС",
        contractor_branch="",
        contractor_email="",
        nds_rate_id=rate.id if rate else None,
    )
    db.add(dogovor)
    db.flush()
    return dogovor, True


def _default_nds_rate(db: Session):
    """Строка справочника со ставкой 7% (действующая), иначе первая."""
    rate = db.query(NdsRate).filter(NdsRate.rate == DEFAULT_NDS_RATE).first()
    return rate or db.query(NdsRate).order_by(NdsRate.id).first()


UNSET = object()


def import_smeta(db: Session, parsed: dict, *, created_by=None, dogovor_override=UNSET):
    """Создаёт Smeta + SmetaItem из разобранного файла; итоги пересчитываются.

    dogovor_override — договор, выбранный на шаге подтверждения (включая None
    = «без договора»); по умолчанию договор определяется из шапки файла.
    Ставка НДС берётся из договора программы (7% по умолчанию); ставка из
    файла не применяется, расхождение попадает в предупреждения.

    Возвращает (smeta | None, ImportReport).
    """
    report = ImportReport()
    header = parsed.get("header") or {}
    items = parsed.get("items") or []

    if parsed.get("errors"):
        report.warnings.extend(parsed["errors"])
        return None, report
    if not items:
        report.warnings.append("в файле не найдено ни одной позиции")
        return None, report

    zakazchik, zakazchik_created = _resolve_zakazchik(db, header)
    if zakazchik is None:
        report.warnings.append("в шапке нет кода заказчика (ячейка {{КОД}}/{{ШИФР}})")
        return None, report
    report.zakazchik_created = zakazchik_created

    work_type, wt_created = _resolve_work_type(db, header.get("work_type_code"))
    report.work_type_created = work_type.code if wt_created else ""

    if dogovor_override is UNSET:
        dogovor, dogovor_created = _resolve_dogovor(db, header)
        report.dogovor_created = dogovor_created
    else:
        dogovor = dogovor_override

    nds_used = dogovor_nds_rate(dogovor)
    file_nds = parsed.get("file_nds_rate")
    if file_nds is not None and abs(file_nds - nds_used) > 0.01:
        report.warnings.append(
            f"НДС в файле {_fmt_rate(file_nds)}% — применена ставка программы {_fmt_rate(nds_used)}%"
        )
    nds_text = _fmt_rate(nds_used)
    for data in items:
        data["nds_rate"] = nds_text

    smeta = Smeta(
        zakazchik_id=zakazchik.id,
        work_type_id=work_type.id,
        dogovor_id=dogovor.id if dogovor is not None else None,
        sequential_number=header.get("sequential_number"),
        object_name=header.get("object_name") or None,
        object_address=header.get("object_address") or None,
        work_name=header.get("work_name") or None,
        created_at=header.get("created_date") or date.today(),
        status="draft",
        note=header.get("note") or None,
        created_by=created_by,
        is_imported=True,
    )
    db.add(smeta)
    db.flush()

    for data in items:
        db.add(SmetaItem(smeta_id=smeta.id, **data))
    db.flush()
    report.items_created = len(items)
    report.skipped_rows = parsed.get("skipped", 0)

    _recalculate_totals(db, smeta)
    _check_totals(parsed.get("totals") or {}, smeta, report)

    db.commit()
    db.refresh(smeta)
    report.smetas_created = 1
    return smeta, report


def _fmt_rate(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _check_totals(file_totals: dict, smeta: Smeta, report: ImportReport) -> None:
    """Сверяет итоги из файла с рассчитанными; расхождения — в отчёт."""
    pairs = (
        ("total_work", smeta.total_work),
        ("total_material", smeta.total_material),
        ("total_without_nds", smeta.total_without_nds),
        ("nds_amount", smeta.nds_amount),
        ("total_with_nds", smeta.total_with_nds),
    )
    labels = {
        "total_work": "ИТОГО РАБОТА",
        "total_material": "ИТОГО МАТЕРИАЛ",
        "total_without_nds": "ИТОГО БЕЗ НДС",
        "nds_amount": "НДС",
        "total_with_nds": "ИТОГО С НДС",
    }
    for key, db_value in pairs:
        file_value = file_totals.get(key)
        if file_value is None:
            continue
        if abs(float(db_value or 0.0) - float(file_value)) > 0.01:
            report.totals_mismatch.append(
                f"{labels[key]}: в файле {file_value:.2f}, рассчитано {float(db_value or 0.0):.2f}"
            )


def _recalculate_totals(db: Session, smeta: Smeta) -> None:
    """Итоги как в smeta_service: итог позиции = кол-во × цена, НДС из договора."""
    items = (
        db.query(SmetaItem)
        .filter(SmetaItem.smeta_id == smeta.id)
        .order_by(SmetaItem.sort_order)
        .all()
    )
    total_work = 0.0
    total_material = 0.0
    for item in items:
        total = round(float(item.quantity or 0) * float(item.price or 0), 2)
        item.total_without_nds = total
        if item.item_type == "work":
            total_work += total
        else:
            total_material += total
    total_without_nds = round(total_work + total_material, 2)
    nds_percent = DEFAULT_NDS_RATE / 100.0
    if smeta.dogovor and smeta.dogovor.nds_rate:
        try:
            nds_percent = float(smeta.dogovor.nds_rate.rate) / 100.0
        except (TypeError, ValueError):
            pass
    nds_amount = round(total_without_nds * nds_percent, 2)
    smeta.total_work = total_work
    smeta.total_material = total_material
    smeta.total_without_nds = total_without_nds
    smeta.nds_amount = nds_amount
    smeta.total_with_nds = round(total_without_nds + nds_amount, 2)
    db.flush()
