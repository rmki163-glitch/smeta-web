"""
Модуль экспорта сметы в Excel.
ФИНАЛЬНАЯ ВЕРСИЯ: исправлено дублирование текста, сдвиг колонок и добавлено примечание.
Поддерживает режим разработки и упакованный .exe (PyInstaller).
"""

import logging
import shutil
import math

from copy import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Union

from openpyxl import load_workbook
from openpyxl.styles import Font, Alignment, Border, Side
from sqlalchemy.orm import Session, joinedload

from app.models import Smeta, SmetaItem, Dogovor
from app.config import EXCEL_TEMPLATE_PATH, EXPORTS_DIR

logger = logging.getLogger(__name__)


class SmetaExporter:
    """Экспорт сметы в Excel на основе шаблона."""

    def __init__(self, template_path, output_dir):
        self._template_path = Path(template_path)
        self._output_dir = Path(output_dir)
        self.start_row = 14  # первая строка данных в шаблоне
        self._current_smeta = None

    def _fmt_date(self, value) -> str:
        if hasattr(value, "strftime"):
            return value.strftime("%d.%m.%Y")
        return str(value)

    def _fmt_num(self, value) -> float:
        if value is None:
            return 0.0
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return 0.0

    def _safe_write(self, ws, row: int, col: int, value: Any) -> None:
        """Пишет значение в ячейку; если она объединена — в левый верхний угол."""
        for merged_range in ws.merged_cells.ranges:
            if merged_range.min_row <= row <= merged_range.max_row and \
               merged_range.min_col <= col <= merged_range.max_col:
                # Ячейка внутри объединённой области — пишем в её начало
                ws.cell(row=merged_range.min_row, column=merged_range.min_col).value = value
                return
        ws.cell(row=row, column=col).value = value

    def _fill_header(self, ws, smeta: Smeta) -> None:
        dogovor_str = "Договор не указан"
        if smeta.dogovor:
            num = smeta.dogovor.number or ""
            if "№" in num and "от" in num:
                dogovor_str = f"Договор подряда {num}"
            elif "№" in num:
                dogovor_str = f"Договор подряда {num}"
                if smeta.dogovor.created_at:
                    dogovor_str += f" от {self._fmt_date(smeta.dogovor.created_at)}г."
            elif num:
                dogovor_str = f"Договор подряда №{num}"
                if smeta.dogovor.created_at:
                    dogovor_str += f" от {self._fmt_date(smeta.dogovor.created_at)}г."
        full_num = smeta.full_number
        work = smeta.work_name or ""
        obj = smeta.object_name or ""
        addr = smeta.object_address or ""
        full_obj = ", ".join(filter(None, [obj, addr]))

        work_type_code = smeta.work_type.code if smeta.work_type else "СМР"
        short_num = full_num.split("/")[-1] if "/" in full_num else full_num
        work_type_marker = f"{work_type_code}ХХХ"

        markers = {
            "{{КОД}}/{{ШИФР}}": full_num,
            work_type_marker: short_num,
            "{{ДАТА}}": self._fmt_date(smeta.created_at),
            "{{НАИМЕНОВАНИЕ_РАБОТ}}": work,
            "{{НАИМЕНОВАНИЕ ОБЪЕКТА}}+{{АДРЕС ОБЪЕКТА}}": full_obj,
            "{{ПРИМЕЧАНИЕ}}": smeta.note or "",
        }

        for row in range(1, 12):
            for col in range(1, ws.max_column + 1):
                cell = ws.cell(row=row, column=col)
                if not cell.value:
                    continue
                text = str(cell.value)
                for mk, val in markers.items():
                    if mk not in text:
                        continue
                    text = text.replace(mk, str(val))
                if text == str(cell.value):
                    continue
                self._safe_write(ws, row, col, text)

        # Строка договора — в ячейку S1
        dog_cell = ws.cell(row=1, column=19)
        dog_cell.value = dogovor_str
        dog_cell.alignment = Alignment(horizontal="right", vertical="center")
        dog_cell.font = Font(bold=True, size=12)

    def _unmerge_data_area(self, ws) -> None:
        """Снимает объединение ячеек в зоне данных (ниже строки заголовков)."""
        for merged_range in list(ws.merged_cells.ranges):
            if merged_range.min_row < self.start_row:
                continue
            try:
                ws.unmerge_cells(str(merged_range))
            except ValueError:
                continue

    def _copy_row_style(self, ws, src_row: int, dst_row: int) -> None:
        """Копирует оформление строки-образца на новую строку."""
        for col in range(1, ws.max_column + 1):
            src = ws.cell(row=src_row, column=col)
            dst = ws.cell(row=dst_row, column=col)
            if not src.has_style:
                continue
            dst.font = copy(src.font)
            dst.alignment = copy(src.alignment)
            dst.border = copy(src.border)
            if src.fill and getattr(src.fill, "fill_type", None):
                dst.fill = copy(src.fill)
        dim = ws.row_dimensions.get(src_row)
        if dim:
            if dim.height:
                ws.row_dimensions[dst_row].height = dim.height

    def _contract_nds_rate(self, smeta: Smeta) -> float | None:
        """Ставка НДС из вкладки «Договора» (nds_rate договора сметы)."""
        if smeta.dogovor and smeta.dogovor.nds_rate:
            try:
                return float(smeta.dogovor.nds_rate.rate)
            except (TypeError, ValueError):
                return None
        return None

    def _fill_positions(self, ws, items: List[SmetaItem]) -> None:
        contract_nds = self._contract_nds_rate(self._current_smeta)
        thin_border = Border(left=Side(style="thin"), right=Side(style="thin"),
                             top=Side(style="thin"), bottom=Side(style="thin"))
        align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)
        align_right = Alignment(horizontal="right", vertical="center", wrap_text=True)

        def is_nan(value):
            if value is None:
                return True
            try:
                return math.isnan(float(value))
            except (TypeError, ValueError):
                return False

        for i, item in enumerate(items):
            row = self.start_row + i
            if row > ws.max_row:
                ws.insert_rows(row)
                self._copy_row_style(ws, row - 1, row)

            cat_line = str(getattr(item, "catalog_line", "") or "").strip()
            is_tarif = bool(item.tarif_item_id) and cat_line != "530724"

            qty = self._fmt_num(item.quantity)
            price = self._fmt_num(item.price)
            total = self._fmt_num(item.total_without_nds) if item.total_without_nds else round(qty * price, 2)

            # 1: № п/п
            c1 = ws.cell(row=row, column=1)
            c1.value = i + 1
            c1.alignment = align_center
            c1.border = thin_border

            # 2-3: № каталога и строки (для ручных позиций — спец-код 530724)
            if is_tarif:
                c2 = ws.cell(row=row, column=2)
                c2.value = cat_line
                c2.alignment = align_center
                c2.border = thin_border
                c3 = ws.cell(row=row, column=3)
                c3.value = None
                c3.border = thin_border
            else:
                c2 = ws.cell(row=row, column=2)
                c2.value = None
                c2.border = thin_border
                c3 = ws.cell(row=row, column=3)
                c3.value = "530724"
                c3.alignment = align_center
                c3.border = thin_border

            # 4-7: Реквизиты поставщика (fallback — реквизиты фирмы из настроек)
            c4 = ws.cell(row=row, column=4)
            c4.value = item.contractor_name or getattr(self, "_company_name", "ВЭК СЕРВИС")
            c4.alignment = align_center
            c4.border = thin_border

            c5 = ws.cell(row=row, column=5)
            c5.value = item.contractor_branch or getattr(self, "_company_branch", "4074177000")
            c5.alignment = align_center
            c5.border = thin_border

            c6 = ws.cell(row=row, column=6)
            c6.value = item.contract_number or ""
            c6.alignment = align_center
            c6.border = thin_border

            c7 = ws.cell(row=row, column=7)
            c7.value = item.contractor_email or getattr(self, "_company_email", "mohovm@vekservis.ru")
            c7.alignment = align_center
            c7.border = thin_border

            # 8: Категория
            c8 = ws.cell(row=row, column=8)
            c8.value = (item.category or "") if is_tarif else None
            c8.alignment = align_left
            c8.border = thin_border

            # 9: Описание позиции
            c9 = ws.cell(row=row, column=9)
            c9.value = item.description or ""
            c9.alignment = align_left
            c9.border = thin_border

            # 10: Код позиции LM
            c10 = ws.cell(row=row, column=10)
            c10.value = (item.lm_code or "") if is_tarif else None
            c10.alignment = align_center
            c10.border = thin_border

            # 11: Артикул поставщика
            c11 = ws.cell(row=row, column=11)
            article = item.supplier_article
            c11.value = None if is_nan(article) else article
            c11.alignment = align_center
            c11.border = thin_border

            # 12: Услуга без артикула
            c12 = ws.cell(row=row, column=12)
            c12.value = item.service_without_article or ("ДА" if is_tarif else "Да")
            c12.alignment = align_center
            c12.border = thin_border

            # 13: Цена (без НДС)
            c13 = ws.cell(row=row, column=13)
            c13.value = price
            c13.number_format = "#,##0.00"
            c13.alignment = align_right
            c13.border = thin_border

            # 14: Валюта
            c14 = ws.cell(row=row, column=14)
            c14.value = item.currency or "RUR"
            c14.alignment = align_center
            c14.border = thin_border

            # 15: Единица измерения
            c15 = ws.cell(row=row, column=15)
            c15.value = item.unit or ""
            c15.alignment = align_center
            c15.border = thin_border

            # 16: Ставка НДС (из вкладки «Договора»)
            c16 = ws.cell(row=row, column=16)
            c16.value = contract_nds if contract_nds is not None else (item.nds_rate or "7")
            c16.alignment = align_center
            c16.border = thin_border

            # 17: (пусто)
            c17 = ws.cell(row=row, column=17)
            c17.value = None
            c17.border = thin_border

            # 18: Кол-во
            c18 = ws.cell(row=row, column=18)
            c18.value = qty
            c18.number_format = "#,##0.00"
            c18.alignment = align_right
            c18.border = thin_border

            # 19: Всего (без НДС)
            c19 = ws.cell(row=row, column=19)
            c19.value = total
            c19.number_format = "#,##0.00"
            c19.alignment = align_right
            c19.border = thin_border

    def _fill_totals(self, ws, smeta: Smeta, items: List[SmetaItem]) -> None:
        """Записывает блок итогов сразу после последней позиции."""
        nds_rate = 7
        if smeta.dogovor and smeta.dogovor.nds_rate:
            nds_rate = float(smeta.dogovor.nds_rate.rate)

        totals = [
            ("ИТОГО РАБОТА", self._fmt_num(smeta.total_work)),
            ("ИТОГО МАТЕРИАЛ", self._fmt_num(smeta.total_material)),
            ("ИТОГО ВСЕГО БЕЗ НДС", self._fmt_num(smeta.total_without_nds)),
            (f"НДС {nds_rate}%", self._fmt_num(smeta.nds_amount)),
            ("ИТОГО ВСЕГО С НДС", self._fmt_num(smeta.total_with_nds)),
        ]

        # Ищем заготовку блока итогов в шаблоне ({{ИТОГО…}} / {{НДС…}})
        totals_start = None
        for r in range(self.start_row, ws.max_row + 1):
            val_s = str(ws.cell(row=r, column=19).value or "").upper()
            if "{{ИТОГО" in val_s or "{{НДС" in val_s:
                totals_start = r
                break

        if not totals_start:
            totals_start = self.start_row + len(items)

        required_data_end = self.start_row + len(items) - 1
        if required_data_end >= totals_start:
            rows_to_insert = (required_data_end - totals_start) + 1
            ws.insert_rows(totals_start, amount=rows_to_insert)
            totals_start += rows_to_insert

        thin_border = Border(left=Side(style="thin"), right=Side(style="thin"),
                             top=Side(style="thin"), bottom=Side(style="thin"))
        align_right = Alignment(horizontal="right", vertical="center")

        for idx, (text, value) in enumerate(totals):
            row = totals_start + idx

            # Снимаем объединение, если строка итогов попадает в merged-область
            for mr in list(ws.merged_cells.ranges):
                if mr.min_row <= row <= mr.max_row:
                    try:
                        ws.unmerge_cells(str(mr))
                    except ValueError:
                        continue

            # Чистим строку и объединяем A-R под подпись итога
            for c in range(1, 19):
                ws.cell(row=row, column=c).value = None

            try:
                ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=18)
            except ValueError:
                pass

            c_a = ws.cell(row=row, column=1)
            c_a.value = text
            c_a.alignment = align_right
            c_a.font = Font(bold=True, size=11)

            c_s = ws.cell(row=row, column=19)
            c_s.value = value
            c_s.number_format = "#,##0.00"
            c_s.alignment = align_right
            c_s.font = Font(bold=True, size=11)

            for col in range(1, 20):
                ws.cell(row=row, column=col).border = thin_border

    def _fill_note(self, ws, smeta: Smeta) -> None:
        """Записывает примечание после блока итогов с объединением ячеек A-S"""
        note_text = smeta.note or ""
        if not note_text:
            return

        note_row = None
        for r in range(1, ws.max_row + 1):
            val = str(ws.cell(row=r, column=1).value or "").upper()
            if "ИТОГО ВСЕГО С НДС" in val:
                note_row = r + 1
                break

        if note_row is None:
            note_row = ws.max_row + 1

        for mr in list(ws.merged_cells.ranges):
            if mr.min_row <= note_row <= mr.max_row:
                try:
                    ws.unmerge_cells(str(mr))
                except ValueError:
                    continue

        for c in range(1, 20):
            ws.cell(row=note_row, column=c).value = None

        try:
            ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=19)
        except ValueError:
            pass

        note_cell = ws.cell(row=note_row, column=1)
        note_cell.value = note_text
        note_cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        note_cell.font = Font(size=10, italic=True)

        thin_border = Border(left=Side(style="thin"), right=Side(style="thin"),
                             top=Side(style="thin"), bottom=Side(style="thin"))
        for col in range(1, 20):
            ws.cell(row=note_row, column=col).border = thin_border

        # Высота строки — по числу строк примечания
        lines_count = note_text.count("\n") + 1
        ws.row_dimensions[note_row].height = max(45, lines_count * 18)

    def _last_content_row(self, ws) -> int:
        """Последняя строка с содержимым (позиции + итоги + примечание).

        Идём от конца листа вверх до первой строки, где есть значение.
        """
        for r in range(ws.max_row, self.start_row - 1, -1):
            for c in range(1, ws.max_column + 1):
                if ws.cell(row=r, column=c).value not in (None, ""):
                    return r
        return ws.max_row

    def _apply_print_area(self, ws) -> None:
        """Печать только заполненной области: A1:S<последняя строка с содержимым>.

        Убирает пустые страницы при печати после вставки/удаления строк.
        """
        last_row = self._last_content_row(ws)
        last_col = ws.max_column if ws.max_column and ws.max_column < 19 else 19
        try:
            ws.print_area = f"A1:{ws.cell(row=1, column=last_col).coordinate[0]}{last_row}"
        except Exception:
            logger.warning("Не удалось установить область печати")

    def export(self, db: Session, smeta_id: int) -> str:
        smeta = (
            db.query(Smeta)
            .options(
                joinedload(Smeta.items),
                joinedload(Smeta.work_type),
                joinedload(Smeta.dogovor).joinedload(Dogovor.nds_rate),
            )
            .filter(Smeta.id == smeta_id)
            .first()
        )
        if not smeta:
            raise ValueError(f"Смета с id={smeta_id} не найдена")

        if smeta.dogovor_id and not smeta.dogovor:
            smeta.dogovor = db.query(Dogovor).filter(Dogovor.id == smeta.dogovor_id).first()

        if not self._template_path.exists():
            raise FileNotFoundError(f"Шаблон не найден: {self._template_path}")

        # Реквизиты фирмы из настроек (п.5 ТЗ) — fallback для позиций без своих
        from app.services.settings_service import get_setting
        self._company_name = get_setting(db, "company_name", "ВЭК СЕРВИС")
        self._company_branch = get_setting(db, "company_branch", "4074177000")
        self._company_email = get_setting(db, "company_email", "mohovm@vekservis.ru")

        self._output_dir.mkdir(parents=True, exist_ok=True)

        safe_name = smeta.full_number.replace("/", "_").replace("\\", "_")
        filename = f"СМ_{safe_name}_{datetime.now():%Y-%m-%d}.xlsx"
        output_path = self._output_dir / filename

        shutil.copy2(self._template_path, output_path)

        wb = None
        try:
            wb = load_workbook(output_path)
            ws = wb.active

            self._fill_header(ws, smeta)
            self._unmerge_data_area(ws)

            items = list(smeta.items)
            self._current_smeta = smeta
            self._fill_positions(ws, items)
            self._fill_totals(ws, smeta, items)
            self._fill_note(ws, smeta)
            self._apply_print_area(ws)

            wb.save(output_path)
            logger.info(f"Смета экспортирована: {output_path}")
            return str(output_path.resolve())
        except Exception:
            logger.exception("Ошибка экспорта")
            if output_path.exists():
                output_path.unlink(missing_ok=True)
            raise
        finally:
            if wb is not None:
                wb.close()


def export_smeta_to_excel(db: Session, smeta_id: int):
    """Экспорт сметы в Excel (использует пути из конфига для поддержки .exe)"""
    exporter = SmetaExporter(template_path=EXCEL_TEMPLATE_PATH, output_dir=EXPORTS_DIR)
    return exporter.export(db, smeta_id)
