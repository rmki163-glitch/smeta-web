"""
Маршруты для отображения HTML-страниц на базе Jinja2.
ПОЛНАЯ СТАБИЛИЗИРОВАННАЯ ВЕРСИЯ БЕЗ СИНТАКСИЧЕСКИХ ОШИБОК И ДУБЛЕЙ.
"""

import io
import os
import re
import time
import uuid
from datetime import date
from pathlib import Path
from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Request, Form, Query, Depends, Body, File, UploadFile
from fastapi.responses import RedirectResponse, FileResponse, JSONResponse
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import case, cast, Float, func, or_, false as sqlalchemy_false
from starlette.concurrency import run_in_threadpool

from app.access import (
    can_access_smeta, can_change_status, can_delete_smeta, can_edit_smeta, current_user, is_manager, require_admin, require_manager,
)

from app.config import templates, DATA_DIR, MAX_UPLOAD_MB
from app.db import get_db
from app.models import (
    Zakazchik, Dogovor, Tarif, TarifVersion, Smeta, SmetaItem, SmetaCost, SmetaApproval, WorkType, Unit, NdsRate, User, ROLE_ADMIN, ROLE_ENGINEER,
    CatalogGroup,
)
from app.services import tarif_service, smeta_service, export_service, smeta_approval_service
from app.services import catalog_group_service
from app.services.tarif_import import parse_tarif_file, import_tarif_versioned
from app.services.smeta_cost_service import (
    CASH_RETENTION_RATE, get_costs_by_smeta, update_cost, calculate_profitability, add_cost, delete_cost, patch_cost,
    calculate_contractor_payout, get_contractor_margin,
)

from app.services import settings_service

router = APIRouter()


_tarif_search_cache: dict = {}
_TARIF_CACHE_TTL = 300
TARIF_PAGE_LIMITS = (2, 50, 100, 150, 200)

_ANALYTICS_STATUS_LABELS = {
    "draft": "Черновик",
    "on_approval": "На согласовании",
    "approved": "Согласована",
    "paid": "Оплачена",
    "archived": "Архив",
}
_ANALYTICS_GROUPS = {
    "smeta": "По сметам",
    "store": "По магазинам",
    "work_type": "По типам работ",
    "month": "По месяцам",
    "status": "По статусам",
    "author": "По авторам",
}


def _access_denied(request: Request, message: str = "Недостаточно прав для этого действия", json_mode: bool = False):
    if json_mode:
        return JSONResponse({"ok": False, "error": message}, status_code=403)
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status_code=403,
    )


def _manage_denied(request: Request):
    """Заглушка-ответ для инженера на действия менеджера/админа (справочники)."""
    if is_manager(current_user(request)):
        return None
    return _access_denied(request, "Действие доступно менеджеру или администратору")


def _admin_denied(request: Request):
    user = current_user(request)
    if user is not None and user.role == ROLE_ADMIN:
        return None
    return _access_denied(request, "Действие доступно только администратору")


def _allowed_store_ids(request: Request):
    """Магазины, доступные инженеру (None — ограничений нет)."""
    return getattr(request.state, "allowed_store_ids", None)


def _smeta_for_view(db: Session, request: Request, smeta_id: int, json_mode: bool = False):
    """Смета, доступная текущему пользователю (иначе — готовый ответ с ошибкой)."""
    smeta = db.get(Smeta, smeta_id)
    if smeta is None:
        if json_mode:
            return None, JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
        return None, templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404,
        )
    if not can_access_smeta(current_user(request), smeta, _allowed_store_ids(request)):
        return smeta, _access_denied(request, "Смета принадлежит другому пользователю", json_mode)
    return smeta, None


def _smeta_for_edit(db: Session, request: Request, smeta_id: int, json_mode: bool = False):
    """Смета, которую текущий пользователь вправе изменять (не архив, свой или менеджер/админ)."""
    smeta = db.get(Smeta, smeta_id)
    if smeta is None:
        if json_mode:
            return None, JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
        return None, templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404,
        )
    user = current_user(request)
    allowed = _allowed_store_ids(request)
    if not can_access_smeta(user, smeta, allowed):
        return smeta, _access_denied(request, "Смета принадлежит другому пользователю", json_mode)
    if not can_edit_smeta(user, smeta, allowed):
        return smeta, _access_denied(request, "Смета в архиве — доступна только для просмотра", json_mode)
    return smeta, None


def _optional_float(value, label: str, errors: list) -> float | None:
    """Безопасно читает число из query-параметра (пустая строка -> None)."""
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except (TypeError, ValueError):
        errors.append(label)
        return None


def _owns_item(item: SmetaItem | None, smeta_id: int) -> bool:
    return item is not None and item.smeta_id == smeta_id


def _owns_cost(cost: SmetaCost | None, smeta_id: int) -> bool:
    return cost is not None and cost.smeta_id == smeta_id


