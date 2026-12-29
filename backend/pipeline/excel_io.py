"""Modern, branded, RTL Excel (.xlsx) export & import for the 2-stage ARA AGENT workflow."""
from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")

# Brand design tokens synced directly to ARA AGENT's UI design system
BRAND_THEME = {
    "banner_bg": "0F172A",       # Deep obsidian banner
    "accent": "00A693",          # Brand emerald teal
    "accent_dark": "008577",     # Darker teal for numbers/badges
    "date_badge_bg": "D1EFEA",   # Crisp mint-teal badge for isolated Jalali date
    "date_badge_fg": "006B5F",   # Deep emerald text for date badge
    "meta_bg": "E8F7F5",         # Soft mint metadata strip
    "row_even": "FFFFFF",
    "row_odd": "F5FAF9",         # Subtle mint-tinted alternating rows
    "en_even": "F4F8FD",         # Cool ice-blue surface for English prompt column
    "en_odd": "EBF3FC",
    "border": "D5E6E3",
    "border_strong": "94C9C1",
    "text_dark": "0F172A",
    "text_muted": "475569",
    "font_fa": "Yekan Bakh",
    "font_en": "Montserrat",
}

DEC_FILENAME = "01_decoupage.xlsx"
PROMPTS_FILENAME = "02_decoupage_prompts.xlsx"


def _strip_bidi(val: str) -> str:
    """Strip bidi isolate/override control chars while preserving ZWNJ (U+200C)."""
    return _BIDI_CONTROL_RE.sub("", val or "")


def _clean_cell(val: str) -> str:
    return ILLEGAL_CHARACTERS_RE.sub("", (val or "").strip())


