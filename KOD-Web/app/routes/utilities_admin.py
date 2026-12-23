"""Утилиты администратора: импорт смет из Excel-файлов.

GET  /utilities — форма загрузки + краткая статистика.
POST /utilities/import-smeta — разбор файла и предпросмотр: смета показывается
на странице подтверждения вместе с договором из шапки файла, сопоставлением
со справочником договоров программы и ставкой НДС (из файла и из программы).
POST /utilities/import-smeta/confirm — финальный импорт.
Доступ — только администратор (Depends(require_admin)).
"""

import re
import time
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.access import require_admin
from app.config import DATA_DIR, MAX_UPLOAD_MB, templates
from app.db import get_db
from app.models import Dogovor, Smeta, User
from app.services import settings_service
from app.services import smeta_import_service as svc
from app.services.smeta_import_service import import_smeta, parse_smeta_file

router = APIRouter()

_IMPORT_TMP = Path(DATA_DIR) / "import_tmp"

# Реквизиты фирмы (п.5 ТЗ): ключи настроек и человекочитаемые подписи
COMPANY_FIELDS = [
    ("company_name", "Наименование фирмы"),
    ("company_branch", "Отделение (ИНН/КПП)"),
    ("company_email", "E-mail фирмы"),
]


def _redirect(msg: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(
        f"/utilities?msg={quote(msg)}&msg_type={msg_type}",
        status_code=303,
    )


def _import_tmp_dir() -> Path:
    _IMPORT_TMP.mkdir(parents=True, exist_ok=True)
    return _IMPORT_TMP


def _cleanup_old_import_files(max_age_hours: int = 24) -> None:
    cutoff = time.time() - max_age_hours * 3600
    for path in _import_tmp_dir().glob("*.xlsx"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _save_import_file(data: bytes) -> str:
    token = uuid.uuid4().hex
    (_import_tmp_dir() / f"{token}.xlsx").write_bytes(data)
    return token


def _import_file_path(token: str) -> Path | None:
    if not re.fullmatch("[0-9a-f]{32}", token or ""):
        return None
    path = _import_tmp_dir() / f"{token}.xlsx"
    if path.exists():
        return path
    return None


@router.get("/utilities")
async def utilities_page(
    request: Request,
    msg: str = "",
    msg_type: str = "info",
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
):
    stats = {
        "smetas": db.query(Smeta).count(),
    }
    company = {key: settings_service.get_setting(db, key, "") for key, _ in COMPANY_FIELDS}
    return templates.TemplateResponse(
        request,
        "utilities.html",
        {
            "msg": msg,
            "msg_type": msg_type if msg_type in ("success", "danger", "warning", "info") else "info",
            "max_upload_mb": MAX_UPLOAD_MB,
            "stats": stats,
            "actor": actor,
            "company": company,
            "company_fields": COMPANY_FIELDS,
        },
    )


@router.post("/utilities/company")
async def utilities_company_save(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Сохранение реквизитов фирмы (п.5 ТЗ)."""
    form = await request.form()
    saved = []
    for key, _label in COMPANY_FIELDS:
        value = str(form.get(key, "") or "").strip()
        settings_service.set_setting(db, key, value)
        saved.append(value)
    from urllib.parse import quote
    return RedirectResponse(
        f"/utilities?msg={quote('Реквизиты фирмы сохранены')}&msg_type=success",
        status_code=303,
    )


def _dogovor_options(db: Session, header: dict):
    """Сопоставление договора из файла со справочником программы.

    Возвращает (найденный договор | None, точное совпадение, список кандидатов).
    """
    number = (header.get("dogovor_number") or "").strip()
    exact = svc.find_dogovor_match(db, number)
    if exact is not None:
        return exact, True, []
    candidates = []
    if number:
        digits = re.sub(r"\D", "", number)
        for dogovor in db.query(Dogovor).order_by(Dogovor.number).all():
            if digits and digits in re.sub(r"\D", "", dogovor.number or ""):
                candidates.append(dogovor)
    return None, False, candidates[:10]


@router.post("/utilities/import-smeta")
async def utilities_import_smeta(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".xlsx"):
        return _redirect("Ошибка: файл должен быть в формате .xlsx", "danger")
    if file.size is not None and file.size > MAX_UPLOAD_MB * 1024 * 1024:
        return _redirect(f"Ошибка: файл больше {MAX_UPLOAD_MB} МБ", "danger")
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        return _redirect(f"Ошибка: файл больше {MAX_UPLOAD_MB} МБ", "danger")
    if not data:
        return _redirect("Ошибка: файл пуст", "danger")

    try:
        parsed = await run_in_threadpool(parse_smeta_file, BytesIO(data))
    except Exception as exc:
        return _redirect(f"Ошибка чтения файла: {exc}", "danger")

    if parsed.get("errors"):
        return _redirect(f"Импорт не выполнен: {'; '.join(parsed['errors'])}", "danger")
    if not parsed.get("items"):
        return _redirect("Импорт не выполнен: в файле не найдено ни одной позиции", "danger")

    header = parsed.get("header") or {}
    file_number = (header.get("dogovor_number") or "").strip()
    matched, exact, candidates = _dogovor_options(db, header)
    program_rate = svc.dogovor_nds_rate(matched)
    file_rate = parsed.get("file_nds_rate")

    # Смета может быть создана сразу, если договор найден точно и ставки согласуются
    can_autocreate = exact and (
        file_rate is None or abs(file_rate - program_rate) < 0.01
    )

    if can_autocreate:
        smeta, report = import_smeta(db, parsed, created_by=admin.id if admin else None)
        if smeta is None:
            return _redirect(f"Импорт не выполнен: {'; '.join(report.warnings)}", "danger")
        message = f"«{smeta.full_number}» (id {smeta.id}). {report.message()}"
        return _redirect(message, "success" if not report.totals_mismatch else "warning")

    # Шаг подтверждения: сохраняем файл и показываем предпросмотр
    _cleanup_old_import_files()
    token = _save_import_file(data)
    return templates.TemplateResponse(
        request,
        "utilities_import_confirm.html",
        {
            "token": token,
            "file_name": filename,
            "header": header,
            "items": parsed.get("items") or [],
            "totals": parsed.get("totals") or {},
            "file_nds_rate": file_rate,
            "program_nds_rate": program_rate,
            "file_dogovor_number": file_number,
            "file_dogovor_str": header.get("dogovor_str") or "",
            "matched_dogovor": matched,
            "exact_match": exact,
            "candidates": candidates,
            "dogovory": db.query(Dogovor).order_by(Dogovor.number).all(),
            "max_upload_mb": MAX_UPLOAD_MB,
        },
    )


@router.post("/utilities/import-smeta/confirm")
async def utilities_import_confirm(
    request: Request,
    token: str = Form(""),
    dogovor_choice: str = Form("existing"),
    dogovor_id: int = Form(None),
    dogovor_number: str = Form(""),
    file_name: str = Form(""),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    path = _import_file_path(token)
    if path is None:
        return _redirect(
            "Файл не найден или устарел — загрузите смету заново", "danger"
        )

    override = None
    if dogovor_choice == "none":
        override = None
    elif dogovor_choice == "existing":
        if not dogovor_id:
            return _redirect("Выберите договор из списка", "danger")
        dogovor = db.get(Dogovor, dogovor_id)
        if dogovor is None:
            return _redirect("Выбранный договор не найден", "danger")
        override = dogovor
    elif dogovor_choice == "new":
        number = (dogovor_number or "").strip()
        if not number:
            return _redirect("Укажите номер нового договора", "danger")
        if len(number) > 100:
            return _redirect("Номер договора не длиннее 100 символов", "danger")
        existing = svc.find_dogovor_match(db, number)
        if existing is not None:
            override = existing
        else:
            rate = svc._default_nds_rate(db)
            override = Dogovor(
                number=number,
                contractor_name="ВЭК СЕРВИС",
                contractor_branch="",
                contractor_email="",
                nds_rate_id=rate.id if rate else None,
            )
            db.add(override)
            db.flush()

    try:
        parsed = await run_in_threadpool(parse_smeta_file, path)
    except Exception as exc:
        return _redirect(f"Ошибка чтения файла: {exc}", "danger")

    try:
        smeta, report = import_smeta(
            db, parsed, created_by=admin.id if admin else None,
            dogovor_override=override,
        )
    except Exception as exc:
        db.rollback()
        return _redirect(f"Ошибка импорта: {exc}", "danger")

    try:
        path.unlink()
    except OSError:
        pass

    if smeta is None:
        return _redirect(f"Импорт не выполнен: {'; '.join(report.warnings)}", "danger")
    message = f"«{smeta.full_number}» (id {smeta.id}). {report.message()}"
    return _redirect(message, "success" if not report.totals_mismatch else "warning")