@router.get("/")
async def index(request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    allowed = _allowed_store_ids(request)
    smeta_query = db.query(Smeta)
    if user is not None and user.role == ROLE_ENGINEER:
        smeta_query = smeta_query.filter(
            or_(
                Smeta.created_by == user.id,
                Smeta.is_imported.is_(True),
            )
        )
    if allowed is not None:
        smeta_query = smeta_query.filter(Smeta.zakazchik_id.in_(allowed))
    zakazchiki_query = db.query(Zakazchik)
    if allowed is not None:
        zakazchiki_query = zakazchiki_query.filter(Zakazchik.id.in_(allowed))
    stats = {
        "zakazchiki_count": zakazchiki_query.count(),
        "dogovory_count": db.query(Dogovor).count(),
        "tarif_count": db.query(Tarif).count(),
        "smeta_count": smeta_query.count(),
    }
    return templates.TemplateResponse(request, "index.html", {"stats": stats})


@router.get("/zakazchiki")
async def zakazchiki_page(request: Request, db: Session = Depends(get_db)):
    allowed = _allowed_store_ids(request)
    query = db.query(Zakazchik)
    if allowed is not None:
        query = query.filter(Zakazchik.id.in_(allowed))
    return templates.TemplateResponse(request, "zakazchiki.html", {"items": query.all()})


@router.get("/zakazchiki/create")
async def zakazchik_create_form(request: Request, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    return templates.TemplateResponse(
        request, "zakazchik_form.html",
        {"zakazchik": None, "all_groups": catalog_group_service.get_all_groups(db, only_active=True)},
    )


@router.post("/zakazchiki/create")
async def zakazchik_create_submit(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    address: str = Form(""),
    store_code: str = Form(""),
    catalog_group_ids: List[str] = Form([]),
    new_group_code: str = Form(""),
    new_group_name: str = Form(""),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    existing = db.query(Zakazchik).filter(Zakazchik.code == code.strip()).first()
    if existing:
        return templates.TemplateResponse(
            request, "zakazchik_form.html",
            {"zakazchik": None, "error": f"Заказчик с кодом '{code}' уже существует!"},
            status_code=400,
        )
    new_zakazchik = Zakazchik(
        code=code.strip(),
        name=name.strip(),
        address=address.strip(),
        store_code=store_code.strip() or None,
    )
    db.add(new_zakazchik)
    db.commit()

    # Группы доступа: выбранные чекбоксы + inline-добавленная группа
    group_ids = [int(gid) for gid in catalog_group_ids if str(gid).isdigit()]
    if (new_group_code or "").strip():
        group = catalog_group_service.get_or_create_group(db, new_group_code, new_group_name)
        db.commit()
        group_ids.append(group.id)
    if group_ids:
        catalog_group_service.set_zakazchik_groups(db, new_zakazchik.id, group_ids)
    return RedirectResponse(url="/zakazchiki", status_code=303)


@router.get("/zakazchiki/{zakazchik_id}/edit")
async def zakazchik_edit_form(request: Request, zakazchik_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if not zakazchik:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Заказчик не найден"}, status_code=404,
        )
    return templates.TemplateResponse(
        request, "zakazchik_form.html",
        {
            "zakazchik": zakazchik,
            "all_groups": catalog_group_service.get_all_groups(db, only_active=True),
            "selected_group_ids": {g.id for g in catalog_group_service.get_zakazchik_groups(db, zakazchik_id)},
        },
    )


@router.post("/zakazchiki/{zakazchik_id}/edit")
async def zakazchik_edit_submit(
    request: Request,
    zakazchik_id: int,
    code: str = Form(...),
    name: str = Form(...),
    address: str = Form(""),
    store_code: str = Form(""),
    catalog_group_ids: List[str] = Form([]),
    new_group_code: str = Form(""),
    new_group_name: str = Form(""),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if zakazchik:
        existing = (
            db.query(Zakazchik)
            .filter(Zakazchik.code == code.strip(), Zakazchik.id != zakazchik_id)
            .first()
        )
        if existing:
            return templates.TemplateResponse(
                request, "zakazchik_form.html",
                {"zakazchik": zakazchik, "error": f"Заказчик с кодом '{code}' уже существует!"},
                status_code=400,
            )
        zakazchik.code = code.strip()
        zakazchik.name = name.strip()
        zakazchik.address = address.strip()
        zakazchik.store_code = store_code.strip() or None
        db.commit()

        # Группы: атомарно (удалить лишние, добавить новые) + inline-группа
        group_ids = [int(gid) for gid in catalog_group_ids if str(gid).isdigit()]
        if (new_group_code or "").strip():
            group = catalog_group_service.get_or_create_group(db, new_group_code, new_group_name)
            db.commit()
            group_ids.append(group.id)
        catalog_group_service.set_zakazchik_groups(db, zakazchik_id, group_ids)
    return RedirectResponse(url="/zakazchiki", status_code=303)


@router.post("/zakazchiki/{zakazchik_id}/delete")
async def zakazchik_delete(request: Request, zakazchik_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if zakazchik:
        smetas_count = db.query(Smeta).filter(Smeta.zakazchik_id == zakazchik_id).count()
        if smetas_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить заказчика '{zakazchik.name}': у него есть {smetas_count} смет(ы)."},
                status_code=400,
            )
        db.delete(zakazchik)
        db.commit()
    return RedirectResponse(url="/zakazchiki", status_code=303)


@router.get("/dogovory")
async def dogovory_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(Dogovor).all()
    return templates.TemplateResponse(request, "dogovory.html", {"items": items})


@router.get("/dogovory/create")
async def dogovor_create_form(request: Request, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    nds_rates = db.query(NdsRate).all()
    company = {
        "company_name": settings_service.get_setting(db, "company_name", "ВЭК СЕРВИС"),
        "company_branch": settings_service.get_setting(db, "company_branch", "4074177000"),
        "company_email": settings_service.get_setting(db, "company_email", "mohovm@vekservis.ru"),
    }
    return templates.TemplateResponse(
        request, "dogovor_form.html",
        {"nds_rates": nds_rates, "dogovor": None, **company},
    )


@router.post("/dogovory/create")
async def dogovor_create_submit(
    request: Request,
    number: str = Form(...),
    contractor_name: str = Form(...),
    contractor_branch: str = Form(...),
    contractor_email: str = Form(...),
    nds_rate_id: int = Form(...),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    new_dogovor = Dogovor(
        number=number.strip(),
        contractor_name=contractor_name.strip(),
        contractor_branch=contractor_branch.strip(),
        contractor_email=contractor_email.strip(),
        nds_rate_id=nds_rate_id,
    )
    db.add(new_dogovor)
    db.commit()
    return RedirectResponse(url="/dogovory", status_code=303)


@router.get("/dogovory/{dogovor_id}/edit")
async def dogovor_edit_form(request: Request, dogovor_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    dogovor = db.get(Dogovor, dogovor_id)
    if not dogovor:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Договор не найден"}, status_code=404,
        )
    nds_rates = db.query(NdsRate).all()
    company = {
        "company_name": settings_service.get_setting(db, "company_name", "ВЭК СЕРВИС"),
        "company_branch": settings_service.get_setting(db, "company_branch", "4074177000"),
        "company_email": settings_service.get_setting(db, "company_email", "mohovm@vekservis.ru"),
    }
    return templates.TemplateResponse(
        request, "dogovor_form.html", {"nds_rates": nds_rates, "dogovor": dogovor, **company},
    )


@router.post("/dogovory/{dogovor_id}/edit")
async def dogovor_edit_submit(
    request: Request,
    dogovor_id: int,
    number: str = Form(...),
    contractor_name: str = Form(...),
    contractor_branch: str = Form(...),
    contractor_email: str = Form(...),
    nds_rate_id: int = Form(...),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    dogovor = db.get(Dogovor, dogovor_id)
    if dogovor:
        dogovor.number = number.strip()
        dogovor.contractor_name = contractor_name.strip()
        dogovor.contractor_branch = contractor_branch.strip()
        dogovor.contractor_email = contractor_email.strip()
        dogovor.nds_rate_id = nds_rate_id
        db.commit()

        smeta_service.recalculate_dogovor_smetas(db, dogovor_id)
    return RedirectResponse(url="/dogovory", status_code=303)


@router.post("/dogovory/{dogovor_id}/delete")
async def dogovor_delete(request: Request, dogovor_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    dogovor = db.get(Dogovor, dogovor_id)
    if dogovor:
        bound = db.query(Smeta).filter(Smeta.dogovor_id == dogovor_id).all()
        smetas_count = len(bound)
        if smetas_count > 0:
            archived_count = sum(1 for s in bound if s.status == "archived")
            imported_count = sum(1 for s in bound if getattr(s, "is_imported", False))
            parts = [f"Невозможно удалить договор '{dogovor.number}': к нему привязано {smetas_count} смет(ы)."]
            if archived_count:
                parts.append(
                    f"Из них {archived_count} в архиве — они скрыты в общем списке; откройте «Архивные» в разделе «Сметы» и удалите их (кнопка 🗑 доступна менеджеру/администратору)."
                )
            if imported_count > archived_count:
                parts.append(
                    f"Также есть импортированные сметы ({imported_count}) — удалять их может менеджер или администратор."
                )
            return templates.TemplateResponse(
                request, "error.html",
                {"message": " ".join(parts)},
                status_code=400,
            )
        bases_count = (
            db.query(TarifVersion)
            .filter(TarifVersion.dogovor_id == dogovor_id)
            .count()
        )
        if bases_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить договор '{dogovor.number}': по нему есть базы расценок ({bases_count}). Удалите их в разделе «Управление расценками»."},
                status_code=400,
            )
        db.delete(dogovor)
        db.commit()
    return RedirectResponse(url="/dogovory", status_code=303)


@router.get("/work-types")
async def work_types_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(WorkType).all()
    return templates.TemplateResponse(request, "work_types.html", {"items": items})


@router.get("/work-types/create")
async def work_type_create_form(request: Request):
    denied = _manage_denied(request)
    if denied:
        return denied
    return templates.TemplateResponse(request, "work_type_form.html", {"work_type": None})


@router.post("/work-types/create")
async def work_type_create_submit(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    existing = db.query(WorkType).filter(WorkType.code == code.strip().upper()).first()
    if existing:
        return templates.TemplateResponse(
            request, "work_type_form.html",
            {"work_type": None, "error": f"Тип работ с кодом '{code}' уже существует!"},
            status_code=400,
        )
    new_work_type = WorkType(
        code=code.strip().upper(),
        name=name.strip(),
        description=description.strip(),
    )
    db.add(new_work_type)
    db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.get("/work-types/{work_type_id}/edit")
async def work_type_edit_form(request: Request, work_type_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    work_type = db.get(WorkType, work_type_id)
    if not work_type:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Тип работ не найден"}, status_code=404,
        )
    return templates.TemplateResponse(request, "work_type_form.html", {"work_type": work_type})


@router.post("/work-types/{work_type_id}/edit")
async def work_type_edit_submit(
    request: Request,
    work_type_id: int,
    code: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    denied = _manage_denied(request)
    if denied:
        return denied
    work_type = db.get(WorkType, work_type_id)
    if work_type:
        existing = (
            db.query(WorkType)
            .filter(WorkType.code == code.strip().upper(), WorkType.id != work_type_id)
            .first()
        )
        if existing:
            return templates.TemplateResponse(
                request, "work_type_form.html",
                {"work_type": work_type, "error": f"Тип работ с кодом '{code}' уже существует!"},
                status_code=400,
            )
        work_type.code = code.strip().upper()
        work_type.name = name.strip()
        work_type.description = description.strip()
        db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.post("/work-types/{work_type_id}/delete")
async def work_type_delete(request: Request, work_type_id: int, db: Session = Depends(get_db)):
    denied = _manage_denied(request)
    if denied:
        return denied
    work_type = db.get(WorkType, work_type_id)
    if work_type:
        smetas_count = db.query(Smeta).filter(Smeta.work_type_id == work_type_id).count()
        if smetas_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить тип работ '{work_type.name}': используется в {smetas_count} смет(ах)."},
                status_code=400,
            )
        db.delete(work_type)
        db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.get("/tarif")
async def tarif_page(
    request: Request,
    zakazchik: str = Query(None),
    category: str = Query(None),
    catalog_description: str = Query(None),
    description: str = Query(None),
    contract_number: str = Query(None),
    lm_code: str = Query(None),
    catalog_line: str = Query(None),
    price_from: str = Query(None),
    price_to: str = Query(None),
    unit: str = Query(None),
    nds_rate: str = Query(None),
    limit: str = Query(None),
    page: str = Query(None),
    msg: str = Query(None),
    msg_type: str = Query(None),
    db: Session = Depends(get_db),
):
    stats = {"tarif_count": tarif_service.active_tarif_query(db).count()}
    zakazchiki_for_filter = catalog_group_service.zakazchiki_with_groups(db)
    contract_numbers = tarif_service.get_unique_contract_numbers(db)
    categories = tarif_service.get_unique_categories(db)

    page_limit = 50
    try:
        if limit is not None:
            page_limit = int(limit)
    except (TypeError, ValueError):
        pass
    if page_limit not in TARIF_PAGE_LIMITS:
        page_limit = 50

    errors: List[str] = []
    pf = _optional_float(price_from, "цена «от»", errors)
    pt = _optional_float(price_to, "цена «до»", errors)
    nds_val = _optional_float(nds_rate, "ставка НДС", errors)
    if errors:
        msg = "Некорректное значение: " + ", ".join(errors)
        msg_type = "danger"

    zak_val = (zakazchik or "").strip()
    contract_val = (contract_number or "").strip()
    lm_val = (lm_code or "").strip()
    line_val = (catalog_line or "").strip()

    # Группы выбранного заказчика (для фильтра по catalog_group)
    zak_group_codes: List[str] = []
    zak_id_selected: int | None = None
    if zak_val and zak_val != "__none__":
        try:
            zak_id_selected = int(zak_val)
        except (TypeError, ValueError):
            zak_id_selected = None
        if zak_id_selected:
            zak_group_codes = catalog_group_service.get_zakazchik_group_codes(db, zak_id_selected)

    has_filters = bool(
        zak_val
        or (category and category.strip())
        or (catalog_description and catalog_description.strip())
        or (description and description.strip())
        or contract_val
        or lm_val
        or line_val
        or (unit and unit.strip())
        or pf is not None
        or pt is not None
        or nds_val is not None
    )

    def _apply_filters(query):
        if zak_val:
            if zak_val == "__none__":
                # Позиции, чей код группы не привязан ни к одному активному заказчику
                bound_codes = {
                    g.code
                    for g in db.query(CatalogGroup).filter(CatalogGroup.is_active.is_(True)).all()
                }
                linked = {
                    g.code
                    for z in catalog_group_service.zakazchiki_with_groups(db)
                    for g in catalog_group_service.get_zakazchik_groups(db, z.id)
                }
                unbound = bound_codes - linked
                query = query.filter(
                    or_(
                        Tarif.catalog_group.is_(None),
                        func.trim(Tarif.catalog_group) == "",
                        Tarif.catalog_group.in_(unbound) if unbound else sqlalchemy_false(),
                    )
                )
            elif zak_group_codes:
                query = query.filter(Tarif.catalog_group.in_(zak_group_codes))
            else:
                # Заказчик выбран, но активные группы удалены — пусто
                query = query.filter(sqlalchemy_false())
        if contract_val:
            if contract_val == "__none__":
                query = query.filter(
                    or_(
                        Tarif.contract_number.is_(None),
                        Tarif.contract_number == "",
                    )
                )
            else:
                query = query.filter(Tarif.contract_number == contract_val)
        if category and category.strip():
            query = query.filter(Tarif.category == category.strip())
        if catalog_description and catalog_description.strip():
            query = query.filter(tarif_service._like_ci(Tarif.catalog_description, catalog_description))
        if description and description.strip():
            query = query.filter(tarif_service._like_ci(Tarif.description, description))
        if lm_val:
            query = query.filter(tarif_service._like_ci(Tarif.lm_code, lm_val))
        if line_val:
            query = query.filter(Tarif.catalog_line.like(f"%{line_val}%"))
        if pf is not None:
            query = query.filter(Tarif.price >= pf)
        if pt is not None:
            query = query.filter(Tarif.price <= pt)
        if unit and unit.strip():
            query = query.filter(Tarif.unit == unit.strip())
        if nds_val is not None:
            query = query.filter(cast(Tarif.nds_rate, Float) == nds_val)
        return query

    if has_filters:
        base = _apply_filters(tarif_service.active_tarif_query(db))
    else:
        base = tarif_service.active_tarif_query(db)

    # Сортировка по ТЗ: группа → договор → категория → описание → № каталога и строки
    base = base.order_by(
        func.smeta_lower(func.coalesce(Tarif.catalog_group, "")),
        func.smeta_lower(func.coalesce(Tarif.contract_number, "")),
        func.smeta_lower(func.coalesce(Tarif.category, "")),
        func.smeta_lower(func.coalesce(Tarif.description, "")),
        func.coalesce(Tarif.catalog_line, ""),
    )

    total_count = base.count()
    total_pages = max(1, (total_count + page_limit - 1) // page_limit)

    current_page = 1
    try:
        if page is not None and str(page).strip():
            current_page = int(page)
    except (TypeError, ValueError):
        current_page = 1
    if current_page < 1:
        current_page = 1
    if current_page > total_pages:
        current_page = total_pages

    items = base.offset((current_page - 1) * page_limit).limit(page_limit).all()

    # Код → имя группы для колонки «Группа»
    group_names = {
        g.code: g.name
        for g in db.query(CatalogGroup).filter(CatalogGroup.is_active.is_(True)).all()
    }

    return templates.TemplateResponse(
        request, "tarif.html",
        {
            "items": items,
            "categories": categories,
            "contract_numbers": contract_numbers,
            "zakazchiki_for_filter": zakazchiki_for_filter,
            "group_names": group_names,
            "stats": stats,
            "nds_rates": db.query(NdsRate).all(),
            "filters": {
                "zakazchik": zak_val,
                "category": category or "",
                "catalog_description": catalog_description or "",
                "description": description or "",
                "contract_number": contract_val,
                "lm_code": lm_val,
                "catalog_line": line_val,
                "price_from": price_from or "",
                "price_to": price_to or "",
                "unit": unit or "",
                "nds_rate": nds_rate or "",
            },
            "page_limit": page_limit,
            "page_limits": TARIF_PAGE_LIMITS,
            "has_filters": has_filters,
            "current_page": current_page,
            "total_pages": total_pages,
            "total_count": total_count,
            "has_prev": current_page > 1,
            "has_next": current_page < total_pages,
            "msg": msg,
            "msg_type": msg_type,
        },
    )


@router.get("/tarif/customer-items")
async def tarif_customer_items_ajax(
    request: Request,
    zakazchik: str = Query(""),
    page: str = Query("1"),
    limit: str = Query("50"),
    db: Session = Depends(get_db),
):
    """AJAX мгновенного вывода расценок заказчика (п.B5 ТЗ 27.12).

    Все позиции активной версии, у которых catalog_group входит в ЛЮБУЮ
    группу заказчика (IN); пагинация сетевой версии сохраняется.
    """
    value = (zakazchik or "").strip()
    if not value:
        return JSONResponse({"ok": True, "items": [], "total_count": 0, "page": 1, "total_pages": 1})

    page_limit = 50
    try:
        if limit:
            page_limit = int(limit)
    except (TypeError, ValueError):
        pass
    if page_limit not in TARIF_PAGE_LIMITS:
        page_limit = 50

    query = tarif_service.active_tarif_query(db)
    if value == "__none__":
        bound_codes = {
            g.code
            for g in db.query(CatalogGroup).filter(CatalogGroup.is_active.is_(True)).all()
        }
        linked = {
            g.code
            for z in catalog_group_service.zakazchiki_with_groups(db)
            for g in catalog_group_service.get_zakazchik_groups(db, z.id)
        }
        unbound = bound_codes - linked
        query = query.filter(
            or_(
                Tarif.catalog_group.is_(None),
                func.trim(Tarif.catalog_group) == "",
                Tarif.catalog_group.in_(unbound) if unbound else sqlalchemy_false(),
            )
        )
    else:
        try:
            zak_id = int(value)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "Некорректный заказчик"}, status_code=400)
        codes = catalog_group_service.get_zakazchik_group_codes(db, zak_id)
        if not codes:
            return JSONResponse({"ok": True, "items": [], "total_count": 0, "page": 1, "total_pages": 1})
        query = query.filter(Tarif.catalog_group.in_(codes))

    total_count = query.count()
    total_pages = max(1, (total_count + page_limit - 1) // page_limit)
    current_page = 1
    try:
        if page:
            current_page = int(page)
    except (TypeError, ValueError):
        current_page = 1
    current_page = max(1, min(current_page, total_pages))

    items = (
        query.order_by(
            func.smeta_lower(func.coalesce(Tarif.catalog_group, "")),
            func.smeta_lower(func.coalesce(Tarif.contract_number, "")),
            func.smeta_lower(func.coalesce(Tarif.category, "")),
            func.smeta_lower(func.coalesce(Tarif.description, "")),
            func.coalesce(Tarif.catalog_line, ""),
        )
        .offset((current_page - 1) * page_limit)
        .limit(page_limit)
        .all()
    )

    group_names = {
        g.code: g.name
        for g in db.query(CatalogGroup).filter(CatalogGroup.is_active.is_(True)).all()
    }
    return JSONResponse({
        "ok": True,
        "items": [
            {
                "id": t.id,
                "catalog_group": t.catalog_group or "",
                "group_label": (
                    f"{t.catalog_group} ({group_names[t.catalog_group]})"
                    if t.catalog_group and t.catalog_group in group_names
                    else (t.catalog_group or "")
                ),
                "contract_number": t.contract_number or "",
                "category": t.category or "",
                "description": t.description or "",
                "unit": t.unit or "",
                "price": float(t.price or 0),
                "nds_rate": t.nds_rate or "",
            }
            for t in items
        ],
        "total_count": total_count,
        "page": current_page,
        "total_pages": total_pages,
    })


@router.get("/tarif/categories")
async def tarif_categories_ajax(
    request: Request,
    contract_number: str = Query(""),
    db: Session = Depends(get_db),
):
    """AJAX: категории под выбранный договор (только активный каталог)."""
    value = (contract_number or "").strip()
    if not value or value == "__none__":
        categories = tarif_service.get_unique_categories(db)
    else:
        categories = tarif_service.get_unique_categories_by_contract(db, value)
    return JSONResponse({"ok": True, "categories": categories})


# ==================== ГРУППЫ ДОСТУПА КАТАЛОГА (п.B3 ТЗ 27.12) ====================

@router.get("/catalog-groups")
async def catalog_groups_page(request: Request, db: Session = Depends(get_db)):
    """Справочник групп доступа: код, имя, счётчик позиций, заказчики."""
    denied = _admin_denied(request)
    if denied:
        return denied
    groups = catalog_group_service.get_all_groups(db)
    usage = catalog_group_service.groups_usage(db)
    return templates.TemplateResponse(
        request, "catalog_groups.html",
        {
            "groups": groups,
            "usage": usage,
            "msg": request.query_params.get("msg", ""),
            "msg_type": request.query_params.get("msg_type", "info"),
        },
    )


@router.post("/catalog-groups/add")
async def catalog_group_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    """Добавить группу (или вернуть существующую, если код уже есть)."""
    denied = _admin_denied(request)
    if denied:
        return denied
    try:
        group = catalog_group_service.get_or_create_group(db, code, name)
        db.commit()
    except ValueError as e:
        return RedirectResponse(
            f"/catalog-groups?msg={quote(str(e))}&msg_type=danger", status_code=303
        )
    existed = "уже существует — открыта для редактирования" if group.id else ""
    msg = f"Группа «{group.code}» сохранена" + (f" ({existed})" if existed else "")
    return RedirectResponse(f"/catalog-groups?msg={quote(msg)}&msg_type=success", status_code=303)


@router.post("/catalog-groups/{group_id}/rename")
async def catalog_group_rename(
    request: Request,
    group_id: int,
    code: str = Form(...),
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    """Переименовать группу (код и/или человекочитаемое имя)."""
    denied = _admin_denied(request)
    if denied:
        return denied
    group = db.get(CatalogGroup, group_id)
    if group is None:
        return RedirectResponse(
            quote("/catalog-groups?msg=Группа не найдена&msg_type=danger"), status_code=303
        )
    new_code = (code or "").strip()
    if not new_code:
        return RedirectResponse(
            quote("/catalog-groups?msg=Код группы не может быть пустым&msg_type=danger"),
            status_code=303,
        )
    duplicate = catalog_group_service.get_group_by_code(db, new_code)
    if duplicate is not None and duplicate.id != group.id:
        return RedirectResponse(
            quote(f"/catalog-groups?msg=Код «{new_code}» уже у другой группы&msg_type=danger"),
            status_code=303,
        )
    group.code = new_code
    group.name = (name or "").strip() or None
    db.commit()
    return RedirectResponse(
        quote(f"/catalog-groups?msg=Группа «{new_code}» обновлена&msg_type=success"),
        status_code=303,
    )


@router.post("/catalog-groups/{group_id}/toggle")
async def catalog_group_toggle(
    request: Request,
    group_id: int,
    db: Session = Depends(get_db),
):
    """Деактивировать/активировать группу (удаление запрещено — на неё
    могут ссылаться позиции тарифа)."""
    denied = _admin_denied(request)
    if denied:
        return denied
    group = db.get(CatalogGroup, group_id)
    if group is None:
        return RedirectResponse(
            quote("/catalog-groups?msg=Группа не найдена&msg_type=danger"), status_code=303
        )
    group.is_active = not group.is_active
    db.commit()
    state = "активирована" if group.is_active else "деактивирована"
    return RedirectResponse(
        quote(f"/catalog-groups?msg=Группа «{group.code}» {state}&msg_type=success"),
        status_code=303,
    )


def _clear_tarif_catalog(db: Session) -> int:
    """Очищает каталог тарифа и историю баз, отвязывая позиции смет."""
    deleted = db.query(Tarif).count()

    db.query(SmetaItem).filter(SmetaItem.tarif_item_id.isnot(None)).update(
        {"tarif_item_id": None}, synchronize_session=False
    )

    db.query(Tarif).delete()
    db.query(TarifVersion).delete()
    db.commit()
    return deleted


def _tarif_flash_redirect(msg: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(
        url=f"/tarif/bases?msg={quote(msg)}&msg_type={msg_type}", status_code=303
    )


def _new_groups_notice(db: Session) -> str:
    """Уведомление п.B7: коды групп, появившиеся в тарифе, но отсутствующие
    в справочнике (создаются автоматически; пользователю — напоминание
    привязать их заказчикам). Не блокирует импорт."""
    created = catalog_group_service.ensure_groups_from_tarif(db)
    if not created:
        return ""
    codes = ", ".join(g.code for g in created[:15])
    suffix = f" и ещё {len(created) - 15}" if len(created) > 15 else ""
    return (
        f"Появились коды групп, не привязанные к заказчикам: {codes}{suffix}. "
        "Добавьте их в справочник «Группы доступа» и привяжите заказчикам"
    )


@router.get("/tarif/bases")
async def tarif_bases_page(
    request: Request,
    msg: str = Query(""),
    msg_type: str = Query("info"),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Модуль управления расценками: базы расценок и импорт новых прайсов."""
    versions = (
        db.query(TarifVersion)
        .options(joinedload(TarifVersion.dogovor), joinedload(TarifVersion.zakazchik))
        .order_by(TarifVersion.created_at.desc(), TarifVersion.id.desc())
        .all()
    )

    group_first = {}
    for version in versions:
        group_first.setdefault(_version_group_key(version), version.id)

    contract_delete_versions = {vid for vid in group_first.values()}

    return templates.TemplateResponse(
        request, "tarif_bases.html",
        {
            "versions": versions,
            "contract_delete_versions": contract_delete_versions,
            "dogovory": db.query(Dogovor).order_by(Dogovor.number).all(),
            "zakazchiki": db.query(Zakazchik).order_by(Zakazchik.name).all(),
            "nds_rates": db.query(NdsRate).all(),
            "stats": {
                "active": sum(1 for v in versions if not v.is_archived),
                "archived": sum(1 for v in versions if v.is_archived),
                "positions": tarif_service.active_tarif_query(db).count(),
            },
            "msg": msg,
            "msg_type": msg_type if msg_type in ("success", "danger", "warning", "info") else "info",
        },
    )


def _resolve_import_zakazchik(
    db: Session,
    zakazchik_id: int,
    new_code: str,
    new_name: str,
    new_address: str,
    new_store_code: str = "",
) -> tuple[int | None, str | None, str | None, str | None]:
    """Возвращает (id заказчика, имя, пояснение, текст ошибки).

    Один заказчик может иметь сколько угодно договоров: если введённый код
    уже есть в справочнике, импорт привязывается к существующему заказчику.
    """
    new_code = (new_code or "").strip()
    new_name = (new_name or "").strip()
    new_store_code = (new_store_code or "").strip()
    if new_name:
        if not new_code:
            return None, None, None, "Для нового заказчика укажите код (например, 013)"
        if len(new_code) > 10:
            return None, None, None, "Код заказчика не длиннее 10 символов"
        if len(new_store_code) > 10:
            return None, None, None, "Код магазина не длиннее 10 символов"
        exists = db.query(Zakazchik).filter(Zakazchik.code == new_code).first()
        if exists is not None:
            if new_store_code and not exists.store_code:
                exists.store_code = new_store_code
                db.commit()
            return exists.id, exists.name, "заказчик уже был в справочнике", None
        zakazchik = Zakazchik(
            code=new_code,
            store_code=new_store_code or None,
            name=new_name,
            address=(new_address or "").strip() or None,
        )
        db.add(zakazchik)
        db.commit()
        db.refresh(zakazchik)
        return zakazchik.id, zakazchik.name, "создан новый заказчик", None
    if zakazchik_id:
        zakazchik = db.get(Zakazchik, zakazchik_id)
        if zakazchik is None:
            return None, None, None, "Выбранный заказчик не найден"
        return zakazchik.id, zakazchik.name, None, None
    return None, None, None, None


_TARIF_IMPORT_TMP = Path(DATA_DIR) / "import_tmp"


def _version_group_key(version: TarifVersion) -> str:
    """Ключ договора базы: все базы одного договора удаляются вместе."""
    if version.dogovor_id:
        return f"d{version.dogovor_id}"
    return f"c{version.contract_number or ''}"


def _contract_groups(records: list) -> tuple[dict[str, list], int]:
    groups: dict[str, list] = {}
    skipped = 0
    for record in records:
        number = str(record.get("contract_number") or "").strip()
        if not number:
            skipped += 1
            continue
        groups.setdefault(number, []).append(record)
    return groups, skipped


def _import_tmp_dir() -> Path:
    _TARIF_IMPORT_TMP.mkdir(parents=True, exist_ok=True)
    return _TARIF_IMPORT_TMP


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


def _import_result_message(
    result: dict,
    contract: str,
    zakazchik_name: str | None,
    zakazchik_note: str | None,
    skipped: int = 0,
) -> str:
    parts = [f"Договор: {contract}", f"импортировано позиций: {result['imported']}"]
    if result["dogovory_created"]:
        parts.append("создан новый договор")
    if result["archived"]:
        parts.append(f"архивировано прежних баз: {result['archived']}")
    if result["locked"]:
        parts.append(f"переведено смет в режим просмотра: {result['locked']}")
    if zakazchik_name:
        note = f" ({zakazchik_note})" if zakazchik_note else ""
        parts.append(f"заказчик базы: {zakazchik_name}{note}")
    if skipped:
        parts.append(f"пропущено строк без № договора: {skipped}")
    return ". ".join(parts)


def _run_version_import(
    db: Session,
    records: list,
    dogovor_info: list,
    contract: str,
    *,
    file_name: str,
    nds_rate_id: int | None,
    zakazchik_pk: int | None,
    admin_id: int | None,
    create_dogovory: bool,
) -> dict:
    info = [
        item
        for item in dogovor_info
        if str(item.get("contract_number") or "").strip() == contract
    ]
    return import_tarif_versioned(
        db, records, info,
        file_name=file_name,
        nds_rate_id=nds_rate_id,
        zakazchik_id=zakazchik_pk,
        created_by=admin_id,
        create_dogovory=create_dogovory,
        archive_existing=True,
    )


def _delete_versions_with_prices(db: Session, versions: list[TarifVersion]) -> int:
    """Удаляет базы расценок вместе с их позициями, отвязывая позиции смет."""
    version_ids = [version.id for version in versions]
    if not version_ids:
        return 0

    tarif_ids = [
        row[0] for row in db.query(Tarif.id).filter(Tarif.version_id.in_(version_ids)).all()
    ]
    if tarif_ids:
        db.query(SmetaItem).filter(SmetaItem.tarif_item_id.in_(tarif_ids)).update(
            {"tarif_item_id": None}, synchronize_session=False
        )

    db.query(Tarif).filter(Tarif.version_id.in_(version_ids)).delete(
        synchronize_session=False
    )
    db.query(TarifVersion).filter(TarifVersion.id.in_(version_ids)).delete(
        synchronize_session=False
    )

    db.commit()
    return len(tarif_ids)


def _remove_unused_dogovors(db: Session, dogovor_ids: set[int]) -> int:
    """Удаляет договоры, у которых не осталось ни баз расценок, ни смет."""
    removed = 0
    for dogovor_id in sorted(dogovor_ids):
        dogovor = db.get(Dogovor, dogovor_id)
        if dogovor is None:
            continue
        if db.query(TarifVersion).filter(TarifVersion.dogovor_id == dogovor.id).count():
            continue
        if db.query(Smeta).filter(Smeta.dogovor_id == dogovor.id).count():
            continue
        db.delete(dogovor)
        removed += 1
    if removed:
        db.commit()
    return removed


@router.post("/tarif/import")
async def tarif_import_submit(
    request: Request,
    file: UploadFile = File(...),
    nds_rate_id: int = Form(None),
    skip_dogovor: bool = Form(False),
    zakazchik_id: int = Form(0),
    new_zakazchik_code: str = Form(""),
    new_zakazchik_name: str = Form(""),
    new_zakazchik_address: str = Form(""),
    new_zakazchik_store_code: str = Form(""),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Импорт новых расценок как новой базы расценок.

Один импорт — один договор. Если в файле несколько договоров, пользователь
выбирает нужный на следующем шаге (/tarif/import/confirm).
"""
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".xlsx"):
        return _tarif_flash_redirect("Ошибка: файл должен быть в формате .xlsx", "danger")
    if file.size is not None and file.size > MAX_UPLOAD_MB * 1024 * 1024:
        return _tarif_flash_redirect(
            f"Ошибка: файл больше {MAX_UPLOAD_MB} МБ", "danger"
        )
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        return _tarif_flash_redirect(
            f"Ошибка: файл больше {MAX_UPLOAD_MB} МБ", "danger"
        )
    try:
        records, dogovor_info = await run_in_threadpool(parse_tarif_file, io.BytesIO(data))
    except Exception as exc:
        return _tarif_flash_redirect(f"Ошибка чтения файла: {exc}", "danger")

    if not records:
        return _tarif_flash_redirect(
            "В файле не найдено ни одной позиции (проверьте заголовки таблицы)", "danger"
        )

    groups, skipped = _contract_groups(records)
    if not groups:
        return _tarif_flash_redirect(
            "В файле нет строк с № договора — импортировать нечего", "danger"
        )

    if len(groups) > 1:
        _cleanup_old_import_files()
        token = _save_import_file(data)
        return templates.TemplateResponse(
            request, "tarif_import_contracts.html",
            {
                "file_name": filename,
                "token": token,
                "contracts": [
                    {"number": number, "count": len(rows)}
                    for number, rows in sorted(groups.items())
                ],
                "skipped": skipped,
                "nds_rate_id": nds_rate_id,
                "skip_dogovor": skip_dogovor,
                "zakazchik_id": zakazchik_id or 0,
                "new_zakazchik_code": new_zakazchik_code,
                "new_zakazchik_name": new_zakazchik_name,
                "new_zakazchik_address": new_zakazchik_address,
                "new_zakazchik_store_code": new_zakazchik_store_code,
            },
        )

    contract = next(iter(groups))
    zakazchik_pk, zakazchik_name, zakazchik_note, error = _resolve_import_zakazchik(
        db, zakazchik_id,
        new_zakazchik_code, new_zakazchik_name,
        new_zakazchik_address, new_zakazchik_store_code,
    )
    if error:
        return _tarif_flash_redirect(error, "danger")

    result = _run_version_import(
        db, groups[contract], dogovor_info, contract,
        file_name=filename,
        nds_rate_id=nds_rate_id or None,
        zakazchik_pk=zakazchik_pk,
        admin_id=admin.id if admin else None,
        create_dogovory=not skip_dogovor,
    )
    _tarif_search_cache.clear()
    message = _import_result_message(result, contract, zakazchik_name, zakazchik_note, skipped)
    notice = _new_groups_notice(db)
    if notice:
        message += ". " + notice
    return _tarif_flash_redirect(message)


@router.post("/tarif/import/confirm")
async def tarif_import_confirm(
    request: Request,
    token: str = Form(""),
    contract: str = Form(""),
    file_name: str = Form(""),
    nds_rate_id: int = Form(None),
    skip_dogovor: bool = Form(False),
    zakazchik_id: int = Form(0),
    new_zakazchik_code: str = Form(""),
    new_zakazchik_name: str = Form(""),
    new_zakazchik_address: str = Form(""),
    new_zakazchik_store_code: str = Form(""),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Второй шаг импорта: загрузка расценок выбранного договора из файла."""
    path = _import_file_path(token)
    if path is None:
        return _tarif_flash_redirect(
            "Файл импорта не найден или устарел. Загрузите файл заново.", "danger"
        )

    try:
        records, dogovor_info = await run_in_threadpool(parse_tarif_file, path)
    except Exception as exc:
        return _tarif_flash_redirect(f"Ошибка чтения файла: {exc}", "danger")

    groups, skipped = _contract_groups(records)

    contract = (contract or "").strip()
    if contract not in groups:
        return _tarif_flash_redirect(
            "Выбранный договор не найден в загруженном файле", "danger"
        )

    zakazchik_pk, zakazchik_name, zakazchik_note, error = _resolve_import_zakazchik(
        db, zakazchik_id,
        new_zakazchik_code, new_zakazchik_name,
        new_zakazchik_address, new_zakazchik_store_code,
    )
    if error:
        return _tarif_flash_redirect(error, "danger")

    result = _run_version_import(
        db, groups[contract], dogovor_info, contract,
        file_name=(file_name or path.name)[:255],
        nds_rate_id=nds_rate_id or None,
        zakazchik_pk=zakazchik_pk,
        admin_id=admin.id if admin else None,
        create_dogovory=not skip_dogovor,
    )
    _tarif_search_cache.clear()
    try:
        path.unlink()
    except OSError:
        pass

    message = _import_result_message(result, contract, zakazchik_name, zakazchik_note, skipped)
    notice = _new_groups_notice(db)
    if notice:
        message += ". " + notice
    return _tarif_flash_redirect(message)


@router.post("/tarif/bases/{version_id}/delete")
async def tarif_base_delete(
    request: Request,
    version_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Удаляет одну базу расценок со всеми её позициями."""
    denied = _admin_denied(request)
    if denied:
        return denied
    version = db.get(TarifVersion, version_id)
    if version is None:
        return _tarif_flash_redirect("База расценок не найдена", "danger")
    contract = version.contract_number or "—"
    dogovor_id = version.dogovor_id
    positions = _delete_versions_with_prices(db, [version])
    _tarif_search_cache.clear()

    message = f"База по договору «{contract}» удалена: позиций {positions}"
    if dogovor_id:
        dogovor = db.get(Dogovor, dogovor_id)
        if dogovor is not None:
            bases = (
                db.query(TarifVersion)
                .filter(TarifVersion.dogovor_id == dogovor.id)
                .count()
            )
            smetas = db.query(Smeta).filter(Smeta.dogovor_id == dogovor.id).count()
            if bases == 0 and smetas == 0:
                db.delete(dogovor)
                db.commit()
                message += ". Договор удалён из справочника"
            else:
                message += f". Договор оставлен в справочнике (баз: {bases}, смет: {smetas})"
    return _tarif_flash_redirect(message)


@router.post("/tarif/contracts/delete")
async def tarif_contract_delete(
    request: Request,
    version_id: int = Form(...),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Удаляет договор целиком: все его базы расценок и сам договор."""
    denied = _admin_denied(request)
    if denied:
        return denied
    version = db.get(TarifVersion, version_id)
    if version is None:
        return _tarif_flash_redirect("Договор не найден", "danger")

    conditions = []
    if version.contract_number:
        conditions.append(TarifVersion.contract_number == version.contract_number)
    if version.dogovor_id:
        conditions.append(TarifVersion.dogovor_id == version.dogovor_id)
    if not conditions:
        conditions.append(TarifVersion.id == version.id)
    versions = db.query(TarifVersion).filter(or_(*conditions)).all()
    contract = version.contract_number or "—"

    dogovor_ids = {v.dogovor_id for v in versions if v.dogovor_id}

    if version.contract_number:
        dogovor_ids.update(
            row[0] for row in db.query(Dogovor.id)
            .filter(Dogovor.number == version.contract_number)
            .all()
        )

    smetas = 0
    if dogovor_ids:
        smetas = (
            db.query(Smeta)
            .filter(Smeta.dogovor_id.in_(dogovor_ids))
            .count()
        )
    if smetas:
        return _tarif_flash_redirect(
            f"Нельзя удалить договор «{contract}»: по нему есть сметы ({smetas}). Удалите сметы или оставьте базу расценок.",
            "danger",
        )

    positions = _delete_versions_with_prices(db, versions)
    removed = _remove_unused_dogovors(db, dogovor_ids)
    _tarif_search_cache.clear()

    message = f"Договор «{contract}» удалён: баз расценок {len(versions)}, позиций {positions}"
    if removed:
        message += f". Удалено договоров из справочника: {removed}"
    return _tarif_flash_redirect(message)


@router.post("/tarif/clear")
async def tarif_clear_submit(
    request: Request,
    delete_dogovory: bool = Form(False),
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    denied = _admin_denied(request)
    if denied:
        return denied
    deleted = _clear_tarif_catalog(db)
    _tarif_search_cache.clear()
    message = f"База расценок очищена: удалено позиций {deleted}"
    if delete_dogovory:
        removed, kept = 0, 0
        for dogovor in db.query(Dogovor).all():
            if db.query(Smeta).filter(Smeta.dogovor_id == dogovor.id).count() > 0:
                kept += 1
                continue
            db.delete(dogovor)
            removed += 1
        db.commit()
        message += f". Удалено договоров: {removed}"
        if kept:
            message += f", оставлено (есть сметы): {kept}"
    return _tarif_flash_redirect(message, "warning")


@router.get("/tarif/{tarif_id}")
async def tarif_detail_page(request: Request, tarif_id: int, db: Session = Depends(get_db)):
    tarif_item = db.query(Tarif).filter(Tarif.id == tarif_id).first()
    if not tarif_item:
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "Позиция тарифа не найдена"},
            status_code=404,
        )
    return templates.TemplateResponse(request, "tarif_detail.html", {"item": tarif_item})


@router.get("/smeta")
async def smeta_list_page(
    request: Request,
    status: str = Query(None),
    show_archived: bool = Query(False),
    store: int = Query(None),
    db: Session = Depends(get_db),
):
    """Список смет с фильтрацией по статусу, магазину и умной сортировкой"""
    user = current_user(request)
    allowed = _allowed_store_ids(request)
    base_query = db.query(Smeta)
    if user is not None and user.role == ROLE_ENGINEER:
        base_query = base_query.filter(
            or_(
                Smeta.created_by == user.id,
                Smeta.is_imported.is_(True),
            )
        )
    if allowed is not None:
        base_query = base_query.filter(Smeta.zakazchik_id.in_(allowed))

    store_counts = []
    current_store = store or ""
    if is_manager(user):
        rows = (
            db.query(
                Zakazchik.id,
                Zakazchik.code,
                Zakazchik.store_code,
                Zakazchik.name,
                func.count(Smeta.id),
            )
            .join(Smeta, Smeta.zakazchik_id == Zakazchik.id)
            .filter(Smeta.status != "archived")
            .group_by(Zakazchik.id)
            .order_by(Zakazchik.name)
            .all()
        )
        store_counts = [
            {
                "id": row[0],
                "label": f"{row[2] or ''}{row[1]} — {row[3]}",
                "count": row[4],
            }
            for row in rows
        ]

    filtered = base_query
    if store:
        filtered = filtered.filter(Smeta.zakazchik_id == store)
    query = filtered.options(joinedload(Smeta.items))

    if not show_archived:
        query = query.filter(Smeta.status != "archived")
    if status:
        query = query.filter(Smeta.status == status)

    status_priority = case(
        (Smeta.status == "draft", 1),
        (Smeta.status == "on_approval", 2),
        (Smeta.status == "approved", 3),
        (Smeta.status == "paid", 4),
        (Smeta.status == "archived", 5),
        else_=6,
    )
    query = query.order_by(status_priority, Smeta.id.desc())
    smetas = query.all()

    return templates.TemplateResponse(
        request, "smeta_list.html",
        {
            "smetas": smetas,
            "current_status": status or "",
            "show_archived": show_archived,
            "store_counts": store_counts,
            "current_store": current_store,
            "stores_total": sum(item["count"] for item in store_counts),
            "status_counts": {
                "draft": filtered.filter(Smeta.status == "draft").count(),
                "on_approval": filtered.filter(Smeta.status == "on_approval").count(),
                "approved": filtered.filter(Smeta.status == "approved").count(),
                "paid": filtered.filter(Smeta.status == "paid").count(),
                "archived": filtered.filter(Smeta.status == "archived").count(),
                "all": filtered.count(),
            },
        },
    )


@router.get("/analytics")
async def analytics_page(
    request: Request,
    date_from: str = Query(""),
    date_to: str = Query(""),
    store: str = Query(""),
    work_type: str = Query(""),
    status: str = Query(""),
    author: str = Query(""),
    archive: str = Query("all"),
    group_by: str = Query("smeta"),
    db: Session = Depends(get_db),
    _manager: User = Depends(require_manager),
):
    """Аналитика по сметам без НДС: фильтры и свод по выбранному разрезу."""
    period_error = ""
    start = end = None
    if date_from:
        try:
            start = date.fromisoformat(date_from)
        except ValueError:
            period_error = "Некорректная дата начала — фильтр не применён."
    if date_to:
        try:
            end = date.fromisoformat(date_to)
        except ValueError:
            period_error = "Некорректная дата окончания — фильтр не применён."
    if start and end and start > end:
        start, end = end, start
        period_error = "Даты начала и окончания поменяны местами."

    status_labels = _ANALYTICS_STATUS_LABELS
    if status not in status_labels:
        status = ""
    if group_by not in _ANALYTICS_GROUPS:
        group_by = "smeta"
    store_id = int(store) if store.isdigit() else None
    work_type_id = int(work_type) if work_type.isdigit() else None
    author_id = int(author) if author.isdigit() else None

    query = db.query(Smeta).options(
        joinedload(Smeta.zakazchik), joinedload(Smeta.work_type)
    )
    if start:
        query = query.filter(func.date(Smeta.created_at) >= start.isoformat())
    if end:
        query = query.filter(func.date(Smeta.created_at) <= end.isoformat())
    if store_id:
        query = query.filter(Smeta.zakazchik_id == store_id)
    if work_type_id:
        query = query.filter(Smeta.work_type_id == work_type_id)
    if author_id:
        query = query.filter(Smeta.created_by == author_id)
    if status:
        query = query.filter(Smeta.status == status)
    elif archive == "active":
        query = query.filter(Smeta.status != "archived")
    smetas = query.order_by(Smeta.created_at.desc(), Smeta.id.desc()).all()

    stores = db.query(Zakazchik).order_by(Zakazchik.name).all()
    work_types = db.query(WorkType).order_by(WorkType.name).all()
    authors = db.query(User).order_by(User.full_name, User.username).all()
    authors_map = {u.id: (u.full_name or u.username) for u in authors}

    smeta_ids = [s.id for s in smetas]
    cost_sums: dict[int, list[float]] = {}
    if smeta_ids:
        cost_rows = (
            db.query(SmetaCost.smeta_id, SmetaCost.payment_type, func.sum(SmetaCost.amount))
            .filter(SmetaCost.smeta_id.in_(smeta_ids), SmetaCost.amount > 0)
            .group_by(SmetaCost.smeta_id, SmetaCost.payment_type)
            .all()
        )
        for smeta_id, payment_type, total in cost_rows:
            bucket = cost_sums.setdefault(smeta_id, [0.0, 0.0])
            if payment_type == "cash":
                bucket[0] += float(total or 0)
            elif payment_type == "non_cash":
                bucket[1] += float(total or 0)

    rows = []
    for smeta in smetas:
        cash, non_cash = cost_sums.get(smeta.id, (0.0, 0.0))
        revenue = float(smeta.total_without_nds or 0)
        if revenue > 0:
            profit = (revenue - non_cash) * CASH_RETENTION_RATE - cash
            profitability = profit / revenue * 100
        else:
            profit = 0.0
            profitability = 0.0
        store_obj = smeta.zakazchik
        rows.append({
            "smeta": smeta,
            "store_label": (
                f"{store_obj.store_code or ''}{store_obj.code} — {store_obj.name}"
                if store_obj else "—"
            ),
            "work_type_label": smeta.work_type.name if smeta.work_type else "—",
            "author_label": authors_map.get(smeta.created_by, "—"),
            "status_label": status_labels.get(smeta.status, smeta.status),
            "revenue": round(revenue, 2),
            "materials": round(float(smeta.total_material or 0), 2),
            "works": round(float(smeta.total_work or 0), 2),
            "expenses": round(cash + non_cash, 2),
            "cash": round(cash, 2),
            "non_cash": round(non_cash, 2),
            "profit": round(profit, 2),
            "profitability": round(profitability, 2),
        })

    table_rows = rows
    if group_by != "smeta":
        buckets: dict = {}
        for row in rows:
            smeta = row["smeta"]
            if group_by == "store":
                key = smeta.zakazchik_id or 0
                label = row["store_label"]
            elif group_by == "work_type":
                key = smeta.work_type_id or 0
                label = row["work_type_label"]
            elif group_by == "month":
                created = smeta.created_at
                key = created.strftime("%Y-%m") if hasattr(created, "strftime") else "—"
                label = key
            elif group_by == "status":
                key = smeta.status or ""
                label = row["status_label"]
            else:
                key = smeta.created_by or 0
                label = row["author_label"]
            bucket = buckets.setdefault(key, {
                "label": label, "count": 0, "revenue": 0.0, "materials": 0.0,
                "works": 0.0, "expenses": 0.0, "profit": 0.0, "profitability": 0.0,
            })
            bucket["count"] += 1
            for field in ("revenue", "materials", "works", "expenses", "profit"):
                bucket[field] = round(bucket[field] + row[field], 2)
            bucket["profitability"] = (
                round(bucket["profit"] / bucket["revenue"] * 100, 2)
                if bucket["revenue"] > 0 else 0.0
            )
        table_rows = sorted(
            buckets.values(), key=lambda bucket: bucket["revenue"], reverse=True
        )

    count = len(rows)
    total_revenue = round(sum(row["revenue"] for row in rows), 2)
    total_materials = round(sum(row["materials"] for row in rows), 2)
    total_works = round(sum(row["works"] for row in rows), 2)
    total_cash = round(sum(row["cash"] for row in rows), 2)
    total_non_cash = round(sum(row["non_cash"] for row in rows), 2)
    total_expenses = round(total_cash + total_non_cash, 2)
    total_profit = round(sum(row["profit"] for row in rows), 2)
    total_profitability = (
        round(total_profit / total_revenue * 100, 2) if total_revenue > 0 else 0.0
    )

    return templates.TemplateResponse(
        request, "analytics.html",
        {
            "rows": table_rows,
            "detail": group_by == "smeta",
            "group_by": group_by,
            "group_labels": _ANALYTICS_GROUPS,
            "status_labels": status_labels,
            "stores": stores,
            "work_types": work_types,
            "authors": authors,
            "selected_store": store_id,
            "selected_work_type": work_type_id,
            "selected_status": status,
            "selected_author": author_id,
            "selected_archive": archive,
            "date_from": start.isoformat() if start else "",
            "date_to": end.isoformat() if end else "",
            "period_error": period_error,
            "count": count,
            "total_revenue": total_revenue,
            "total_materials": total_materials,
            "total_works": total_works,
            "total_expenses": total_expenses,
            "total_cash": total_cash,
            "total_non_cash": total_non_cash,
            "total_profit": total_profit,
            "total_profitability": total_profitability,
        },
    )


@router.get("/smeta/create")
async def smeta_create_form(request: Request, db: Session = Depends(get_db)):
    allowed = _allowed_store_ids(request)
    zakazchiki = db.query(Zakazchik)
    if allowed is not None:
        zakazchiki = zakazchiki.filter(Zakazchik.id.in_(allowed))
    return templates.TemplateResponse(
        request, "smeta_create.html",
        {
            "zakazchiki": zakazchiki.order_by(Zakazchik.name).all(),
            "dogovory": db.query(Dogovor).all(),
            "work_types": db.query(WorkType).all(),
            "today": date.today().isoformat(),
        },
    )


@router.post("/smeta/create")
async def smeta_create_submit(
    request: Request,
    zakazchik_id: int = Form(...),
    work_type_id: int = Form(...),
    dogovor_id: int = Form(...),
    object_name: str = Form(...),
    object_address: str = Form(""),
    work_name: str = Form(...),
    created_date: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        created = date.fromisoformat(created_date)
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "Некорректная дата составления"},
            status_code=400,
        )

    allowed = _allowed_store_ids(request)
    if allowed is not None and zakazchik_id not in allowed:
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "У вас нет доступа к выбранному магазину"},
            status_code=403,
        )
    try:
        smeta = smeta_service.create_smeta(
            db=db,
            zakazchik_id=zakazchik_id,
            work_type_id=work_type_id,
            dogovor_id=dogovor_id,
            object_name=object_name,
            object_address=object_address,
            work_name=work_name,
            created_date=created,
            note=note,
            created_by=current_user(request).id if current_user(request) else None,
        )
    except ValueError as e:
        return templates.TemplateResponse(
            request, "error.html", {"message": str(e)}, status_code=400
        )
    return RedirectResponse(url=f"/smeta/{smeta.id}", status_code=303)


@router.get("/smeta/{smeta_id}")
async def smeta_view_page(request: Request, smeta_id: int, db: Session = Depends(get_db)):
    smeta, denied = _smeta_for_view(db, request, smeta_id)
    if denied:
        return denied
    user = current_user(request)

    costs_list = get_costs_by_smeta(db, smeta_id) or []
    profitability = calculate_profitability(db, smeta_id)
    contractor_payout = calculate_contractor_payout(db, smeta_id)

    contract_number = smeta.dogovor.number if smeta.dogovor else None

    return templates.TemplateResponse(
        request, "smeta_view.html",
        {
            "smeta": smeta,
            "categories": tarif_service.get_unique_categories_by_contract(db, contract_number),
            "units": db.query(Unit).order_by(Unit.name).all(),
            "approvals": smeta_approval_service.get_approvals(db, smeta_id),
            "costs": costs_list,
            "profitability": profitability,
            "contractor_payout": contractor_payout,
            "today": date.today().isoformat(),
            "tab_position": settings_service.get_setting(
                db, "default_tab_position", "top", user_id=user.id if user else None
            ),
            "profit_display_mode": settings_service.get_setting(
                db, "profit_display_mode", "embedded", user_id=user.id if user else None
            ),
            "material_coefficient": float(smeta.material_coefficient or 1.6),
            "zakazchiki": db.query(Zakazchik).order_by(Zakazchik.name).all(),
            "dogovory": db.query(Dogovor).all(),
            "work_types": db.query(WorkType).all(),
            "can_edit": can_edit_smeta(user, smeta, _allowed_store_ids(request)),
            "can_delete": can_delete_smeta(user, smeta, _allowed_store_ids(request)),
            "can_manage": is_manager(user),
            "can_change_status": can_change_status(user, smeta, _allowed_store_ids(request)),
            "can_view_profit": user is not None,
            "is_archived": smeta.status == "archived",
            **{"is_locked": bool(smeta.is_locked)},
        },
    )


def _pane_context(db: Session, smeta: Smeta, pane: str, user=None, allowed_store_ids=None) -> dict:
    """Общий контекст для рендера фрагментов слоёв."""
    user_id = user.id if user else None

    ctx = {
        "smeta": smeta,
        "units": db.query(Unit).order_by(Unit.name).all(),
        "today": date.today().isoformat(),
        "tab_position": settings_service.get_setting(
            db, "default_tab_position", "top", user_id=user_id
        ),
        "profit_display_mode": settings_service.get_setting(
            db, "profit_display_mode", "embedded", user_id=user_id
        ),
        "material_coefficient": float(smeta.material_coefficient or 1.6),
        "can_edit": can_edit_smeta(user, smeta, allowed_store_ids),
        "can_delete": can_delete_smeta(user, smeta, allowed_store_ids),
        "can_manage": is_manager(user),
        "can_change_status": can_change_status(user, smeta, allowed_store_ids),
        "can_view_profit": user is not None,
        "is_archived": smeta.status == "archived",
        "is_locked": bool(smeta.is_locked),
    }

    if pane == "items":
        contract_number = smeta.dogovor.number if smeta.dogovor else None
        ctx["categories"] = tarif_service.get_unique_categories_by_contract(db, contract_number)
        return ctx

    if pane in ("costs", "profit"):
        ctx["costs"] = get_costs_by_smeta(db, smeta.id) or []
        ctx["profitability"] = calculate_profitability(db, smeta.id)
        ctx["contractor_payout"] = calculate_contractor_payout(db, smeta.id)
        return ctx

    if pane == "approvals":
        ctx["approvals"] = smeta_approval_service.get_approvals(db, smeta.id)
        return ctx

    if pane == "header":
        ctx["zakazchiki"] = db.query(Zakazchik).order_by(Zakazchik.name).all()
        ctx["dogovory"] = db.query(Dogovor).all()
        ctx["work_types"] = db.query(WorkType).all()

    return ctx


PANE_TEMPLATES = {
    "header": "smeta_panes/header.html",
    "items": "smeta_panes/items.html",
    "costs": "smeta_panes/costs.html",
    "profit": "smeta_panes/profit.html",
    "approvals": "smeta_panes/approvals.html",
}


@router.get("/smeta/{smeta_id}/pane/{pane_name}")
async def smeta_pane_fragment(
    request: Request, smeta_id: int, pane_name: str, db: Session = Depends(get_db)
):
    """Возвращает HTML-фрагмент одного слоя — используется JS для обновления без перезагрузки."""
    if pane_name not in PANE_TEMPLATES:
        return JSONResponse({"ok": False, "error": "Неизвестный слой"}, status_code=404)
    smeta, denied = _smeta_for_view(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    return templates.TemplateResponse(
        request, PANE_TEMPLATES[pane_name],
        _pane_context(db, smeta, pane_name, current_user(request), _allowed_store_ids(request)),
    )


@router.patch("/smeta/{smeta_id}/header")
async def smeta_patch_header(
    request: Request,
    smeta_id: int,
    payload: dict = Body(default={}),
    db: Session = Depends(get_db),
):
    """AJAX-обновление шапки сметы."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    try:
        smeta = smeta_service.update_header(db, smeta_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse(
        {
            "ok": True,
            "full_number": smeta.full_number,
            "status": smeta.status,
            "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
        }
    )

@router.patch("/smeta/{smeta_id}/items/{item_id}")
async def smeta_patch_item(request: Request, smeta_id: int, item_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-обновление позиции сметы (описание, цена, кол-во, тип)."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    item = db.get(SmetaItem, item_id)
    if not _owns_item(item, smeta_id):
        return JSONResponse({"ok": False, "error": "Позиция не найдена в этой смете"}, status_code=404)
    try:
        item = smeta_service.patch_item(db, item_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "item": {
            "id": item.id,
            "description": item.description,
            "quantity": float(item.quantity or 0),
            "price": float(item.price or 0),
            "unit": item.unit,
            "item_type": item.item_type,
            "total_without_nds": float(item.total_without_nds or 0),
        },
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/items/from-tarif")
async def smeta_add_item_ajax(request: Request, smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-добавление позиции из тарифа: {tarif_item_id, quantity, item_type}."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    try:
        item = smeta_service.add_item_from_tarif(
            db=db,
            smeta_id=smeta_id,
            tarif_item_id=int(payload.get("tarif_item_id")),
            quantity=float(payload.get("quantity") or 1),
            item_type=payload.get("item_type", "work"),
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "items_count": db.query(SmetaItem).filter(SmetaItem.smeta_id == smeta_id).count(),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.patch("/smeta/{smeta_id}/costs/{cost_id}")
async def smeta_patch_cost(request: Request, smeta_id: int, cost_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-обновление строки расхода (в т.ч. индивидуального коэффициента)."""
    from app.services.smeta_service import _recalculate_smeta_totals

    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied

    existing = db.get(SmetaCost, cost_id)
    if not _owns_cost(existing, smeta_id):
        return JSONResponse({"ok": False, "error": "Расход не найден в этой смете"}, status_code=404)

    try:
        cost = patch_cost(db, cost_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    _recalculate_smeta_totals(db, smeta_id)

    if cost is None:

        return JSONResponse({
            "ok": True,
            "deleted": True,
            "costs_count": len(get_costs_by_smeta(db, smeta_id)),
            "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
        })

    return JSONResponse({
        "ok": True,
        "cost": {
            "id": cost.id,
            "name": cost.name,
            "quantity": float(cost.quantity or 0),
            "base_price": float(cost.base_price or 0),
            "coefficient": float(cost.coefficient or 1.6),
            "amount": float(cost.amount or 0),
            "payment_type": cost.payment_type,
        },
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs")
async def smeta_add_cost_ajax(request: Request, smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-добавление расхода: {item_type, name, unit, quantity, base_price|amount, payment_type, ...}."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    try:

        bank_date = payload.get("bank_account_date")
        add_cost(
            db=db,
            smeta_id=smeta_id,
            item_type=payload.get("item_type", "material"),
            name=str(payload.get("name", "")).strip(),
            unit=str(payload.get("unit", "")),
            quantity=float(payload.get("quantity") or 0),
            amount=float(payload.get("amount") or 0),
            payment_type=payload.get("payment_type", "cash"),
            bank_account_number=str(payload.get("bank_account_number", "")),
            bank_account_date=date.fromisoformat(str(bank_date)[:10]) if bank_date else None,
            base_price=float(payload.get("base_price") or 0),
            coefficient=payload.get("coefficient"),
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return JSONResponse({
        "ok": True,
        "costs_count": len(get_costs_by_smeta(db, smeta_id)),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs/{cost_id}/delete")
async def smeta_delete_cost_ajax(request: Request, smeta_id: int, cost_id: int, db: Session = Depends(get_db)):
    """AJAX-удаление расхода."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return JSONResponse({"ok": False, "error": "Расход не найден в этой смете"}, status_code=404)
    delete_cost(db, cost_id)

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return JSONResponse({
        "ok": True,
        "costs_count": len(get_costs_by_smeta(db, smeta_id)),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs/recalculate")
async def smeta_recalculate_costs(request: Request, smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Пересчёт всех материалов сметы с новым коэффициентом («Применить ко всем материалам»)."""
    smeta, denied = _smeta_for_edit(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    coefficient = payload.get("coefficient")
    apply_all = bool(payload.get("apply_all", True))

    try:

        smeta = smeta_service.set_material_coefficient(
            db, smeta_id, float(coefficient) if coefficient else 1.6, apply_all=apply_all
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    return JSONResponse({
        "ok": True,
        "material_coefficient": float(smeta.material_coefficient or 1.6),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.get("/smeta/{smeta_id}/profit")
async def smeta_profit_json(request: Request, smeta_id: int, db: Session = Depends(get_db)):
    """AJAX-пересчёт рентабельности (кнопка «Пересчитать» и автообновление)."""
    smeta, denied = _smeta_for_view(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    profitability = calculate_profitability(db, smeta_id)
    contractor_payout = calculate_contractor_payout(db, smeta_id)
    return JSONResponse({
        "ok": True,
        "profitability": profitability,
        "contractor_payout": contractor_payout,
    })


@router.get("/smeta/{smeta_id}/contractor-payout")
async def smeta_contractor_payout_json(
    request: Request,
    smeta_id: int,
    margin: str = Query(None),
    db: Session = Depends(get_db),
):
    """AJAX-пересчёт блока «Перевод подрядчикам» (п.4.3 ТЗ).

    margin — целевой процент (clamp 0–95); без параметра — из settings.
    """
    smeta, denied = _smeta_for_view(db, request, smeta_id, json_mode=True)
    if denied:
        return denied
    target = None
    if margin is not None and str(margin).strip() != "":
        try:
            target = float(str(margin).replace(",", "."))
        except (TypeError, ValueError):
            target = None
    return JSONResponse({
        "ok": True,
        "contractor_payout": calculate_contractor_payout(db, smeta_id, target),
    })


@router.post("/settings/ui")
async def settings_ui_save(request: Request, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Личная настройка интерфейса: default_tab_position / profit_display_mode."""
    key = str(payload.get("key", ""))
    value = str(payload.get("value", ""))
    user = current_user(request)

    if key == "default_tab_position" and value not in settings_service.ALLOWED_TAB_POSITIONS:
        return JSONResponse({"ok": False, "error": "Недопустимая позиция вкладок"}, status_code=400)
    if key == "profit_display_mode" and value not in settings_service.ALLOWED_PROFIT_MODES:
        return JSONResponse({"ok": False, "error": "Недопустимый режим рентабельности"}, status_code=400)

    if not settings_service.set_setting(db, key, value, user_id=user.id if user else None):
        return JSONResponse({"ok": False, "error": "Неизвестная настройка"}, status_code=400)

    return JSONResponse({"ok": True, "key": key, "value": value})


@router.post("/smeta/{smeta_id}/delete")
async def smeta_delete(request: Request, smeta_id: int, db: Session = Depends(get_db)):
    """Удаление сметы: автор или менеджер/админ, любой статус кроме архива."""
    smeta, denied = _smeta_for_view(db, request, smeta_id)
    if denied:
        return denied
    if not can_delete_smeta(current_user(request), smeta, _allowed_store_ids(request)):
        return _access_denied(
            request,
            "Удалить смету может её автор либо менеджер или администратор; смета в архиве удалению не подлежит",
        )

    smeta_service.delete_smeta(db, smeta_id)
    return RedirectResponse(url="/smeta", status_code=303)


@router.post("/smeta/{smeta_id}/update-note")
async def smeta_update_note(request: Request, smeta_id: int, note: str = Form(...), db: Session = Depends(get_db)):
    """Изменение примечания сметы"""
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    smeta_service.update_note(db, smeta_id, note)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-status")
async def smeta_update_status(request: Request, smeta_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    """Изменение статуса сметы; доступно автору сметы, менеджеру и администратору"""
    user = current_user(request)
    smeta = db.query(Smeta).filter(Smeta.id == smeta_id).first()
    if smeta is None:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    if not can_change_status(user, smeta, _allowed_store_ids(request)):
        return _access_denied(request, "Изменять статус может автор сметы, менеджер или администратор")
    if status == "approved":
        return _access_denied(request, "Статус «Согласована» присваивается кнопкой «Согласовать» — одновременно смете выдаётся номер")
    if smeta.status == "archived" and not is_manager(user):
        return _access_denied(request, "Менять статус сметы в архиве может только менеджер или администратор")
    if status in ("draft", "on_approval", "approved", "paid", "archived"):
        smeta.status = status
        if status in ("draft", "on_approval"):
            smeta.sequential_number = None
        db.commit()
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/approve")
async def smeta_approve(
    request: Request,
    smeta_id: int,
    sequential_number: str = Form(""),
    db: Session = Depends(get_db),
):
    user = current_user(request)
    smeta_row = db.get(Smeta, smeta_id)
    if not smeta_row:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    if not can_change_status(user, smeta_row, _allowed_store_ids(request)):
        return _access_denied(request, "Согласовать может автор сметы, менеджер или администратор")
    if smeta_row.status == "archived" and not is_manager(user):
        return _access_denied(request, "Согласовать смету в архиве может только менеджер или администратор")
    custom_number = None
    if sequential_number and sequential_number.strip():
        try:
            custom_number = int(sequential_number.strip())
        except ValueError:
            return templates.TemplateResponse(
                request, "error.html", {"message": "Номер сметы должен быть целым числом"}, status_code=400
            )
    try:
        smeta_service.assign_smeta_number(db, smeta_id, custom_number)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-from-tarif")
async def smeta_add_from_tarif(
    request: Request,
    smeta_id: int,
    tarif_item_id: int = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    try:
        smeta_service.add_item_from_tarif(db=db, smeta_id=smeta_id, tarif_item_id=tarif_item_id, quantity=quantity, item_type=item_type)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-manual")
async def smeta_add_manual(
    request: Request,
    smeta_id: int,
    description: str = Form(...),
    price: float = Form(...),
    unit: str = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    smeta_service.add_manual_item(db=db, smeta_id=smeta_id, description=description, price=price, unit=unit, quantity=quantity, item_type=item_type)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-item/{item_id}")
async def smeta_delete_item(request: Request, smeta_id: int, item_id: int, db: Session = Depends(get_db)):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    if not _owns_item(db.get(SmetaItem, item_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    try:
        smeta_service.delete_item(db, item_id)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.get("/smeta/{smeta_id}/edit-item/{item_id}")
async def smeta_edit_item_form(request: Request, smeta_id: int, item_id: int, db: Session = Depends(get_db)):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    item = db.get(SmetaItem, item_id)
    if not smeta or not _owns_item(item, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    units = db.query(Unit).order_by(Unit.name).all()
    return templates.TemplateResponse(request, "smeta_item_edit.html", {"smeta": smeta, "item": item, "units": units})


@router.post("/smeta/{smeta_id}/edit-item/{item_id}")
async def smeta_edit_item_submit(
    request: Request,
    smeta_id: int,
    item_id: int,
    description: str = Form(...),
    price: float = Form(...),
    unit: str = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    if not _owns_item(db.get(SmetaItem, item_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    try:
        smeta_service.update_item(db=db, item_id=item_id, description=description, price=price, unit=unit, quantity=quantity, item_type=item_type)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.get("/smeta/{smeta_id}/search-tarif")
async def smeta_search_tarif(
    request: Request,
    smeta_id: int,
    category: str = Query(None),
    catalog_description: str = Query(None),
    description: str = Query(None),
    price_from: str = Query(None),
    price_to: str = Query(None),
    price_exact: str = Query(None),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_view(db, request, smeta_id)
    if denied:
        return denied

    errors: List[str] = []
    pf = _optional_float(price_from, "цена «от»", errors)
    pt = _optional_float(price_to, "цена «до»", errors)
    pe = _optional_float(price_exact, "точная цена", errors)

    contract_number = smeta.dogovor.number if smeta.dogovor else None

    # Группы доступа заказчика сметы (п.B6 ТЗ 27.12)
    zak_group_codes = (
        catalog_group_service.get_zakazchik_group_codes(db, smeta.zakazchik_id)
        if smeta.zakazchik_id else []
    )

    cache_key = (
        smeta_id, contract_number, category, catalog_description, description, pf, pt, pe,
        tuple(sorted(zak_group_codes)),
    )
    now = time.monotonic()
    cached = _tarif_search_cache.get(cache_key)
    if cached and now - cached[0] < _TARIF_CACHE_TTL:
        items = cached[1]
    else:
        items = tarif_service.search_tarif_by_contract(
            db=db,
            contract_number=contract_number,
            category=category,
            catalog_description=catalog_description,
            description=description,
            price_from=pf,
            price_to=pt,
            price_exact=pe,
            limit=100,
            catalog_group_codes=(zak_group_codes or None),
        )
        _tarif_search_cache[cache_key] = (now, items)
        if len(_tarif_search_cache) > 200:
            oldest_key = min(_tarif_search_cache, key=lambda k: _tarif_search_cache[k][0])
            _tarif_search_cache.pop(oldest_key, None)

    group_names = {
        g.code: g.name
        for g in db.query(CatalogGroup).filter(CatalogGroup.is_active.is_(True)).all()
    }

    return templates.TemplateResponse(
        request, "partials/tarif_search_results.html",
        {
            "items": items,
            "smeta_id": smeta_id,
            "contract_number": contract_number,
            "group_names": group_names,
            "group_filter_hint": (
                None if zak_group_codes
                else "Заказчику не назначены группы доступа — показаны все позиции договора. "
                     "Назначьте группы в карточке заказчика"
            ),
            "error": "Некорректное значение: " + ", ".join(errors) if errors else None,
        },
    )


@router.get("/smeta/{smeta_id}/export")
async def smeta_export(request: Request, smeta_id: int, db: Session = Depends(get_db)):
    smeta, denied = _smeta_for_view(db, request, smeta_id)
    if denied:
        return denied
    filepath = await run_in_threadpool(export_service.export_smeta_to_excel, db, smeta_id)
    return FileResponse(
        filepath,
        filename=os.path.basename(filepath),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/smeta/{smeta_id}/add-approval")
async def smeta_add_approval(
    request: Request,
    smeta_id: int,
    approval_number: str = Form(...),
    received_date: str = Form(None),
    approved_date: str = Form(None),
    db: Session = Depends(get_db),
):
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    if not is_manager(current_user(request)):
        return _access_denied(request, "Управлять согласованиями может менеджер или администратор")
    if smeta.status == "archived":
        return _access_denied(request, "Смета в архиве — доступна только для просмотра")
    if smeta.is_locked:
        return _access_denied(request, "Смета доступна только для просмотра: база расценок в архиве")
    if db.query(SmetaApproval).filter(SmetaApproval.smeta_id == smeta_id).count() >= 5:
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "К смете можно привязать не более 5 согласований"}, status_code=400
        )
    try:
        received = date.fromisoformat(received_date) if received_date else None
        approved = date.fromisoformat(approved_date) if approved_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата согласования"}, status_code=400
        )
    smeta_approval_service.create_approval(db=db, smeta_id=smeta_id, approval_number=approval_number, received_date=received, approved_date=approved)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-approval/{approval_id}")
async def smeta_update_approval(
    request: Request,
    smeta_id: int,
    approval_id: int,
    approval_number: str = Form(...),
    received_date: str = Form(None),
    approved_date: str = Form(None),
    db: Session = Depends(get_db),
):
    approval = db.get(SmetaApproval, approval_id)
    if approval is None or approval.smeta_id != smeta_id:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Согласование не найдено в этой смете"}, status_code=404
        )
    if not is_manager(current_user(request)):
        return _access_denied(request, "Управлять согласованиями может менеджер или администратор")
    smeta = db.get(Smeta, smeta_id)
    if smeta is not None and smeta.status == "archived":
        return _access_denied(request, "Смета в архиве — доступна только для просмотра")
    if smeta is not None and smeta.is_locked:
        return _access_denied(request, "Смета доступна только для просмотра: база расценок в архиве")
    try:
        received = date.fromisoformat(received_date) if received_date else None
        approved = date.fromisoformat(approved_date) if approved_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата согласования"}, status_code=400
        )
    smeta_approval_service.update_approval(db=db, approval_id=approval_id, approval_number=approval_number, received_date=received, approved_date=approved)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-approval/{approval_id}")
async def smeta_delete_approval(request: Request, smeta_id: int, approval_id: int, db: Session = Depends(get_db)):
    approval = db.get(SmetaApproval, approval_id)
    if approval is None or approval.smeta_id != smeta_id:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Согласование не найдено в этой смете"}, status_code=404
        )
    if not is_manager(current_user(request)):
        return _access_denied(request, "Управлять согласованиями может менеджер или администратор")
    smeta = db.get(Smeta, smeta_id)
    if smeta is not None and smeta.status == "archived":
        return _access_denied(request, "Смета в архиве — доступна только для просмотра")
    if smeta is not None and smeta.is_locked:
        return _access_denied(request, "Смета доступна только для просмотра: база расценок в архиве")
    smeta_approval_service.delete_approval(db, approval_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-cost")
async def smeta_add_cost(
    request: Request,
    smeta_id: int,
    item_type: str = Form(...),
    name: str = Form(...),
    unit: str = Form(...),
    quantity: float = Form(0),
    amount: float = Form(0),
    payment_type: str = Form(...),
    base_price: float = Form(0),
    bank_account_number: str = Form(""),
    bank_account_date: str = Form(""),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    try:
        ba_date = date.fromisoformat(bank_account_date) if bank_account_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата платёжного поручения"}, status_code=400
        )
    add_cost(
        db=db, smeta_id=smeta_id, item_type=item_type, name=name, unit=unit,
        quantity=quantity, amount=amount, payment_type=payment_type,
        bank_account_number=bank_account_number, bank_account_date=ba_date,
        base_price=base_price,
        coefficient=None,
    )

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-cost/{cost_id}")
async def smeta_update_cost(
    request: Request,
    smeta_id: int,
    cost_id: int,
    item_type: str = Form(...),
    name: str = Form(...),
    unit: str = Form(...),
    quantity: float = Form(0),
    amount: float = Form(0),
    payment_type: str = Form(...),
    bank_account_number: str = Form(""),
    bank_account_date: str = Form(""),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Расход не найден в этой смете"}, status_code=404
        )
    try:
        ba_date = date.fromisoformat(bank_account_date) if bank_account_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата платёжного поручения"}, status_code=400
        )
    update_cost(
        db=db, cost_id=cost_id, item_type=item_type, name=name, unit=unit,
        quantity=quantity, amount=amount, payment_type=payment_type,
        bank_account_number=bank_account_number, bank_account_date=ba_date,
    )

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-cost/{cost_id}")
async def smeta_delete_cost(request: Request, smeta_id: int, cost_id: int, db: Session = Depends(get_db)):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Расход не найден в этой смете"}, status_code=404
        )
    delete_cost(db, cost_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-costs-bulk")
async def smeta_update_costs_bulk(
    request: Request,
    smeta_id: int,
    cost_ids: List[str] = Form([]),
    delete_ids: List[str] = Form([]),
    db: Session = Depends(get_db),
):
    smeta, denied = _smeta_for_edit(db, request, smeta_id)
    if denied:
        return denied
    for del_id in delete_ids:
        try:
            del_cost_id = int(del_id)
        except (TypeError, ValueError):
            continue
        if not _owns_cost(db.get(SmetaCost, del_cost_id), smeta_id):
            continue
        delete_cost(db, del_cost_id)

    form_data = await request.form()

    for cid_str in cost_ids:
        if cid_str in delete_ids:
            continue
        try:
            cid = int(cid_str)
        except (TypeError, ValueError):
            continue
        if not _owns_cost(db.get(SmetaCost, cid), smeta_id):
            continue

        quantity_raw = form_data.get(f"quantity_{cid}", "0")
        amount_raw = form_data.get(f"amount_{cid}", "0")
        bank_date_str = form_data.get(f"bank_account_date_{cid}", "")

        try:
            quantity_val = float(quantity_raw.replace(",", ".")) if quantity_raw else 0.0
            amount_val = float(amount_raw.replace(",", ".")) if amount_raw else 0.0
            bank_date_val = date.fromisoformat(bank_date_str) if bank_date_str else None
        except ValueError:
            continue

        update_cost(
            db=db,
            cost_id=cid,
            item_type=form_data.get(f"item_type_{cid}", "material"),
            name=form_data.get(f"name_{cid}", ""),
            unit=form_data.get(f"unit_{cid}", ""),
            quantity=quantity_val,
            amount=amount_val,
            payment_type=form_data.get(f"payment_type_{cid}", "cash"),
            bank_account_number=form_data.get(f"bank_account_number_{cid}", ""),
            bank_account_date=bank_date_val,
        )

    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)