def _format_display_date(date_lbl: str, calendar: str = "") -> str:
    """Normalize Jalali/Gregorian date labels for unambiguous LTR display in Excel."""
    s = _strip_bidi(_clean_cell(date_lbl or "")).translate(_FA_DIGITS).strip()
    if not s:
        return "—"
    # Jalali YYYY-MM-DD / YYYY/M/D
    m = re.match(r"^(1[34]\d{2})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if m:
        y, mo, d = m.groups()
        return f"{y}/{int(mo):02d}/{int(d):02d}"
    # Already-inverted Jalali DD-MM-YYYY / DD/MM/YYYY -> restore YYYY/MM/DD
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](1[34]\d{2})$", s)
    if m:
        d, mo, y = m.groups()
        return f"{y}/{int(mo):02d}/{int(d):02d}"
    # Gregorian YYYY-MM-DD / YYYY/M/D
    m = re.match(r"^((?:19|20)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if m:
        y, mo, d = m.groups()
        return f"{y}-{int(mo):02d}-{int(d):02d}"
    return s


def excel_path(folder: str | Path, stage: str = "decoupage") -> Path:
    fname = PROMPTS_FILENAME if stage == "prompts" else DEC_FILENAME
    return Path(folder) / fname


def _estimate_lines(text: str, col_width: int) -> int:
    s = (text or "").strip()
    if not s:
        return 1
    eff_chars = max(12, int(col_width * 0.72))
    lines = 0
    for para in s.split("\n"):
        lines += max(1, math.ceil(max(1, len(para)) / eff_chars))
    return max(1, lines)


def write_episode_excel(
    folder: str | Path,
    episode: dict,
    plans: Iterable[dict],
    project_name: str = "",
    stage: str = "decoupage",
) -> Path:
    """Create a modern, branded, RTL Excel file for Stage 1 (decoupage) or Stage 2 (prompts)."""
    stage_norm = "prompts" if stage == "prompts" else "decoupage"
    plans_list = list(plans)
    out = excel_path(folder, stage_norm)
    out.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "دکوپاژ و پرامپت" if stage_norm == "prompts" else "دکوپاژ"

    # Right-to-left sheet view & crisp gridlines
    ws.views.sheetView[0].rightToLeft = True
    ws.views.sheetView[0].showGridLines = True

    # Print / PDF setup (landscape A4 fitted to width, repeating header rows)
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:3"

    has_sep_dec = any(bool((p.get("decoupage_text") or "").strip()) for p in plans_list)
    has_video_note = any(bool((p.get("video_note") or "").strip()) for p in plans_list)
    if stage_norm == "prompts":
        if has_sep_dec:
            headers = ["شماره پلان", "متن نریشن", "دکوپاژ", "پرامپت فارسی", "پرامپت انگلیسی"]
            widths = [14, 34, 38, 44, 48]
        else:
            headers = ["شماره پلان", "دکوپاژ", "پرامپت فارسی", "پرامپت انگلیسی"]
            widths = [16, 46, 50, 56]
    else:
        if has_sep_dec:
            headers = ["شماره پلان", "متن نریشن", "دکوپاژ"]
            widths = [14, 44, 52]
        else:
            headers = ["شماره پلان", "دکوپاژ"]
            widths = [16, 92]
    if has_video_note:
        headers.append("یادداشت ویدیو")
        widths.append(34)

    max_col = len(headers)
    end_col_letter = get_column_letter(max_col)

    thin_side = Side(style="thin", color=BRAND_THEME["border"])
    strong_side = Side(style="thin", color=BRAND_THEME["border_strong"])
    med_accent = Side(style="medium", color=BRAND_THEME["accent"])
    header_bottom = Side(style="medium", color=BRAND_THEME["accent_dark"])

    # Row 1: Deep obsidian brand banner
    ws.merge_cells(f"A1:{end_col_letter}1")
    ep_title = _clean_cell(episode.get("name") or "قسمت جدید") or "قسمت جدید"
    ws["A1"] = f"ARA AGENT  •  {ep_title}"
    ws["A1"].font = Font(name=BRAND_THEME["font_en"], size=14, bold=True, color="FFFFFF")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center", readingOrder=2)
    ws.row_dimensions[1].height = 38
    banner_fill = PatternFill("solid", fgColor=BRAND_THEME["banner_bg"])
    for col_idx in range(1, max_col + 1):
        c1 = ws.cell(row=1, column=col_idx)
        c1.fill = banner_fill
        c1.border = Border(bottom=med_accent)

    # Row 2: Split metadata strip — isolated LTR date badge in A2 + RTL episode metadata in B2..{end}2
    date_display = _format_display_date(episode.get("date_label") or "", episode.get("date_calendar") or "")
    c_date = ws["A2"]
    c_date.value = date_display
    c_date.number_format = "@"
    c_date.font = Font(name=BRAND_THEME["font_en"], size=10, bold=True, color=BRAND_THEME["date_badge_fg"])
    c_date.fill = PatternFill("solid", fgColor=BRAND_THEME["date_badge_bg"])
    c_date.alignment = Alignment(horizontal="center", vertical="center", readingOrder=1)
    c_date.border = Border(left=strong_side, right=strong_side, bottom=strong_side)

    if max_col > 2:
        ws.merge_cells(f"B2:{end_col_letter}2")
    stage_label = "مرحله ۲ — دکوپاژ + پرامپت فارسی و انگلیسی" if stage_norm == "prompts" else "مرحله ۱ — دکوپاژ و زمان‌بندی پلان‌ها"
    proj_label = _clean_cell(project_name or "پیش‌فرض") or "پیش‌فرض"
    meta_text = f"پروژه: {proj_label}   •   {stage_label}   •   تعداد پلان: {len(plans_list)}"
    ws["B2"] = meta_text
    ws["B2"].font = Font(name=BRAND_THEME["font_fa"], size=10, bold=True, color=BRAND_THEME["text_dark"])
    ws["B2"].alignment = Alignment(horizontal="right", vertical="center", readingOrder=2, wrap_text=True)

    meta_fill = PatternFill("solid", fgColor=BRAND_THEME["meta_bg"])
    for col_idx in range(2, max_col + 1):
        c_meta = ws.cell(row=2, column=col_idx)
        c_meta.fill = meta_fill
        c_meta.border = Border(
            left=strong_side if col_idx == 2 else None,
            right=strong_side if col_idx == max_col else None,
            bottom=strong_side,
        )

    meta_total_width = sum(widths[1:])
    ws.row_dimensions[2].height = max(28, _estimate_lines(meta_text, meta_total_width) * 20 + 10)

    # Row 3: Teal table headers
    ws.row_dimensions[3].height = 32
    header_fill = PatternFill("solid", fgColor=BRAND_THEME["accent"])
    for col_idx, h in enumerate(headers, 1):
        c = ws.cell(row=3, column=col_idx, value=h)
        c.font = Font(name=BRAND_THEME["font_fa"], size=11, bold=True, color="FFFFFF")
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True, readingOrder=2)
        c.border = Border(
            left=thin_side,
            right=thin_side,
            top=thin_side,
            bottom=header_bottom,
        )

    ws.freeze_panes = "A4"

    # Data rows (Row 4+)
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    for idx, p in enumerate(plans_list):
        r = 4 + idx
        is_odd = idx % 2 == 1
        bg = BRAND_THEME["row_odd"] if is_odd else BRAND_THEME["row_even"]
        en_bg = BRAND_THEME["en_odd"] if is_odd else BRAND_THEME["en_even"]

        num_val = int(p.get("number") or (idx + 1))
        nar_text = _clean_cell(p.get("narration") or ("" if has_sep_dec else (p.get("frame_text") or "")))
        dec_text = _clean_cell(p.get("decoupage_text") or "")
        fa_text = _clean_cell(p.get("frame_text") or "")
        en_text = _clean_cell(p.get("prompt_en") or "")

        c_num = ws.cell(row=r, column=1, value=num_val)
        c_num.number_format = "0"
        c_num.font = Font(name=BRAND_THEME["font_en"], size=11.5, bold=True, color=BRAND_THEME["accent_dark"])
        c_num.fill = PatternFill("solid", fgColor=bg)
        c_num.alignment = Alignment(horizontal="center", vertical="center", readingOrder=1)
        c_num.border = cell_border

        col_ptr = 2
        c_nar = ws.cell(row=r, column=col_ptr, value=nar_text)
        c_nar.font = Font(name=BRAND_THEME["font_fa"], size=11, color=BRAND_THEME["text_dark"])
        c_nar.fill = PatternFill("solid", fgColor=bg)
        c_nar.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)
        c_nar.border = cell_border
        line_counts = [_estimate_lines(nar_text, widths[col_ptr - 1])]
        col_ptr += 1

        if has_sep_dec:
            c_dec = ws.cell(row=r, column=col_ptr, value=dec_text)
            c_dec.font = Font(name=BRAND_THEME["font_fa"], size=11, color=BRAND_THEME["text_dark"])
            c_dec.fill = PatternFill("solid", fgColor=bg)
            c_dec.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)
            c_dec.border = cell_border
            line_counts.append(_estimate_lines(dec_text, widths[col_ptr - 1]))
            col_ptr += 1

        if stage_norm == "prompts":
            c_fa = ws.cell(row=r, column=col_ptr, value=fa_text)
            c_fa.font = Font(name=BRAND_THEME["font_fa"], size=11, color=BRAND_THEME["text_dark"])
            c_fa.fill = PatternFill("solid", fgColor=bg)
            c_fa.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)
            c_fa.border = cell_border
            line_counts.append(_estimate_lines(fa_text, widths[col_ptr - 1]))
            col_ptr += 1

            c_en = ws.cell(row=r, column=col_ptr, value=en_text)
            c_en.font = Font(name=BRAND_THEME["font_en"], size=10.5, color=BRAND_THEME["text_dark"])
            c_en.fill = PatternFill("solid", fgColor=en_bg)
            c_en.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, readingOrder=1)
            c_en.border = cell_border
            line_counts.append(_estimate_lines(en_text, widths[col_ptr - 1]))
            col_ptr += 1

        if has_video_note:
            vid_text = _clean_cell(p.get("video_note") or "")
            c_vid = ws.cell(row=r, column=col_ptr, value=vid_text)
            c_vid.font = Font(name=BRAND_THEME["font_fa"], size=10.5, color=BRAND_THEME["text_dark"])
            c_vid.fill = PatternFill("solid", fgColor=bg)
            c_vid.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)
            c_vid.border = cell_border
            line_counts.append(_estimate_lines(vid_text, widths[col_ptr - 1]))

        max_lines = max(line_counts)
        ws.row_dimensions[r].height = max(32, min(360, max_lines * 21 + 18))

    for col_idx, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = w

    try:
        wb.save(out)
    except PermissionError as e:
        raise PermissionError(
            "فایل اکسل هم‌اکنون در برنامه Excel باز است و قفل شده؛ لطفاً ابتدا در Excel ذخیره (Ctrl+S) و فایل را ببندید یا دوباره تلاش کنید."
        ) from e
    return out


def _parse_plan_num(val, default_num: int) -> int:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        n = int(val)
        return n if n > 0 else default_num
    s = _strip_bidi(str(val or "")).translate(_FA_DIGITS).strip()
    m = re.search(r"\d+", s)
    if m:
        n = int(m.group(0))
        if n > 0:
            return n
    return default_num


def _match_header_cols(row_vals: list[str]) -> dict[str, int] | None:
    from . import persian_nlp

    cols: dict[str, int] = {}
    for idx, raw in enumerate(row_vals):
        h = re.sub(
            r"\s+",
            " ",
            persian_nlp.normalize_persian(str(raw or ""), zwnj_mode="keep", strip_diacritics=True, normalize_digits=True).strip().lower(),
        )
        if not h or "|" in h or "•" in h or "ara agent" in h or "پروژه:" in h or "تعداد پلان:" in h or len(h) > 45:
            continue
        if any(k in h for k in ("انگلیسی", "english", "prompt_en", "prompt en")):
            cols.setdefault("prompt_en", idx)
        elif any(k in h for k in ("پرامپت فارسی", "توصیف تصویر", "توصیف", "فریم", "موضوع", "prompt_fa", "prompt fa")) or (
            "پرامپت" in h and "انگلیسی" not in h
        ):
            cols.setdefault("prompt_fa", idx)
        elif any(k in h for k in ("نریشن", "گوینده", "متن", "narration", "script")):
            cols.setdefault("narration", idx)
        elif any(k in h for k in ("ویدیو", "ویدئو", "حرکت", "video_note", "video note", "video", "motion")):
            cols.setdefault("video_note", idx)
        elif any(k in h for k in ("دکوپاژ", "صحنه", "توصیف صحنه", "decoupage", "scene")):
            cols.setdefault("decoupage", idx)
        elif any(k in h for k in ("شماره", "ردیف", "shot", "plan", "no")) or h in ("#", "پلان"):
            cols.setdefault("number", idx)

    if len(cols) >= 2 or (("decoupage" in cols or "narration" in cols) and len([v for v in row_vals if v.strip()]) == 1):
        return cols
    return None


def read_plans_excel(source: Path | bytes) -> tuple[list[dict], str]:
    """Read plans from an .xlsx file (bytes or Path).

    Reading via raw bytes guarantees Windows does not fail with a sharing lock
    even when Microsoft Excel still has the workbook open after Ctrl+S.
    Returns (plans, detected_stage) where detected_stage is 'decoupage' or 'prompts'.
    """
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
    else:
        p = Path(source)
        if not p.is_file():
            raise FileNotFoundError(f"فایل اکسل یافت نشد: {p}")
        raw = p.read_bytes()

    wb = load_workbook(io.BytesIO(raw), data_only=True)
    ws = wb.active

    all_rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        vals = [("" if v is None else _strip_bidi(str(v)).strip()) for v in row]
        while vals and vals[-1] == "":
            vals.pop()
        all_rows.append(vals)

    header_row_idx: int | None = None
    col_map: dict[str, int] | None = None
    for idx, rvals in enumerate(all_rows[:12]):
        matched = _match_header_cols(rvals)
        if matched:
            header_row_idx = idx
            col_map = matched
            break

    data_rows = all_rows[header_row_idx + 1 :] if header_row_idx is not None else all_rows

    if col_map is None:
        max_cols = max((len(r) for r in data_rows if any(r)), default=0)
        if max_cols >= 5:
            col_map = {"number": 0, "narration": 1, "decoupage": 2, "prompt_fa": 3, "prompt_en": 4}
        elif max_cols == 4:
            col_map = {"number": 0, "decoupage": 1, "prompt_fa": 2, "prompt_en": 3}
        elif max_cols == 3:
            col_map = {"number": 0, "decoupage": 1, "prompt_fa": 2}
        elif max_cols == 2:
            col_map = {"number": 0, "decoupage": 1}
        else:
            col_map = {"decoupage": 0}

    has_both_nar_dec = ("narration" in col_map and "decoupage" in col_map)
    plans: list[dict] = []
    seen_nums: set[int] = set()
    for rvals in data_rows:
        if not any(rvals):
            continue

        def _get(key: str) -> str:
            ci = col_map.get(key)  # type: ignore[union-attr]
            if ci is None or ci >= len(rvals):
                return ""
            return _strip_bidi(rvals[ci]).strip()

        raw_nar = _get("narration")
        raw_dec = _get("decoupage")
        raw_vid = _get("video_note")
        fa_text = _get("prompt_fa")
        en_text = _get("prompt_en")

        if has_both_nar_dec:
            nar_text = raw_nar
            dec_text = raw_dec
        else:
            nar_text = raw_nar or raw_dec
            dec_text = ""

        if not (nar_text or dec_text or fa_text or en_text):
            continue

        raw_num = _get("number")
        # Guard against banner/metadata rows accidentally treated as data when no headers exist
        guard_txt = nar_text or dec_text
        if header_row_idx is None and (
            "ARA AGENT" in guard_txt
            or "ARA AGENT" in raw_num
            or guard_txt.startswith("پروژه:")
            or ("پروژه:" in guard_txt and ("تعداد پلان:" in guard_txt or "مرحله" in guard_txt))
        ):
            continue

        next_default = len(plans) + 1
        num = _parse_plan_num(raw_num, next_default)
        while num in seen_nums:
            num += 1
        seen_nums.add(num)

        plans.append(
            {
                "number": num,
                "start_sec": None,
                "end_sec": None,
                "narration": nar_text,
                "decoupage_text": dec_text,
                "video_note": raw_vid,
                "mood": "",
                "director_note": "",
                "is_contrast": 0,
                "frame_text": fa_text,
                "prompt_en": en_text,
            }
        )

    if not plans:
        raise ValueError("هیچ پلانی در فایل اکسل یافت نشد.")

    has_prompts = any((p["frame_text"] or p["prompt_en"]) for p in plans)
    detected_stage = "prompts" if has_prompts else "decoupage"
    return plans, detected_stage
