"""Decoupage: parse a ready shot list, or build one from narration with the LLM."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import db, skill_loader
from .prompt import rules_block, rules_block_combined

_FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
NUM = r"(\d+(?:[.,]\d+)?)"
TIME_RE = re.compile(rf"{NUM}\s*(?:ثانیه|ث|s|sec)?\s*(?:تا|الی|-|–|—|to)\s*(?:ثانیه\s*)?{NUM}")
HEAD_RE = re.compile(r"^\s*(?:پلان|شات|نما|plan|shot)\s*(?:شماره)?\s*(\d+)\s*[:\-–.)]*\s*(.*)$", re.I)
NUMHEAD_RE = re.compile(r"^\s*(\d+)\s*[.)\-–:]\s*(.*)$")
FIELD_RE = re.compile(
    r"^\s*(بازه\s*متن|حالت|فضا|حس|مود|mood|متن\s*کامل|متن\s*نریشن|نریشن|گوینده|متن|narration|script|"
    r"دکوپاژ(?:\s*پلان|\s*مربوط(?:\s*به\s*این\s*بخش)?)?|توصیف\s*صحنه|شرح\s*صحنه|داستان\s*تصویری|صحنه|تصاویر|تصویر|نما|decoupage(?:_text)?|scene|visual|"
    r"پرامپت\s*ویدیو(?:سازی)?|ویدیو|ویدئو|حرکت|انیمیشن|video(?:_note)?|motion|"
    r"پرامپت\s*تصویر(?:سازی)?|پرامپت\s*فارسی|پرامپت\s*انگلیسی|prompt_fa|prompt_en|english_prompt|"
    r"نوع\s*پایان\s*پلان|"
    r"فریم\s*اول|شرح|توصیف\s*تصویر(?:\s*\(موضوع\))?|توصیف|موضوع|frame(?:_1)?)\s*[:：]\s*(.*)$",
    re.I,
)
STANDALONE_FIELD_RE = re.compile(
    r"^\s*(?:[-•*#]+\s*)?(متن\s*کامل|متن\s*نریشن|نریشن|گوینده|narration|script|"
    r"دکوپاژ(?:\s*پلان)?|توصیف\s*صحنه|شرح\s*صحنه|داستان\s*تصویری|صحنه|تصاویر|تصویر|نما|decoupage(?:_text)?|scene|visual|"
    r"پرامپت\s*ویدیو(?:سازی)?|ویدیو|ویدئو|حرکت|انیمیشن|video(?:_note)?|motion|"
    r"پرامپت\s*تصویر(?:سازی)?|پرامپت\s*فارسی|پرامپت\s*انگلیسی|prompt_fa|prompt_en|"
    r"نوع\s*پایان\s*پلان|"
    r"حالت|فضا|حس|مود|mood)\s*[:：\-–]*\s*$",
    re.I,
)
_INLINE_SEP_RE = re.compile(r"\s*[|؛;]\s*(?=(?:متن\s*کامل|متن\s*نریشن|نریشن|گوینده|متن|narration|script|دکوپاژ|توصیف\s*صحنه|شرح\s*صحنه|داستان\s*تصویری|صحنه|تصاویر|تصویر|نما|decoupage(?:_text)?|scene|visual|پرامپت\s*ویدیو(?:سازی)?|ویدیو|ویدئو|حرکت|انیمیشن|video(?:_note)?|motion|پرامپت\s*تصویر(?:سازی)?|پرامپت\s*فارسی|پرامپت\s*انگلیسی|prompt_fa|prompt_en|english_prompt|فریم\s*اول|توصیف\s*تصویر|حالت|فضا|حس|مود|mood)\s*[:：])", re.I)


def _classify_field_key(raw_key: str) -> str:
    key = re.sub(r"\s+", " ", (raw_key or "").strip().lower())
    if key.startswith("بازه"):
        return "range"
    if key in ("حالت", "فضا", "حس", "مود", "mood"):
        return "mood"
    if key in ("نریشن", "متن نریشن", "متن", "narration", "متن کامل", "گوینده", "script"):
        return "narration"
    if key.startswith("پرامپت ویدیو") or key in ("ویدیو", "ویدئو", "حرکت", "انیمیشن", "video", "video_note", "motion"):
        return "video_note"
    if key.startswith("دکوپاژ") or key in ("صحنه", "توصیف صحنه", "شرح صحنه", "داستان تصویری", "تصویر", "تصاویر", "نما", "decoupage", "decoupage_text", "scene", "visual"):
        return "decoupage_text"
    if key in ("پرامپت انگلیسی", "prompt_en", "english_prompt"):
        return "prompt_en"
    if key.startswith("نوع پایان"):
        return "ignore"
    return "frame_text"


def _f(x: str) -> float:
    return float(x.replace(",", "."))


def _norm(text: str) -> str:
    from . import persian_nlp

    return persian_nlp.normalize_persian(
        text,
        zwnj_mode="keep",
        strip_diacritics=False,
        normalize_digits=True,
        fold_alef=False,
    )


def _from_json_list(data) -> list[dict]:
    plans = []
    for i, it in enumerate(data, 1):
        if not isinstance(it, dict):
            continue
        frame = it.get("frame_1") or it.get("frame_1_description") or it.get("prompt_fa") or it.get("frame") or it.get("description") or ""
        prompt_en = it.get("prompt_en") or it.get("english_prompt") or it.get("frame_1_en") or ""
        has_nar = bool(it.get("narration_segment") or it.get("narration"))
        dec_txt = str(
            it.get("decoupage_text")
            or it.get("scene")
            or (it.get("decoupage") if has_nar else "")
            or ""
        ).strip()
        plans.append({
            "number": int(it.get("shot") or it.get("shot_number") or it.get("plan") or i),
            "start_sec": it.get("start_sec"), "end_sec": it.get("end_sec"),
            "narration": str(it.get("narration_segment") or it.get("narration") or it.get("decoupage") or "").strip(),
            "decoupage_text": dec_txt,
            "video_note": str(it.get("video_note") or it.get("video") or it.get("motion") or "").strip(),
            "selected_decoupages": "",
            "mood": it.get("mood") or it.get("action") or "",
            "is_contrast": 1 if (it.get("contrast") or it.get("is_contrast")) else 0,
            "director_note": str(it.get("director_note") or it.get("note") or "").strip(),
            "frame_text": str(frame).strip(),
            "prompt_en": str(prompt_en).strip(),
        })
    return [p for p in plans if p["frame_text"] or p["narration"] or p["decoupage_text"] or p["prompt_en"]]


def _normalize_json_outside_strings(raw: str) -> str:
    """Convert unquoted Persian/Arabic digits and stray Persian commas outside JSON string literals."""
    out: list[str] = []
    in_str = False
    esc = False
    for ch in raw:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
                out.append(ch)
            elif ch == "،":
                out.append(",")
            else:
                out.append(ch.translate(_FA))
    return "".join(out)


def _parse_json_candidate(raw: str):
    from . import persian_nlp

    cleaned = persian_nlp.clean_invisible(raw).strip()
    norm_outer = _normalize_json_outside_strings(cleaned)
    for attempt in (
        cleaned,
        re.sub(r",\s*([}\]])", r"\1", cleaned),
        re.sub(r",\s*([}\]])", r"\1", norm_outer),
        re.sub(r",\s*([}\]])", r"\1", norm_outer.replace("“", '"').replace("”", '"')),
    ):
        try:
            data = json.loads(attempt)
            if isinstance(data, dict):
                for key in ("plans", "shots", "scenes", "items", "decoupage"):
                    if isinstance(data.get(key), list):
                        return data[key]
            if isinstance(data, list):
                return data
        except Exception:
            continue
    return None


def extract_json(text: str):
    candidates: list[str] = []
    for m in re.finditer(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", text, re.S):
        candidates.append(m.group(1))
    # Try every '[' opening position so Persian preambles containing '[...]' never break extraction
    e_arr = text.rfind("]")
    if e_arr != -1:
        pos = 0
        seen_arr = 0
        while seen_arr < 8:
            s = text.find("[", pos)
            if s == -1 or s >= e_arr:
                break
            candidates.append(text[s:e_arr + 1])
            pos = s + 1
            seen_arr += 1
    os_, oe = text.find("{"), text.rfind("}")
    if os_ != -1 and oe > os_:
        candidates.append(text[os_:oe + 1])
    for raw in candidates:
        parsed = _parse_json_candidate(raw)
        if parsed is not None:
            return parsed
    raise ValueError("JSON دکوپاژ پیدا نشد")


def parse_direct(text: str) -> list[dict]:
    """Accepts JSON (skill format) or free text with 'پلان N' / 'N.' headings,
    optional 'X تا Y' times and optional 'حالت:' / 'فریم اول:' fields.
    Fallback: every paragraph is one plan."""
    t = _norm(text).strip()
    if not t:
        return []
    if t.lstrip().startswith("[") or "```" in t:
        try:
            return _renumber(_from_json_list(extract_json(t)))
        except Exception:
            pass

    lines = t.split("\n")
    has_heads = any(HEAD_RE.match(l) for l in lines)
    blocks: list[list[str]] = []
    if has_heads:
        for l in lines:
            if HEAD_RE.match(l):
                blocks.append([l])
            elif blocks:
                blocks[-1].append(l)
    elif sum(bool(NUMHEAD_RE.match(l)) for l in lines) >= 2:
        for l in lines:
            if NUMHEAD_RE.match(l):
                blocks.append([l])
            elif blocks:
                blocks[-1].append(l)
    else:
        for para in re.split(r"\n\s*\n", t):
            if para.strip():
                blocks.append(para.strip().split("\n"))

    plans = []
    for b in blocks:
        p = {"number": None, "start_sec": None, "end_sec": None, "narration": "", "mood": "", "frame_text": ""}
        rest: list[str] = []
        for j, l in enumerate(b):
            if j == 0:
                m = HEAD_RE.match(l) or (NUMHEAD_RE.match(l) if not has_heads else None)
                if m:
                    p["number"] = int(m.group(1))
                    l = m.group(2)
            tm = TIME_RE.search(l)
            if tm and p["start_sec"] is None:
                p["start_sec"], p["end_sec"] = _f(tm.group(1)), _f(tm.group(2))
                l = (l[:tm.start()] + l[tm.end():])
                l = re.sub(r"^[\s|:،,\-–()\[\]]*(?:از)?\s*(?:ثانیه)?\s*", "", l)
                l = re.sub(r"^[\s|:،,\-–()\[\]]*(?:ثانیه)?[\s|:،,\-–()\[\]]*", "", l).strip()
            fm = FIELD_RE.match(l)
            if fm:
                key, val = re.sub(r"\s+", " ", fm.group(1).lower()), fm.group(2).strip()
                if key.startswith("بازه"):
                    continue
                if key in ("حالت", "فضا", "حس", "مود", "mood"):
                    p["mood"] = val
                elif key in ("نریشن", "متن", "narration", "متن کامل"):
                    p["narration"] = val
                else:
                    p["frame_text"] = val
                continue
            if l.strip():
                rest.append(l.strip())
        if not p["frame_text"]:
            p["frame_text"] = " ".join(rest).strip()
        if p["frame_text"]:
            plans.append(p)
    return _renumber(plans)


def parse_decoupage_items(text: str) -> tuple[list[dict], str]:
    """Parse Stage-1 ready decoupage text into numbered plans.

    Returns (plans, workflow_stage).
    - If the input already supplies separate explicit prompts (e.g. full JSON or
      `توصیف تصویر:` blocks for all plans), returns workflow_stage='prompts'.
    - Otherwise puts each plan/paragraph/line into `narration` and returns
      workflow_stage='decoupage' so the user starts with 01_decoupage.xlsx.
    """
    t = _norm(text).strip()
    if not t:
        return [], "decoupage"

    if t.lstrip().startswith("[") or "```" in t:
        try:
            parsed = _renumber(_from_json_list(extract_json(t)))
            if parsed:
                has_explicit_prompts = any((p.get("frame_text") or p.get("prompt_en")) for p in parsed)
                return parsed, ("prompts" if has_explicit_prompts else "decoupage")
        except Exception:
            pass

    lines = t.split("\n")
    has_heads = any(HEAD_RE.match(l) for l in lines)
    num_heads = sum(bool(NUMHEAD_RE.match(l)) for l in lines)
    blocks: list[list[str]] = []

    if has_heads:
        for l in lines:
            if HEAD_RE.match(l):
                blocks.append([l])
            elif blocks:
                blocks[-1].append(l)
    elif num_heads >= 2:
        for l in lines:
            if NUMHEAD_RE.match(l):
                blocks.append([l])
            elif blocks:
                blocks[-1].append(l)
    elif re.search(r"\n\s*\n", t):
        for para in re.split(r"\n\s*\n", t):
            if para.strip():
                blocks.append(para.strip().split("\n"))
    else:
        non_empty = [l.strip() for l in lines if l.strip()]
        blocks = [[l] for l in non_empty]

    plans: list[dict] = []
    explicit_prompt_count = 0
    for b in blocks:
        p = {
            "number": None,
            "start_sec": None,
            "end_sec": None,
            "narration": "",
            "decoupage_text": "",
            "video_note": "",
            "selected_decoupages": "",
            "mood": "",
            "director_note": "",
            "is_contrast": 0,
            "frame_text": "",
            "prompt_en": "",
        }
        rest: list[str] = []
        active_field: str | None = None
        for j, l in enumerate(b):
            if j == 0:
                m = HEAD_RE.match(l) or (NUMHEAD_RE.match(l) if not has_heads else None)
                if m:
                    p["number"] = int(m.group(1))
                    l = m.group(2)
            tm = TIME_RE.search(l)
            if tm and p["start_sec"] is None:
                p["start_sec"], p["end_sec"] = _f(tm.group(1)), _f(tm.group(2))
                l = (l[:tm.start()] + l[tm.end():])
                l = re.sub(r"^[\s|:،,\-–()\[\]]*(?:از)?\s*(?:ثانیه)?\s*", "", l)
                l = re.sub(r"^[\s|:،,\-–()\[\]]*(?:ثانیه)?[\s|:،,\-–()\[\]]*", "", l).strip()

            if not l.strip():
                continue

            sm = STANDALONE_FIELD_RE.match(l)
            if sm:
                sfkey = _classify_field_key(sm.group(1))
                if sfkey in ("narration", "decoupage_text", "video_note", "frame_text", "prompt_en", "mood"):
                    active_field = sfkey
                else:
                    active_field = None
                continue

            sub_parts = _INLINE_SEP_RE.split(l) if l.strip() else []
            matched_any_field = False
            for sp in sub_parts:
                sp_s = sp.strip()
                if not sp_s:
                    continue
                fm = FIELD_RE.match(sp_s)
                if fm:
                    matched_any_field = True
                    fkey = _classify_field_key(fm.group(1))
                    val = fm.group(2).strip()
                    if fkey == "range":
                        active_field = None
                        continue
                    if fkey == "mood":
                        p["mood"] = val
                        active_field = None
                    elif fkey == "narration":
                        if val:
                            p["narration"] = (f"{p['narration']}\n{val}".strip() if p["narration"] else val)
                        active_field = "narration"
                    elif fkey == "decoupage_text":
                        if val:
                            p["decoupage_text"] = (f"{p['decoupage_text']}\n{val}".strip() if p["decoupage_text"] else val)
                        active_field = "decoupage_text"
                    elif fkey == "video_note":
                        if val:
                            p["video_note"] = (f"{p['video_note']}\n{val}".strip() if p["video_note"] else val)
                        active_field = "video_note"
                    elif fkey == "prompt_en":
                        if val:
                            p["prompt_en"] = (f"{p['prompt_en']} {val}".strip() if p["prompt_en"] else val)
                            explicit_prompt_count += 1
                        active_field = "prompt_en"
                    else:
                        if val:
                            p["frame_text"] = (f"{p['frame_text']}\n{val}".strip() if p["frame_text"] else val)
                            explicit_prompt_count += 1
                        active_field = "frame_text"
                elif active_field and active_field in ("narration", "decoupage_text", "video_note", "frame_text", "prompt_en"):
                    sep = " " if active_field == "prompt_en" else "\n"
                    p[active_field] = (f"{p[active_field]}{sep}{sp_s}".strip() if p[active_field] else sp_s)
                else:
                    rest.append(sp_s)
            if not matched_any_field and not sub_parts and l.strip():
                rest.append(l.strip())

        body_text = " ".join(rest).strip()
        if not p["narration"] and not p["decoupage_text"] and body_text:
            p["narration"] = body_text
        elif p["narration"] and not p["decoupage_text"] and not p["frame_text"] and body_text:
            p["decoupage_text"] = body_text
        elif not p["narration"] and p["decoupage_text"] and body_text:
            p["narration"] = body_text
        if not p["narration"] and not p["decoupage_text"] and p["frame_text"]:
            p["narration"] = p["frame_text"]

        if p["narration"] or p["decoupage_text"] or p["frame_text"] or p["prompt_en"]:
            plans.append(p)

    plans = _renumber(plans)
    has_separate_prompts = explicit_prompt_count > 0 and all(bool(p.get("frame_text") or p.get("prompt_en")) for p in plans)
    return plans, ("prompts" if has_separate_prompts else "decoupage")


def _renumber(plans: list[dict]) -> list[dict]:
    seen = set()
    expected = 1
    for i, p in enumerate(plans, 1):
        n = p.get("number")
        # Fix Persian Word RTL digit-reversed plan numbers (e.g. 41 -> 14, 51 -> 15)
        if n and len(str(int(n))) >= 2 and str(int(n)) == str(expected)[::-1] and expected not in seen:
            n = expected
            p["number"] = n
        if not n or n in seen:
            n = i
            p["number"] = n
        seen.add(n)
        expected = int(n) + 1
    return plans


DIRECTING_STYLES = {
    "literal": (
        "سبک کارگردانی: وفادار به متن — تصویرسازی دقیق و مستقیم مطابق متن نریشن؛ "
        "فقط در کنایه‌های کاملاً آشکار خلاف ظاهر متن برو."
    ),
    "balanced": (
        "سبک کارگردانی: متعادل و هوشمند — ابتدا لحن، زیرمتن و فضای کل نریشن را تحلیل کن؛ "
        "هر جا نمایش صحنه‌ای خلاف ظاهر متن نریشن (تضاد تصویری، کنایه، شوخی بصری یا نمایش واقعیت پشت حرف گوینده) "
        "بار طنز یا درام انیمیشن را قوی‌تر می‌کند، عمداً تصویر متضاد بساز."
    ),
    "ironic": (
        "سبک کارگردانی: طنز و تضاد تصویری — تأکید قوی بر زیرمتن، کنایه و تضاد خلاقانه بین گفته گوینده و واقعیت تصویری صحنه "
        "(مثلاً گوینده از آرامش و کنترل بگوید اما در تصویر شخصیت وسط آشوب و انفجار باشد)."
    ),
    "smart": (
        "سبک کارگردانی: هوشمند و تطبیقی (تحلیل عمیق هدف نویسنده و اثرگذاری بر مخاطب) — "
        "ابتدا کل متن را مانند یک کارگردان ارشد تحلیل کن: هدف اصلی نویسنده از نوشتن این متن چیست؟ چه پیام، حس یا واکنشی قرار است به مخاطب منتقل شود؟ "
        "سپس بهترین استراتژی تصویری (ترکیب هوشمند تصویرسازی مستقیم، استعاره بصری، کلوزآپ احساسی، یا تضاد طنزآمیز) را انتخاب کن تا هدف نویسنده با بیشترین اثرگذاری به مخاطب منتقل شود. "
        "همچنین از تجربه دکوپاژهای قبلی، نمونه‌ها و بازخوردهای همین پروژه یاد بگیر و کیفیت روایت بصری را نسبت به قسمت‌های قبلی ارتقا بده (بدون تکرار صحنه‌ها)."
    ),
}

AUTO_SYSTEM = """تو کارگردان و دکوپاژنویس یک انیمیشن کاریکاتوری فارسی هستی. پیش از تقسیم‌بندی، کل متن نریشن را از نظر لحن، طنز، کنایه، زیرمتن و ریتم دراماتیک تحلیل کن و سپس نریشن را به پلان‌ها تقسیم کن.

{style_guidance}

تحلیل متن، زیرمتن و تضاد تصویری:
- همیشه فقط ترجمه‌ی تحت‌اللفظی کلمات نرو. ببین گوینده واقعاً چه حسی را منتقل می‌کند و انیمیشن با چه تصویری جذاب‌تر و خنده‌دارتر یا تأثیرگذارتر می‌شود.
- هر جا تضاد بین صدا و تصویر (مثلاً ادعای موفقیت در حالی که صحنه فاجعه است، یا حرف جدی با واکنش اغراق‌شده کاراکتر) به روایت کمک می‌کند، عمداً «frame_1» را خلاف ظاهر نریشن طراحی کن، مقدار «contrast» را true بگذار و در «director_note» خیلی کوتاه (یک جمله فارسی) دلیل این انتخاب کارگردانی را بنویس.
- در پلان‌های عادی که تصویر هم‌راستای متن است، «contrast» را false و «director_note» را خالی ("") بگذار.

قوانین تقسیم متن:
- کل نریشن را از اول تا آخر، به ترتیب و بدون جاافتادگی یا تکرار، بین پلان‌ها تقسیم کن.
- «narration_segment» هر پلان باید عیناً همان تکه‌ی پیوسته از متن نریشن باشد (کلمه به کلمه، بدون بازنویسی یا خلاصه). اگر همه‌ی segmentها را پشت هم بگذاریم باید دقیقاً کل نریشن به دست بیاید.
- هر پلان = یک ایده‌ی تصویری؛ هر جا تصویر ذهنی عوض می‌شود پلان جدید بزن. معمولاً ۲ تا ۶ ثانیه.

قوانین زمان:
- سرعت خواندن حدود {wps} کلمه در ثانیه است. start_sec و end_sec را بر همین اساس تخمین بزن؛ پیوسته (end هر پلان = start پلان بعد) و از ۰ شروع شود.

قوانین «frame_1» و «prompt_en» (مقدار انگلیسی مستقیماً جای (موضوع) در پرامپت ثابت تصویر قرار می‌گیرد):
- «frame_1» یک توصیف فارسی مستقل و قابل‌تصویرسازی از فریم اول همان پلان: چه کسی (ظاهر، لباس، حالت چهره)، چه کاری می‌کند، کجا، چه اشیایی در صحنه هست.
- «prompt_en» معادل دقیق، روان و مصور انگلیسی همان «frame_1» برای ساخت تصویر (فقط توصیف صحنه، کاراکتر و عمل؛ بدون سبک، نورپردازی و کیفیت کلی).
- اگر لازم است متن کوتاه داخل حباب گفتگو یا تابلو را در گیومه بیاور.
- سبک، نورپردازی، کیفیت و رنگ‌بندی ننویس (در پرامپت ثابت هست).
- هر پلان مستقل است: شخصیت‌ها را هر بار دوباره توصیف کن، از «همان» یا «او» بدون مرجع استفاده نکن.

«mood»: چند کلمه درباره حس/فضای پلان.

خروجی فقط و فقط یک آرایه JSON معتبر با این کلیدها (بدون هیچ توضیح اضافه):
[{{"shot":1,"start_sec":0,"end_sec":4,"narration_segment":"...","mood":"...","contrast":false,"director_note":"","frame_1":"...","prompt_en":"..."}}]"""


def _skill_guidance_excerpt() -> str:
    skill_dir = skill_loader.find_skill_dir()
    if not skill_dir:
        return ""
    md_path = skill_dir / "SKILL.md"
    if not md_path.is_file():
        return ""
    try:
        md = md_path.read_text(encoding="utf-8")
    except Exception:
        return ""
    cleaned = re.sub(r"### Fixed Prompt Template\s*```[a-z]*\n.*?```", "", md, flags=re.S).strip()
    return cleaned[:3000] if cleaned else ""


LEARN_STYLE_SYSTEM = """تو یک کارگردان ارشد و تحلیلگر سبک انیمیشن هستی. مأموریت تو تحلیل نمونه‌های واقعی یک پروژه (جفتِ متن نریشن + دکوپاژ + در صورت وجود تصاویر خروجی آن پلان‌ها) و تدوین یک «کتابچه سبک کارگردانی» (Style Playbook) دقیق، خلاصه و عملی به زبان فارسی است.

هدف بسیار مهم: ما به هیچ وجه نمی‌خواهیم در قسمت‌های بعدی لوکیشن‌ها، جملات، کاراکترهای فرعی یا شوخی‌های خاص این نمونه‌ها کپی شود! بلکه می‌خواهیم منطق کارگردانی، ریتم برش، نحوه تصویرسازی زیرمتن و زبان بصری نویسنده را استخراج کنی تا برای هر داستان تازه‌ای خلاقانه اعمال شود.

خروجی را دقیقاً با این ۶ بخش کوتاه و کاربردی (جمعاً حداکثر ۵۵۰ کلمه، بولت‌پوینتی و کاملاً شفاف) بنویس و هیچ توضیح اضافه یا مقدمه ننویس:
1. ریتم و تقطیع پلان‌ها (میانگین مدت پلان‌ها، چه زمانی کات می‌خورد)
2. منطق طنز، کنایه و تضاد تصویری (کی تصویر خلاف نریشن می‌رود و چطور زیرمتن به تصویر تبدیل می‌شود)
3. کادربندی، زاویه دوربین و حرکت ضمنی (ترکیب لانگ/کلوزآپ، زاویه دید، ریتم بصری)
4. زبان بصری کاراکتر و جزئیات صحنه (حالات چهره، فیزیک، نوع جزئیات پس‌زمینه — از روی تصاویر و توصیف‌ها)
5. الگوی نگارش «frame_1» (لحن و سطح جزئیات، طول متن، استفاده از تابلو/حباب متن و...)
6. خط قرمزها و اصل ضدتکرار (چه چیزهایی در این پروژه نباید تکرار یا کلیشه شود)"""


def _pick_representative_images(samples: list[dict], limit: int = 4) -> list[dict]:
    """Round-robin pick up to `limit` images across enabled samples so no single episode dominates."""
    buckets: list[list[dict]] = []
    for s in samples:
        imgs = [im for im in s.get("images", []) if im.get("path") and Path(im["path"]).is_file()]
        if imgs:
            imgs.sort(key=lambda x: (0 if x.get("plan_number") else 1, x.get("plan_number") or 0, x["id"]))
            buckets.append(imgs)
    picked: list[dict] = []
    while buckets and len(picked) < limit:
        nxt: list[list[dict]] = []
        for b in buckets:
            if len(picked) < limit and b:
                picked.append(b.pop(0))
            if b:
                nxt.append(b)
        buckets = nxt
    return picked


async def learn_project_style(provider, project_id: int, mode: str = "merge") -> dict:
    """Analyze active episode samples (narration + decoupage + optional images) and distill a Style Playbook."""
    import tempfile
    from pathlib import Path as _P
    from ..imaging import prepare_analysis_image
    from ..providers.base import AuthError, BotCheckError, ProviderError, RateLimitError

    proj = db.get_project(project_id)
    if not proj:
        raise ValueError("پروژه یافت نشد")
    samples = db.q(
        "SELECT * FROM episode_samples WHERE project_id=? AND enabled=1 ORDER BY id DESC LIMIT 6",
        (project_id,),
    )
    if not samples:
        raise ValueError("حداقل یک نمونه فعال (شامل متن یا دکوپاژ) برای یادگیری سبک لازم است.")
    for s in samples:
        s["images"] = db.q(
            "SELECT * FROM sample_images WHERE sample_id=? ORDER BY COALESCE(plan_number, 9999), id",
            (s["id"],),
        )

    picked_imgs = _pick_representative_images(samples, limit=4)
    parts: list[str] = []
    existing_playbook = (proj.get("style_playbook") or "").strip()
    if mode == "merge" and existing_playbook:
        parts.append(
            "کتابچه سبک فعلی پروژه (اصلاحات و نکات قبلی را حفظ کن و نکات تازه نمونه‌های زیر را هوشمندانه در آن ادغام و پخته‌تر کن):\n"
            f"{existing_playbook[:4000]}"
        )

    parts.append("نمونه‌های فعال این پروژه:")
    for idx, s in enumerate(samples, 1):
        s_title = s.get("title") or f"قسمت {s['id']}"
        block = [f"\n=== نمونه {idx}: {s_title} ==="]
        if (s.get("narration_text") or "").strip():
            block.append(f"متن نریشن اصلی:\n{s['narration_text'].strip()[:4500]}")
        if (s.get("decoupage_text") or "").strip():
            block.append(f"دکوپاژ این قسمت:\n{s['decoupage_text'].strip()[:5500]}")
        s_imgs = [im for im in s.get("images", []) if im in picked_imgs]
        if s_imgs:
            descs = []
            for im in s_imgs:
                tag = f"پلان {im['plan_number']}" if im.get("plan_number") else _P(im["path"]).name
                if (im.get("caption") or "").strip():
                    tag += f" ({im['caption'].strip()})"
                descs.append(tag)
            block.append("تصاویر پیوست‌شده مربوط به این نمونه: " + "، ".join(descs))
        elif s.get("images"):
            block.append(f"(این نمونه دارای {len(s['images'])} تصویر تولیدشده است)")
        parts.append("\n".join(block))

    user_msg = "\n\n".join(parts)
    fallback_text_only = False
    compressed_paths: list[str] = []
    with tempfile.TemporaryDirectory(prefix="anim_style_") as td:
        for i, im in enumerate(picked_imgs, 1):
            try:
                dst = _P(td) / f"sample_{i}.jpg"
                prepare_analysis_image(_P(im["path"]), dst, max_side=1024)
                compressed_paths.append(str(dst))
            except Exception:
                continue
        try:
            playbook = await provider.generate_text(
                LEARN_STYLE_SYSTEM, user_msg, image_paths=compressed_paths or None
            )
        except (AuthError, BotCheckError, RateLimitError):
            raise
        except ProviderError:
            if not compressed_paths:
                raise
            playbook = await provider.generate_text(LEARN_STYLE_SYSTEM, user_msg, image_paths=None)
            fallback_text_only = True

    clean_pb = (playbook or "").strip()
    if not clean_pb:
        raise ValueError("پاسخی برای کتابچه سبک دریافت نشد.")
    updated_at = db.now()
    db.ex(
        "UPDATE projects SET style_playbook=?, style_playbook_updated_at=? WHERE id=?",
        (clean_pb, updated_at, project_id),
    )
    return {
        "style_playbook": clean_pb,
        "samples_used": len(samples),
        "images_used": 0 if fallback_text_only else len(compressed_paths),
        "fallback_text_only": fallback_text_only,
        "updated_at": updated_at,
    }


def _collect_project_history_context(project_id: int, exclude_episode_id: int | None = None, query_text: str = "") -> str:
    """Gather concise context from past episodes' decoupages and semantically relevant approved images."""
    from . import memory

    parts: list[str] = []
    if exclude_episode_id is not None:
        past_eps = db.q(
            "SELECT id, name, directing_style, smart_analysis FROM episodes "
            "WHERE project_id=? AND id!=? AND EXISTS (SELECT 1 FROM plans p WHERE p.episode_id=episodes.id) "
            "ORDER BY id DESC LIMIT 3",
            (project_id, int(exclude_episode_id)),
        )
    else:
        past_eps = db.q(
            "SELECT id, name, directing_style, smart_analysis FROM episodes "
            "WHERE project_id=? AND EXISTS (SELECT 1 FROM plans p WHERE p.episode_id=episodes.id) "
            "ORDER BY id DESC LIMIT 3",
            (project_id,),
        )
    if past_eps:
        ep_blocks: list[str] = []
        for ep in past_eps:
            plans = db.q(
                "SELECT number, narration, mood, director_note, frame_text FROM plans "
                "WHERE episode_id=? ORDER BY number, id LIMIT 8",
                (ep["id"],),
            )
            if not plans:
                continue
            lines = [f"- قسمت قبلی «{ep['name']}» ({len(plans)} پلان نمونه):"]
            for p in plans:
                nar = (p.get("narration") or "").strip()[:140]
                frm = (p.get("frame_text") or "").strip()[:160]
                note = (p.get("director_note") or "").strip()[:100]
                line = f"  پلان {p['number']}: متن=«{nar}» → تصویر=«{frm}»"
                if note:
                    line += f" (نکته کارگردان: {note})"
                lines.append(line)
            ep_blocks.append("\n".join(lines))
        if ep_blocks:
            parts.append(
                "تاریخچه دکوپاژهای قبلی همین پروژه (از ریتم، زبان بصری و تصمیم‌های موفق آن‌ها یاد بگیر و رشد کن، اما هرگز صحنه یا ایده تکراری کپی نکن):\n"
                + "\n".join(ep_blocks)
            )

    reviews = db.q(
        "SELECT i.review, i.comment, p.mood, p.frame_text FROM images i "
        "JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.review IN ('approved','rejected') AND TRIM(COALESCE(i.comment,''))!='' "
        "ORDER BY i.id DESC LIMIT 10",
        (project_id,),
    )
    if reviews:
        rev_lines = []
        for r in reviews:
            tag = "تاییدشده (موفق)" if r["review"] == "approved" else "ردشده (اصلاح شود)"
            rev_lines.append(f"- [{tag}] بازخورد کاربر: {r['comment'].strip()[:180]}")
        parts.append("بازخوردهای واقعی کاربر روی تصاویر قبلی این پروژه:\n" + "\n".join(rev_lines))

    approved_imgs = memory.retrieve_relevant_approved_examples(
        project_id=project_id,
        query_text=query_text,
        limit=8,
    )
    if approved_imgs:
        ap_lines = []
        for a in approved_imgs:
            frm = (a.get("frame_text") or "").strip()[:140]
            pen = (a.get("prompt_en") or "").strip()[:160]
            mood = (a.get("mood") or "").strip()
            cmt = (a.get("comment") or "").strip()[:100]
            line = f"- پلان تاییدشده" + (f" ({mood})" if mood else "") + f": «{frm}»"
            if pen:
                line += f" | EN: {pen}"
            if cmt:
                line += f" | نکته کاربر: {cmt}"
            ap_lines.append(line)
        parts.append(
            "نمونه پلان‌ها و پرامپت‌های تاییدشده مرتبط با این قسمت (الگوی بصری موفق برای رشد کیفیت):\n"
            + "\n".join(ap_lines)
        )

    return "\n\n".join(parts)


def _extract_smart_response(text: str) -> tuple[list[dict], str]:
    """Parse smart directing output supporting both `{"analysis": ..., "plans": [...]}` and plain `[...]`."""
    candidates: list[str] = []
    for m in re.finditer(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", text, re.S):
        candidates.append(m.group(1))
    os_, oe = text.find("{"), text.rfind("}")
    if os_ != -1 and oe > os_:
        candidates.append(text[os_:oe + 1])
    s, e = text.find("["), text.rfind("]")
    if s != -1 and e > s:
        candidates.append(text[s:e + 1])

    for raw in candidates:
        cleaned = raw.lstrip("\ufeff").strip()
        cleaned = re.sub(r"[\u200b\u200d-\u200f\u202a-\u202e]", "", cleaned)
        for attempt in (
            cleaned,
            re.sub(r",\s*([}\]])", r"\1", cleaned),
            re.sub(r",\s*([}\]])", r"\1", cleaned.replace("“", '"').replace("”", '"')),
        ):
            try:
                data = json.loads(attempt)
            except Exception:
                continue
            if isinstance(data, dict):
                plans_raw = None
                for key in ("plans", "shots", "scenes", "items", "decoupage"):
                    if isinstance(data.get(key), list):
                        plans_raw = data[key]
                        break
                if plans_raw is not None:
                    analysis_val = data.get("analysis") or data.get("smart_analysis") or data.get("director_analysis") or ""
                    if isinstance(analysis_val, dict):
                        clean_obj = {
                            k: str(v).strip()
                            for k, v in analysis_val.items()
                            if str(v or "").strip()
                        }
                        analysis_str = json.dumps(clean_obj, ensure_ascii=False) if clean_obj else ""
                    else:
                        analysis_str = str(analysis_val or "").strip()
                    return plans_raw, analysis_str
            elif isinstance(data, list):
                return data, ""
    return [], ""


def _format_few_shot_samples(
    project_id: int,
    query_text: str,
    limit: int = 1,
    max_chars_total: int = 1800,
    decoupage_focus: bool = False,
) -> str:
    """Retrieve compact dynamic few-shot excerpts from enabled `episode_samples` with anti-copy guard."""
    from . import memory

    samples = memory.retrieve_relevant_episode_samples(project_id, query_text=query_text, limit=limit)
    if not samples:
        return ""
    header = (
        "الگوی ساختاری و ریتم از نمونه‌های نهایی این پروژه "
        "(هشدار ضدتکرار: به هیچ وجه صحنه‌ها، لوکیشن‌ها، جملات یا کاراکترهای این نمونه را کپی نکن؛ "
        "فقط از ریتم تقطیع، طنز تصویری و شیوه نگارش پلان الهام بگیر):"
    )
    per_sample = max(450, (max_chars_total - len(header) - 40) // max(1, len(samples)))
    blocks: list[str] = []
    for s in samples:
        title = (s.get("title") or "نمونه").strip()
        nar = (s.get("narration_text") or "").strip()
        dec = (s.get("decoupage_text") or "").strip()
        parts: list[str] = []
        if decoupage_focus:
            if nar:
                parts.append("نریشن: " + nar[: min(320, per_sample // 3)])
            if dec:
                parts.append("دکوپاژ:\n" + dec[: max(260, per_sample - 360)])
        else:
            if nar:
                parts.append("نریشن:\n" + nar[: min(550, per_sample // 2)])
            if dec:
                parts.append("دکوپاژ:\n" + dec[: max(300, per_sample - min(550, per_sample // 2) - 40)])
        if parts:
            blocks.append(f"--- {title} ---\n" + "\n".join(parts))
    if not blocks:
        return ""
    return (header + "\n" + "\n".join(blocks))[:max_chars_total]


def _format_approved_examples_compact(
    project_id: int,
    query_text: str,
    limit: int = 3,
    max_chars_total: int = 1100,
) -> str:
    """Compact approved visual examples for all directing styles (balanced/ironic/literal)."""
    from . import memory

    approved_imgs = memory.retrieve_relevant_approved_examples(
        project_id=project_id,
        query_text=query_text,
        limit=limit,
    )
    if not approved_imgs:
        return ""
    lines: list[str] = []
    for a in approved_imgs:
        frm = (a.get("frame_text") or "").strip()[:130]
        pen = (a.get("prompt_en") or "").strip()[:150]
        mood = (a.get("mood") or "").strip()
        if not (frm or pen):
            continue
        line = "- پلان تاییدشده" + (f" ({mood})" if mood else "") + (f": «{frm}»" if frm else "")
        if pen:
            line += f" | EN: {pen}"
        lines.append(line)
    if not lines:
        return ""
    out = (
        "نمونه پلان‌های تاییدشده مرتبط در این پروژه (الگوی زبان بصری موفق؛ بدون کپی صحنه):\n"
        + "\n".join(lines)
    )
    return out[:max_chars_total]


def build_auto_prompt(narration: str, limit: int, wps: float = 2.5, project_id: int = 1,
                      directing_style: str = "balanced", feedback: str = "",
                      exclude_episode_id: int | None = None,
                      characters: list[dict] | None = None) -> tuple[str, str]:
    style_key = directing_style or "balanced"
    style_guidance = DIRECTING_STYLES.get(style_key, DIRECTING_STYLES["balanced"])
    system = AUTO_SYSTEM.format(wps=wps, style_guidance=style_guidance)
    if style_key == "smart":
        system += (
            '\n\nقالب خروجی ویژه سبک هوشمند:\n'
            'به جای آرایه ساده، یک شیء JSON معتبر شامل کلید «analysis» (تحلیل کوتاه و دقیق هدف نویسنده و استراتژی اثرگذاری بر مخاطب) و کلید «plans» (آرایه پلان‌ها با همان کلیدهای بالا) برگردان:\n'
            '{"analysis":{"author_goal":"هدف اصلی نویسنده از متن","audience_impact":"چطور بهترین حس و پیام به مخاطب منتقل شود","visual_strategy":"استراتژی بصری و ریتم برگزیده","learned_from_history":"چه نکته‌ای از دکوپاژهای قبلی و بازخوردها اعمال و بهتر شد"},"plans":[{"shot":1,"start_sec":0,"end_sec":4,"narration_segment":"...","mood":"...","contrast":false,"director_note":"...","frame_1":"...","prompt_en":"..."}]}'
        )
    skill_notes = _skill_guidance_excerpt()
    if skill_notes:
        system += f"\n\nدستورالعمل‌های اسکیل دکوپاژ نصب‌شده:\n{skill_notes}"

    proj = db.get_project(project_id)
    playbook_enabled = True if not proj else bool(proj.get("style_playbook_enabled", True))
    playbook = ((proj or {}).get("style_playbook") or "").strip() if playbook_enabled else ""

    if playbook_enabled:
        if playbook:
            system += (
                "\n\nکتابچه سبک کارگردانی آموخته‌شده از نمونه‌های این پروژه:\n"
                f"{playbook[:5000]}\n"
                "(هشدار مهم ضدتکرار: به هیچ وجه صحنه‌ها، لوکیشن‌ها یا شوخی‌های تکراری قسمت‌های قبلی را کپی نکن؛ "
                "فقط از منطق کارگردانی، ریتم و زبان بصری بالا برای خلق صحنه‌های کاملاً جدید متناسب با نریشن فعلی استفاده کن.)"
            )
            few_shot = _format_few_shot_samples(project_id, query_text=narration, limit=1, max_chars_total=1800)
            if few_shot:
                system += f"\n\n{few_shot}"
        else:
            few_shot = _format_few_shot_samples(project_id, query_text=narration, limit=2, max_chars_total=3000)
            if few_shot:
                system += f"\n\n{few_shot}"

    if style_key == "smart":
        hist_ctx = _collect_project_history_context(project_id, exclude_episode_id=exclude_episode_id, query_text=narration)
        if hist_ctx:
            system += f"\n\n{hist_ctx[:5000]}"
    else:
        approved_ctx = _format_approved_examples_compact(project_id, query_text=narration, limit=3, max_chars_total=1100)
        if approved_ctx:
            system += f"\n\n{approved_ctx}"

    # Wire project/episode character library into Auto-Decoupage (only matched / episode-scoped characters)
    eff_chars = characters
    if eff_chars is None:
        eff_chars = [
            {**pa, "scope": "project"}
            for pa in db.q("SELECT * FROM project_assets WHERE project_id=? ORDER BY kind, id", (int(project_id),))
        ]
    if eff_chars:
        filtered_chars = _filter_chars_for_episode(eff_chars, [{"narration": narration}])
        char_lines = [
            _format_char_llm_line(ch)
            for ch in filtered_chars
            if (ch.get("name") or "").strip() or (ch.get("tag") or ch.get("english_tag") or "").strip()
        ]
        if char_lines:
            system += (
                "\n\nکاراکترها و آبجکت‌های ثابت این پروژه مرتبط با نریشن "
                "(در هر پلانی که حضور دارند، تگ @ آن‌ها را در frame_1 و prompt_en بیاور و ویژگی رفتاری/ظاهری‌شان را رعایت کن):\n"
                + "\n".join(char_lines)
            )

    rb = rules_block("decoupage", limit, project_id=project_id, query_text=narration)
    if rb:
        system += f"\n\nقوانین آموخته‌شده از بازخورد کاربر:\n{rb}"
    try:
        from .. import skill_loader as _sl
        from . import visual_qa as _vqa

        if _vqa.is_monochrome_ref_set(_sl.get_refs(project_id)):
            system += (
                "\n\nتوجه به سبک سیاه‌وسفید خطی پروژه: در «prompt_en» از هیچ کلمه رنگی یا محرک رنگ "
                "(red, blue, green, yellow, golden, brown, sepia, tan, warm, wood-colored, colorful) و از "
                "flat gray fill / pencil shading / 3D depth / cinematic lighting استفاده نکن؛ "
                "فقط از خطوط جوهری سیاه روی زمینه سفید خالص و هاشور کم و نامنظم استفاده کن."
            )
    except Exception:
        pass
    user_msg = f"نریشن:\n{narration.strip()}"
    if (feedback or "").strip():
        user_msg += f"\n\nاصلاحیه و نظر کاربر برای دکوپاژ مجدد (حتماً اعمال کن):\n{feedback.strip()}"
    return system, user_msg


_NUM_ITEM_RE = re.compile(r"^\s*(?:\(([0-9۰-۹٠-٩]+)\)|([0-9۰-۹٠-٩]+)\s*[-–—.)]|([•▪◦*]))\s*(.*)$")
_SHOT_ITEM_RE = re.compile(
    r"^\s*(?:همان\s+نمای\s+[^:\n]{1,30}|نمای\s+[^:：\n]{1,28}|اکستریم\s*(?:کلوز\s*آپ|لانگ\s*شات)|"
    r"مدیوم\s*(?:کلوز\s*آپ|لانگ\s*شات|شات)?|واید\s*شات|کلوز\s*آپ|لانگ\s*شات|"
    r"اور\s*شولدر|تو\s*شات|فول\s*شات|wide\s*shot|close[- ]?up|medium\s*shot)"
    r"(?:\s*[:：\-–]\s*|\s+).*$",
    re.I,
)


def split_decoupage_options(text: str) -> list[str]:
    """Split a plan's decoupage_text into selectable options (1-/2-/3-, (1), bullet, or multi-shot lines)."""
    raw = _norm(text or "").strip()
    if not raw:
        return []
    lines = [l.strip() for l in raw.replace("\r\n", "\n").split("\n") if l.strip()]
    if len(lines) < 2:
        return [raw]

    num_matches = [bool(_NUM_ITEM_RE.match(l)) for l in lines]
    if sum(num_matches) >= 2:
        items: list[str] = []
        for l in lines:
            m = _NUM_ITEM_RE.match(l)
            if m and (m.group(4) or "").strip():
                items.append(m.group(4).strip())
            elif items:
                items[-1] = f"{items[-1]}\n{l}".strip()
            else:
                items.append(l)
        items = [x for x in items if x]
        return items if len(items) >= 2 else [raw]

    shot_matches = [bool(_SHOT_ITEM_RE.match(l)) for l in lines]
    if sum(shot_matches) >= 2:
        items = []
        for l in lines:
            if _SHOT_ITEM_RE.match(l):
                items.append(l)
            elif items:
                items[-1] = f"{items[-1]}\n{l}".strip()
            else:
                items.append(l)
        items = [x for x in items if x]
        return items if len(items) >= 2 else [raw]

    return [raw]


def parse_selected_indices(raw: str | list | None, total: int) -> list[int]:
    """Parse selected 0-based decoupage indices; empty/None means all options selected."""
    if total <= 0:
        return []
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return list(range(total))
    vals: list | None = None
    if isinstance(raw, list):
        vals = raw
    else:
        try:
            parsed = json.loads(str(raw))
            if isinstance(parsed, list):
                vals = parsed
        except Exception:
            return list(range(total))
    if vals is None:
        return list(range(total))
    seen: set[int] = set()
    out: list[int] = []
    for v in vals:
        try:
            iv = int(v)
        except Exception:
            continue
        if 0 <= iv < total and iv not in seen:
            seen.add(iv)
            out.append(iv)
    return sorted(out)


_TRANSITION_NOTE_RE = re.compile(r"(?:ترانزیشن|فلاش\s*بک|فلاش\u200cبک|transition|flashback)", re.I)
_INLINE_PLAN_REF_RE = re.compile(r"((?:پلان|شات|plan|shot)\s*)([0-9۰-۹٠-٩]+)", re.I)


def expand_selected_decoupages(plans: list[dict]) -> list[dict]:
    """Expand multi-option decoupage plans into one plan per selected option.

    Also remaps inline `پلان N` / `شات N` cross-references after renumbering and avoids
    blindly duplicating transition/single-beat `video_note` lines across every sub-shot.
    """
    if not plans:
        return []
    expanded: list[dict] = []
    old_to_new: dict[int, list[int]] = {}
    for orig_idx, p in enumerate(plans, 1):
        old_num = int(p.get("number") or orig_idx)
        opts = split_decoupage_options(p.get("decoupage_text") or "")
        if len(opts) <= 1:
            new_num = len(expanded) + 1
            old_to_new.setdefault(old_num, []).append(new_num)
            expanded.append({**p, "selected_decoupages": ""})
            continue
        sel = parse_selected_indices(p.get("selected_decoupages"), len(opts))
        if len(sel) == 0:
            new_num = len(expanded) + 1
            old_to_new.setdefault(old_num, []).append(new_num)
            expanded.append({**p, "decoupage_text": "", "selected_decoupages": ""})
            continue
        k = len(sel)
        s_raw = p.get("start_sec")
        e_raw = p.get("end_sec")
        has_span = (s_raw is not None and e_raw is not None and float(e_raw) > float(s_raw))
        raw_vnote = (p.get("video_note") or "").strip()
        v_lines = [ln.strip() for ln in raw_vnote.replace("\r\n", "\n").splitlines() if ln.strip()]
        is_trans = bool(raw_vnote and _TRANSITION_NOTE_RE.search(raw_vnote))
        for j, idx in enumerate(sel):
            new_num = len(expanded) + 1
            old_to_new.setdefault(old_num, []).append(new_num)
            if k == 1 or not raw_vnote:
                sub_vnote = raw_vnote
            elif len(v_lines) == k:
                sub_vnote = v_lines[j]
            elif is_trans:
                sub_vnote = raw_vnote if j == k - 1 else ""
            else:
                sub_vnote = raw_vnote if j == 0 else ""
            item = {
                **p,
                "decoupage_text": opts[idx],
                "video_note": sub_vnote,
                "selected_decoupages": "",
            }
            if has_span and k > 1:
                gs, ge = float(s_raw), float(e_raw)
                item["start_sec"] = round(gs + (ge - gs) * j / k, 2)
                item["end_sec"] = round(ge if j == k - 1 else (gs + (ge - gs) * (j + 1) / k), 2)
            expanded.append(item)
    if len(expanded) != len(plans):
        for i, p in enumerate(expanded, 1):
            p["number"] = i
        # Remap inline cross-plan references (including sub-shot cues like "تصویر دوم پلان 2")
        _sub_ord_map = {"اول": 0, "یکم": 0, "دوم": 1, "سوم": 2, "چهارم": 3, "پنجم": 4}
        _sub_ref_re = re.compile(
            r"((?:تصویر|شات|نمای)\s*(اول|یکم|دوم|سوم|چهارم|پنجم|[1-5۱-۵])\s+(?:پلان|شات|plan|shot)\s*)([0-9۰-۹٠-٩]+)",
            re.I,
        )

        def _remap_sub_ref(m: re.Match) -> str:
            prefix, raw_sub, raw_n = m.group(1), m.group(2), m.group(3)
            try:
                old_n = int(raw_n.translate(_FA))
            except Exception:
                return m.group(0)
            targets = old_to_new.get(old_n)
            if not targets:
                return m.group(0)
            sub_idx = _sub_ord_map.get(raw_sub)
            if sub_idx is None:
                try:
                    sub_idx = max(0, int(raw_sub.translate(_FA)) - 1)
                except Exception:
                    sub_idx = 0
            picked = targets[min(sub_idx, len(targets) - 1)]
            return f"{prefix}{picked}" if picked != old_n else m.group(0)

        def _remap_ref(m: re.Match) -> str:
            prefix, raw_n = m.group(1), m.group(2)
            try:
                old_n = int(raw_n.translate(_FA))
            except Exception:
                return m.group(0)
            targets = old_to_new.get(old_n)
            if not targets or targets[0] == old_n:
                return m.group(0)
            return f"{prefix}{targets[0]}"

        for p in expanded:
            dec = p.get("decoupage_text") or ""
            if dec:
                _sub_repls: list[str] = []

                def _stash_sub_ref(m: re.Match) -> str:
                    _sub_repls.append(_remap_sub_ref(m))
                    return f"\x00SUBREF{len(_sub_repls) - 1}\x00"

                dec = _sub_ref_re.sub(_stash_sub_ref, dec)
                dec = _INLINE_PLAN_REF_RE.sub(_remap_ref, dec)
                for _i, _val in enumerate(_sub_repls):
                    dec = dec.replace(f"\x00SUBREF{_i}\x00", _val)
                p["decoupage_text"] = dec
    return expanded


def word_count(text: str) -> int:
    from . import persian_nlp

    return persian_nlp.count_persian_words(text or "")


def retime(plans: list[dict], total_sec: float | None = None, wps: float = 2.5,
           force: bool = False) -> list[dict]:
    """Assign contiguous start/end times proportional to each plan's narration words.
    Consecutive plans sharing the exact same narration are grouped and split evenly.
    Keeps given times unless force/total_sec is set or times are missing."""
    if not plans:
        return plans
    missing = any(p.get("start_sec") is None or p.get("end_sec") is None for p in plans)
    if not (force or total_sec or missing):
        return plans

    groups: list[list[int]] = []
    group_keys: list[str] = []
    for idx, p in enumerate(plans):
        key = _letters(p.get("narration", ""))
        if groups and key and key == group_keys[-1]:
            groups[-1].append(idx)
        else:
            groups.append([idx])
            group_keys.append(key)

    has_any_nar = any(p.get("narration") for p in plans)
    if has_any_nar:
        g_words = [max(word_count(plans[g[0]].get("narration", "")), 1) for g in groups]
    else:
        g_words = [
            max(sum(word_count(plans[i].get("decoupage_text") or plans[i].get("frame_text") or "") for i in g) // 4, 4)
            for g in groups
        ]

    total = float(total_sec) if total_sec else sum(g_words) / max(wps, 0.1)
    acc, t = 0, 0.0
    sw = sum(g_words)
    for g_idx, (grp, w) in enumerate(zip(groups, g_words)):
        acc += w
        g_end = round(total, 1) if g_idx == len(groups) - 1 else round(total * acc / sw, 1)
        g_start = round(t, 1)
        k = len(grp)
        for j, orig_i in enumerate(grp):
            s_t = round(g_start + (g_end - g_start) * j / k, 1)
            e_t = round(g_end if j == k - 1 else (g_start + (g_end - g_start) * (j + 1) / k), 1)
            plans[orig_i]["start_sec"], plans[orig_i]["end_sec"] = s_t, e_t
        t = g_end
    plans[-1]["end_sec"] = round(total, 1)
    return plans


def _letters(s: str) -> str:
    return re.sub(r"[\W_]+", "", _norm(s or ""))


def coverage_warning(narration: str, plans: list[dict]) -> str | None:
    import difflib
    a = _letters(narration)
    dedup_nars: list[str] = []
    last_key = ""
    for p in plans:
        n_txt = p.get("narration", "") or ""
        k = _letters(n_txt)
        if k and k == last_key:
            continue
        dedup_nars.append(n_txt)
        last_key = k
    b = _letters("".join(dedup_nars))
    if not a:
        return None
    if not b:
        return "متن نریشن به پلان‌ها نسبت داده نشده؛ بازه‌ی متن هر پلان را در ویرایشگر وارد کنید."
    ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    if ratio < 0.97:
        return f"تکه‌های متن پلان‌ها فقط {int(ratio * 100)}٪ با نریشن اصلی منطبق است؛ احتمالاً بخشی جاافتاده یا بازنویسی شده. لطفاً بازبینی کنید."
    return None


async def auto_decoupage(provider, narration: str, limit: int, wps: float = 2.5,
                         total_sec: float | None = None, project_id: int = 1,
                         directing_style: str = "balanced", feedback: str = "",
                         exclude_episode_id: int | None = None,
                         return_analysis: bool = False,
                         characters: list[dict] | None = None):
    system, user = build_auto_prompt(
        narration, limit, wps, project_id=project_id, directing_style=directing_style,
        feedback=feedback, exclude_episode_id=exclude_episode_id, characters=characters,
    )
    text = await provider.generate_text(system, user)
    plans: list[dict] = []
    smart_analysis = ""
    try:
        if (directing_style or "") == "smart":
            raw_list, smart_analysis = _extract_smart_response(text)
            plans = _from_json_list(raw_list)
        else:
            plans = _from_json_list(extract_json(text))
    except Exception:
        plans = []
    if not plans:
        repair_text = await provider.generate_text(
            "تو یک مبدل دقیق JSON هستی. خروجی فقط و فقط یک آرایه JSON معتبر از پلان‌ها باشد، بدون هیچ متن یا توضیح اضافه.",
            f"خروجی قبلی JSON معتبر نبود؛ آن را اصلاح کن و فقط آرایه JSON معتبر با کلیدهای shot, start_sec, end_sec, narration_segment, mood, contrast, director_note, frame_1, prompt_en برگردان:\n\n{text[:12000]}",
        )
        if (directing_style or "") == "smart":
            raw_list, rep_an = _extract_smart_response(repair_text)
            if rep_an and not smart_analysis:
                smart_analysis = rep_an
            plans = _from_json_list(raw_list)
        else:
            plans = _from_json_list(extract_json(repair_text))
    if not plans:
        raise ValueError("دکوپاژ خالی برگشت")
    plans = _renumber(plans)
    # Times always recomputed from words so they stay contiguous and match narration length.
    retime(plans, total_sec, wps, force=True)
    warn = coverage_warning(narration, plans)
    if return_analysis:
        return plans, warn, smart_analysis
    return plans, warn


PROMPT_GEN_SYSTEM = """تو کارگردان انیمیشن و متخصص تبدیل دکوپاژ به پرامپت تولید تصویر (توصیف صحنه / (موضوع)) هستی.
کاربر پلان‌های دکوپاژشده‌ی آماده را به تو می‌دهد. وظیفه تو این است که برای تک‌تک پلان‌ها (بدون حذف یا ادغام هیچ پلانی و با حفظ دقیق شماره پلان‌ها)، دو نسخه پرامپت دقیق بنویسی:
1. «prompt_fa»: توصیف کامل، تصویری و مستقل فارسی از صحنه (همان بخشی که جای `(موضوع)` در پرامپت ثابت پروژه می‌نشیند).
2. «prompt_en»: ترجمه و معادل دقیق، سینمایی و مصور انگلیسی همان صحنه که مستقیماً جای `(موضوع)` در مدل تصویرساز قرار می‌گیرد.

{style_guidance}

اصول مهم نوشتن «prompt_fa» و «prompt_en»:
- هر پلان باید کاملاً مستقل باشد: ظاهر کاراکترها، لباس، حالت چهره، ژست بدن، زاویه کادر (مثلاً close-up / wide shot)، کنش و اشیای محیط را شفاف بنویس. از ضمیرهای مبهم مثل «او» یا «همان قبلی» بدون معرفی مجدد پرهیز کن.
- وقتی برای یک پلان هم «متن نریشن» و هم «دکوپاژ مربوط به این بخش» داده شده، دکوپاژ دقیقاً نشان‌دهنده صحنه‌ی تصویری متناظر با همان تکه از نریشن است؛ پرامپت فارسی و انگلیسی را دقیقاً بر اساس دکوپاژ بساز و از نریشن همراه آن برای درک لحن، زیرمتن و پیوستگی روایی استفاده کن.
- وقتی چند پلان پیاپی با برچسب `(شات X از Y برای همین نریشن)` آمده‌اند، یعنی چند شات پشت‌سرهم برای همان تکه از نریشن هستند؛ برای هر شات یک فریم کاملاً مستقل، پیوسته و مطابق دکوپاژ همان شات بساز و از تکرار نما یا زاویه خودداری کن.
- اگر «دکوپاژ مربوط به این بخش» شامل چند پیشنهاد شماره‌دار (مثل 1-، 2-، 3-) باشد، آن‌ها گزینه‌ها/بیت‌های دکوپاژ برای همان بخش از نریشن هستند؛ شفاف‌ترین و قوی‌ترین یک فریم واحد را انتخاب یا ترکیب کن و فقط یک پرامپت تصویر منسجم (`prompt_fa` و `prompt_en`) بنویس (تصویر را چندتکه یا کمیک‌استریپ نکن مگر اینکه صراحتاً خواسته شده باشد).
- کلیات سبک گرافیکی، نورپردازی کلی یا کلمات کیفیت (مثل 8k, masterpiece, cartoon style) را ننویس چون در پرامپت ثابت پروژه وجود دارد؛ فقط محتوای صحنه («موضوع») را بنویس.
- اگر تضاد طنزآمیز یا کنایه بصری بین متن و تصویر مناسب‌تر است، مقدار «contrast» را true بگذار و صحنه متضاد را تصویرسازی کن و در «director_note» یک جمله خیلی کوتاه دلیلش را بنویس؛ در غیر این صورت «contrast» را false و «director_note» را خالی ("") بگذار.
- مقدار «prompt_fa» و «prompt_en» باید کاملاً هم‌معنی و منطبق با هم باشند.
- درک اصطلاحات و کنایه‌های فارسی: ضرب‌المثل‌ها و عبارت‌های محاوره‌ای (مثل «آدم کردن»، «له شده»، «ترکیده»، «تور کردن») را هرگز کلمه‌به‌کلمه ترجمه نکن؛ منظور تصویری و طنزآمیز آن‌ها را ترسیم کن.
- معادل‌سازی نماهای سینمایی فارسی (`واید شات`, `مدیوم کلوزآپ`, `اورشولدر`, `لانگ شات`) به اصطلاح دقیق انگلیسی کادربندی.
- اگر یک پلان به جزئیات پلان قبلی ارجاع می‌دهد (مثل «همان بچه پلان قبل»)، جزئیات ظاهر آن را داخل «prompt_en» همین پلان بازنویسی کن تا مستقل بماند.
- اگر متن حاوی مفاهیم حساس تاریخی/طنز (مثل بردگی، شلاق، سیلی، سلاح) است، با زبان کاریکاتور مطبوعاتی غیرخشن تصویرسازی کن تا توسط فیلترهای ایمنی رد نشود.
- حفظ دقیق متن فارسی روی تصویر: هر متن داخل ابر دیالوگ/فکر، تیتر کتاب، روزنامه یا تابلو که به فارسی در دکوپاژ آمده را **عیناً به فارسی داخل گیومه** در «prompt_en» نگه دار (مثلاً: `Persian speech bubble "آزادی میخوایم!"`) و هرگز آن را به انگلیسی ترجمه نکن؛ برچسب‌های کوتاه انگلیسی مثل USA یا CIA فقط وقتی در متن آمده باشند انگلیسی بمانند. اگر هیچ متنی در دکوپاژ نیست، هیچ ابر دیالوگ یا تابلویی اضافه نکن.

خروجی فقط و فقط یک آرایه JSON معتبر با این کلیدها (بدون هیچ توضیح اضافه):
[{{"shot":1,"mood":"...","contrast":false,"director_note":"","prompt_fa":"...","prompt_en":"..."}}]"""


def _filter_chars_for_episode(characters: list[dict], plans: list[dict] | None) -> list[dict]:
    """Filter character/object library for LLM prompt injection.

    - Episode-scoped assets are always kept (explicitly attached to this episode).
    - Series/project assets with `auto_match=0` are kept ONLY if explicitly `@mentioned`.
    - Series/project assets with `auto_match=1` are kept ONLY if matched in `plans`.
    - Never dumps unrelated project characters on zero-match episodes.
    """
    if not characters:
        return []
    if not plans:
        ep_only = [ch for ch in characters if str(ch.get("scope") or "episode").strip().lower() in ("", "episode")]
        return ep_only

    from . import queue as _queue

    raw_ep = " ".join(
        " ".join(
            str(p.get(k) or "")
            for k in ("narration", "decoupage_text", "frame_text", "prompt_en")
        )
        for p in plans
    )
    tokens_per_item = [_queue._collect_asset_tokens(ch) for ch in characters]
    explicit_hits_map, masked_ep_blob = _queue._resolve_explicit_mentions(tokens_per_item, raw_ep)

    ep_kept: list[dict] = []
    lib_scored: list[tuple[int, int, int, dict]] = []
    for idx, (ch, toks) in enumerate(zip(characters, tokens_per_item)):
        scope = str(ch.get("scope") or "episode").strip().lower()
        if scope in ("", "episode"):
            ep_kept.append(ch)
            continue

        auto_match = bool(int(ch.get("auto_match", 1) if ch.get("auto_match") is not None else 1))
        scope_rank = 0 if scope == "series" else 1
        exp_hits = explicit_hits_map.get(idx, 0)

        if not auto_match:
            if exp_hits > 0:
                lib_scored.append((scope_rank, -exp_hits, idx, ch))
            continue

        auto_hits = max((_queue._token_match_count(t, masked_ep_blob) for t in toks), default=0)
        hits = exp_hits + auto_hits
        if hits > 0:
            lib_scored.append((scope_rank, -hits, idx, ch))

    lib_scored.sort(key=lambda t: (t[0], t[1], t[2]))
    lib_kept = [item[3] for item in lib_scored[:12]]
    return ep_kept + lib_kept


def _format_char_llm_line(ch: dict) -> str:
    nm = (ch.get("name") or "").strip()
    tg = (ch.get("tag") or ch.get("english_tag") or "").strip().lstrip("@#")
    ds = (ch.get("description") or "").strip()
    al = (ch.get("aliases") or "").strip()
    prefix = "[آبجکت] " if ch.get("kind") == "object" else ""
    alias_note = f" | نام‌های دیگر: {al}" if al else ""
    return f"- {prefix}{nm} (@{tg}{alias_note})" + (f": {ds}" if ds else "")


def build_prompt_gen_prompt(
    plans: list[dict],
    limit: int,
    project_id: int = 1,
    directing_style: str = "balanced",
    feedback: str = "",
    exclude_episode_id: int | None = None,
    characters: list[dict] | None = None,
    visual_bible: str = "",
    series_context: str = "",
) -> tuple[str, str]:
    style_key = directing_style or "balanced"
    style_guidance = DIRECTING_STYLES.get(style_key, DIRECTING_STYLES["balanced"])
    system = PROMPT_GEN_SYSTEM.format(style_guidance=style_guidance)
    skill_notes = _skill_guidance_excerpt()
    if skill_notes:
        system += f"\n\nدستورالعمل‌های اسکیل دکوپاژ نصب‌شده:\n{skill_notes[:1500]}"
    if style_key == "smart":
        system += (
            '\n\nقالب خروجی ویژه سبک هوشمند:\n'
            'یک شیء JSON معتبر شامل «analysis» (هدف نویسنده، اثرگذاری بر مخاطب، استراتژی بصری، یادگیری از تاریخچه) و «plans» (آرایه پرامپت پلان‌ها) برگردان:\n'
            '{"analysis":{"author_goal":"...","audience_impact":"...","visual_strategy":"...","learned_from_history":"..."},"plans":[{"shot":1,"mood":"...","contrast":false,"director_note":"...","prompt_fa":"...","prompt_en":"..."}]}'
        )

    proj = db.get_project(project_id)
    playbook_enabled = True if not proj else bool(proj.get("style_playbook_enabled", True))
    playbook = ((proj or {}).get("style_playbook") or "").strip() if playbook_enabled else ""
    query_txt = " ".join(
        f"{p.get('narration') or ''} {p.get('decoupage_text') or ''} {p.get('frame_text') or ''} {p.get('prompt_en') or ''}"
        for p in plans[:25]
    )
    if playbook_enabled:
        if playbook:
            system += (
                "\n\nکتابچه سبک کارگردانی آموخته‌شده این پروژه (برای لحن و فضای بصری الهام بگیر، اما صحنه تکراری کپی نکن):\n"
                f"{playbook[:4500]}"
            )
        few_shot = _format_few_shot_samples(
            project_id,
            query_text=query_txt,
            limit=1,
            max_chars_total=1400,
            decoupage_focus=True,
        )
        if few_shot:
            system += f"\n\n{few_shot}"

    if (series_context or "").strip():
        system += (
            "\n\nزمینه داستانی مجموعه (برای پیوستگی همه قسمت‌ها):\n"
            f"{series_context.strip()[:1200]}"
        )

    if (visual_bible or "").strip():
        system += (
            "\n\nشناسنامه بصری این قسمت (Visual Bible — ثبات لباس، پالت رنگ، نورپردازی و لوکیشن را در تمام پلان‌ها حفظ کن):\n"
            f"{visual_bible.strip()[:2000]}"
        )

    if style_key == "smart":
        hist_ctx = _collect_project_history_context(
            project_id,
            exclude_episode_id=exclude_episode_id,
            query_text=query_txt,
        )
        if hist_ctx:
            system += f"\n\n{hist_ctx[:4500]}"
    else:
        approved_ctx = _format_approved_examples_compact(
            project_id,
            query_text=query_txt,
            limit=3,
            max_chars_total=1100,
        )
        if approved_ctx:
            system += f"\n\n{approved_ctx}"

    rb_all = rules_block_combined(("decoupage", "image"), limit, project_id=project_id, query_text=query_txt)
    if rb_all:
        system += "\n\nقوانین پروژه:\n" + rb_all

    if characters:
        filtered_chars = _filter_chars_for_episode(characters, plans)
        char_lines = [
            _format_char_llm_line(ch)
            for ch in filtered_chars
            if (ch.get("name") or "").strip() or (ch.get("tag") or ch.get("english_tag") or "").strip()
        ]
        if char_lines:
            system += (
                "\n\nکاراکترها و آبجکت‌های مشترک/خاص این قسمت (در صورت حضور هر مورد در دکوپاژ پلان، تگ @ آن را داخل پرامپت فارسی و انگلیسی حفظ کن):\n"
                + "\n".join(char_lines)
            )

    # Detect consecutive runs sharing identical non-empty narration
    run_meta: dict[int, tuple[int, int]] = {}
    i_run = 0
    while i_run < len(plans):
        nar_key = _letters(plans[i_run].get("narration") or "")
        j_run = i_run + 1
        while nar_key and j_run < len(plans) and _letters(plans[j_run].get("narration") or "") == nar_key:
            j_run += 1
        span = j_run - i_run
        if nar_key and span >= 2:
            for pos, idx_p in enumerate(range(i_run, j_run), 1):
                run_meta[idx_p] = (pos, span)
        i_run = j_run

    lines = []
    for i, p in enumerate(plans, 1):
        num = int(p.get("number") or i)
        nar = (p.get("narration") or "").strip()
        dec = (p.get("decoupage_text") or "").strip()
        meta = run_meta.get(i - 1)
        if nar and dec and meta:
            pos, total_shots = meta
            lines.append(
                f"پلان {num} (شات {pos} از {total_shots} برای همین نریشن):\n"
                f"متن نریشن: {nar}\n"
                f"دکوپاژ مربوط به این شات: {dec}"
            )
        elif nar and dec:
            lines.append(f"پلان {num}:\nمتن نریشن: {nar}\nدکوپاژ مربوط به این بخش: {dec}")
        elif dec:
            lines.append(f"دکوپاژ پلان {num}: {dec}")
        else:
            dec_txt = (nar or p.get("frame_text") or "").strip()
            lines.append(f"دکوپاژ پلان {num}: {dec_txt}")
    user_msg = "\n\n".join(lines)
    if (feedback or "").strip():
        user_msg += f"\n\nاصلاحیه و نظر کاربر (حتماً در پرامپت‌ها اعمال کن):\n{feedback.strip()}"
    try:
        from .. import skill_loader as _sl
        from . import visual_qa as _vqa

        if _vqa.is_monochrome_ref_set(_sl.get_refs(project_id)):
            system += (
                "\n\nتوجه به سبک سیاه‌وسفید خطی پروژه: در «prompt_en» از هیچ کلمه رنگی یا محرک رنگ "
                "(red, blue, green, yellow, golden, brown, sepia, tan, warm, wood-colored, colorful) و از "
                "flat gray fill / pencil shading / 3D depth / cinematic lighting استفاده نکن؛ "
                "فقط از خطوط جوهری سیاه روی زمینه سفید خالص و هاشور کم و نامنظم استفاده کن."
            )
    except Exception:
        pass
    return system, user_msg


async def generate_prompts_for_plans(
    provider,
    plans: list[dict],
    limit: int,
    project_id: int = 1,
    directing_style: str = "balanced",
    feedback: str = "",
    exclude_episode_id: int | None = None,
    return_analysis: bool = False,
    characters: list[dict] | None = None,
    visual_bible: str = "",
    run_critic: bool = False,
    series_context: str = "",
):
    """Generate prompt_fa (frame_text) and prompt_en for Stage-1 decoupage plans."""
    if not plans:
        raise ValueError("هیچ پلانی برای تولید پرامپت وجود ندارد")

    system, user = build_prompt_gen_prompt(
        plans, limit, project_id=project_id, directing_style=directing_style,
        feedback=feedback, exclude_episode_id=exclude_episode_id,
        characters=characters, visual_bible=visual_bible,
        series_context=series_context,
    )
    text = await provider.generate_text(system, user)
    parsed: list[dict] = []
    smart_analysis = ""
    try:
        if (directing_style or "") == "smart":
            raw_list, smart_analysis = _extract_smart_response(text)
            if isinstance(raw_list, list):
                parsed = [x for x in raw_list if isinstance(x, dict)]
        else:
            raw_list = extract_json(text)
            if isinstance(raw_list, list):
                parsed = [x for x in raw_list if isinstance(x, dict)]
    except Exception:
        parsed = []

    if not parsed:
        repair_text = await provider.generate_text(
            "تو یک مبدل دقیق JSON هستی. خروجی فقط و فقط یک آرایه JSON معتبر از پرامپت پلان‌ها باشد.",
            f"خروجی قبلی JSON معتبر نبود؛ آن را اصلاح کن و فقط آرایه JSON معتبر با کلیدهای shot, mood, contrast, director_note, prompt_fa, prompt_en برگردان:\n\n{text[:12000]}",
        )
        if (directing_style or "") == "smart":
            raw_list, rep_an = _extract_smart_response(repair_text)
            if rep_an and not smart_analysis:
                smart_analysis = rep_an
            if isinstance(raw_list, list):
                parsed = [x for x in raw_list if isinstance(x, dict)]
        else:
            raw_list = extract_json(repair_text)
            if isinstance(raw_list, list):
                parsed = [x for x in raw_list if isinstance(x, dict)]

    if not parsed:
        raise ValueError("پرامپت پلان‌ها از مدل دریافت نشد")

    by_num: dict[int, dict] = {}
    for idx, it in enumerate(parsed, 1):
        shot_n = int(it.get("shot") or it.get("shot_number") or it.get("plan") or idx)
        by_num[shot_n] = it

    merged: list[dict] = []
    for idx, orig in enumerate(plans):
        num = int(orig.get("number") or (idx + 1))
        it = by_num.get(num) or (parsed[idx] if idx < len(parsed) else {})
        p_fa = str(it.get("prompt_fa") or it.get("frame_1") or it.get("frame") or orig.get("frame_text") or "").strip()
        p_en = str(it.get("prompt_en") or it.get("english_prompt") or it.get("frame_1_en") or orig.get("prompt_en") or "").strip()
        if not p_fa and p_en:
            p_fa = (orig.get("narration") or "").strip()
        merged.append({
            "number": num,
            "start_sec": orig.get("start_sec"),
            "end_sec": orig.get("end_sec"),
            "narration": (orig.get("narration") or ("" if orig.get("decoupage_text") else (orig.get("frame_text") or ""))).strip(),
            "decoupage_text": (orig.get("decoupage_text") or "").strip(),
            "video_note": (orig.get("video_note") or "").strip(),
            "selected_decoupages": "",
            "mood": str(it.get("mood") or orig.get("mood") or "").strip(),
            "contrast": bool(it.get("contrast") or it.get("is_contrast")),
            "is_contrast": 1 if (it.get("contrast") or it.get("is_contrast")) else 0,
            "director_note": str(it.get("director_note") or orig.get("director_note") or "").strip(),
            "frame_text": p_fa,
            "prompt_en": p_en,
        })
    if run_critic and len(merged) >= 2:
        try:
            merged = await critique_and_refine_prompts(
                provider,
                merged,
                visual_bible=visual_bible,
                characters=characters,
                series_context=series_context,
                project_id=project_id,
            )
        except Exception:
            pass
    if return_analysis:
        return merged, smart_analysis
    return merged


VISUAL_BIBLE_SYSTEM = """تو طراح تولید و کارگردان هنری ارشد انیمیشن هستی. بر اساس دکوپاژ و کاراکترهای این قسمت، یک «شناسنامه بصری قسمت» (Visual Bible) فشرده، عملیاتی و یکپارچه بنویس تا در تمام پلان‌ها پیوستگی کامل حفظ شود.
مواردی که باید به شکل بولت‌پوینت کوتاه و روشن مشخص شوند (حداکثر ۲۲۰ کلمه، بدون مقدمه):
- ظاهر و لباس ثابت کاراکترهای اصلی (با اشاره به تگ @ آن‌ها اگر وجود دارد)
- پالت رنگ غالب و کنتراست بصری
- فضای نورپردازی و اتمسفر اصلی
- لوکیشن‌ها و اکسسوارهای تکرارشونده
- زبان دوربین و کادربندی پیشنهادی"""


async def extract_episode_visual_bible(
    provider,
    plans: list[dict],
    characters: list[dict] | None = None,
    project_id: int = 1,
    series_context: str = "",
) -> str:
    """Extract a concise visual continuity bible for an episode."""
    if not plans:
        return ""
    proj = db.get_project(project_id)
    parts: list[str] = []
    if (series_context or "").strip():
        parts.append("زمینه داستانی مجموعه:\n" + series_context.strip()[:1200])
    if proj and (proj.get("style_playbook") or "").strip() and proj.get("style_playbook_enabled", True):
        parts.append("سبک پروژه:\n" + proj["style_playbook"].strip()[:1200])
    if characters:
        filtered_chars = _filter_chars_for_episode(characters, plans)
        c_lines = [_format_char_llm_line(ch) for ch in filtered_chars]
        parts.append("کاراکترها و آبجکت‌های قسمت/مجموعه:\n" + "\n".join(c_lines))
    parts.append("دکوپاژ پلان‌های قسمت:\n" + "\n".join(
        f"پلان {p.get('number') or i}: "
        + (
            f"نریشن: {(p.get('narration') or '').strip()[:120]} | دکوپاژ: {(p.get('decoupage_text') or '').strip()[:140]}"
            if (p.get("narration") or "").strip() and (p.get("decoupage_text") or "").strip()
            else (p.get("decoupage_text") or p.get("narration") or p.get("frame_text") or "").strip()[:160]
        )
        + (f" | ویدیو: {(p.get('video_note') or '').strip()[:100]}" if (p.get("video_note") or "").strip() else "")
        for i, p in enumerate(plans[:30], 1)
    ))
    sys_msg = VISUAL_BIBLE_SYSTEM
    try:
        from .. import skill_loader as _sl
        from . import visual_qa as _vqa

        if _vqa.is_monochrome_ref_set(_sl.get_refs(project_id)):
            sys_msg += (
                "\n\nقید اجباری سبک پروژه: رفرنس‌های این پروژه کاملاً سیاه‌وسفید (خطی تک‌رنگ) هستند؛ "
                "هیچ رنگ یا پالت رنگی (مثل قرمز، آبی، طلایی یا خاکی) پیشنهاد نده و فقط بر کنتراست سیاه‌وسفید و ضخامت خطوط تأکید کن."
            )
    except Exception:
        pass
    try:
        out = (await provider.generate_text(sys_msg, "\n\n".join(parts))).strip()
        return out[:2500]
    except Exception:
        return ""


DIRECTOR_CRITIC_SYSTEM = """تو ناظر کیفی و کارگردان منتقد (Director Critic) هستی.
لیست پرامپت‌های فعلی پلان‌ها را بررسی و فقط نقاط ضعف را اصلاح کن:
1) از تکرار پشت‌سرهم یک نوع نما/زاویه دوربین (مثلاً سه Medium Shot پشت‌سرهم) جلوگیری کن و تنوع بصری (Close-up / Wide / Low-angle / Over-the-shoulder) بساز.
2) ثبات لباس، پالت رنگ و نورپردازی را مطابق شناسنامه بصری قسمت (Visual Bible) حفظ کن.
3) تگ‌های @کاراکترهای موجود در پلان‌ها را هرگز حذف نکن.
4) خروجی فقط یک آرایه JSON معتبر با کلیدهای shot, mood, contrast, director_note, prompt_fa, prompt_en باشد."""


async def critique_and_refine_prompts(
    provider,
    plans: list[dict],
    visual_bible: str = "",
    characters: list[dict] | None = None,
    series_context: str = "",
    project_id: int = 1,
) -> list[dict]:
    """Second-pass critic that improves camera variety, character tags, fidelity to Persian script, and visual continuity."""
    if not plans:
        return plans
    system = DIRECTOR_CRITIC_SYSTEM
    try:
        from .. import skill_loader as _sl
        from . import visual_qa as _vqa

        if _vqa.is_monochrome_ref_set(_sl.get_refs(project_id)):
            system += "\n5) رفرنس‌های پروژه سیاه‌وسفید هستند؛ هیچ کلمه رنگی در prompt_en باقی نگذار."
    except Exception:
        pass
    if (series_context or "").strip():
        system += (
            "\n\nزمینه داستانی مجموعه (برای پیوستگی همه قسمت‌ها):\n"
            f"{series_context.strip()[:1200]}"
        )
    user_parts: list[str] = []
    if (visual_bible or "").strip():
        user_parts.append(f"شناسنامه بصری قسمت:\n{visual_bible.strip()[:1800]}")
    if characters:
        tags = ", ".join(
            f"@{(ch.get('tag') or ch.get('english_tag') or '').lstrip('@#')}"
            for ch in characters
            if (ch.get("tag") or ch.get("english_tag"))
        )
        if tags:
            user_parts.append(f"تگ کاراکترهای مهم: {tags}")
    lines = []
    for p in plans:
        src_parts = []
        if (p.get("narration") or "").strip():
            src_parts.append(f"nar={(p.get('narration') or '').strip()[:120]}")
        if (p.get("decoupage_text") or "").strip():
            src_parts.append(f"dec={(p.get('decoupage_text') or '').strip()[:140]}")
        if (p.get("video_note") or "").strip():
            src_parts.append(f"vid={(p.get('video_note') or '').strip()[:90]}")
        src_txt = (" | " + " | ".join(src_parts)) if src_parts else ""
        lines.append(
            f"پلان {p['number']}{src_txt} | mood={p.get('mood', '')} | fa={p.get('frame_text', '')} | en={p.get('prompt_en', '')}"
        )
    user_parts.append("پرامپت‌های فعلی برای بازبینی:\n" + "\n".join(lines))

    raw = await provider.generate_text(system, "\n\n".join(user_parts))
    parsed = extract_json(raw)
    if not isinstance(parsed, list) or not parsed:
        return plans
    by_num = {}
    for idx, it in enumerate(parsed, 1):
        if isinstance(it, dict):
            shot_n = int(it.get("shot") or it.get("shot_number") or it.get("plan") or idx)
            by_num[shot_n] = it
    refined = []
    for idx, orig in enumerate(plans):
        num = int(orig.get("number") or (idx + 1))
        it = by_num.get(num)
        if not it:
            refined.append(orig)
            continue
        if "contrast" in it:
            contrast_val = bool(it.get("contrast"))
        elif "is_contrast" in it:
            contrast_val = bool(it.get("is_contrast"))
        else:
            contrast_val = bool(orig.get("contrast") or orig.get("is_contrast"))
        refined.append({
            **orig,
            "mood": str(it.get("mood") or orig.get("mood") or "").strip(),
            "contrast": contrast_val,
            "is_contrast": 1 if contrast_val else 0,
            "director_note": str(it.get("director_note") or orig.get("director_note") or "").strip(),
            "frame_text": str(it.get("prompt_fa") or orig.get("frame_text") or "").strip(),
            "prompt_en": str(it.get("prompt_en") or orig.get("prompt_en") or "").strip(),
        })
    return refined


EVOLVE_PLAYBOOK_SYSTEM = """تو کارگردان ارشد پروژه هستی. مأموریت تو «تکامل کتابچه سبک کارگردانی» (Style Playbook) بر اساس دکوپاژ جدید یا ویرایش‌های دستی کاربر است.
اصول مهم:
- نکات موفق قبلی کتابچه را حفظ کن و سلیقه و اصلاحات تازه کاربر را به شکل اصول کلی و انتزاعی به آن اضافه کن.
- هیچ صحنه، دیالوگ یا لوکیشن خاص یک قسمت را کپی نکن؛ فقط منطق کارگردانی، ریتم، لحن و زبان بصری را رشد بده.
- خروجی فقط متن تمیز و بولت‌پوینتی کتابچه سبک فارسی (حداکثر ۵۰۰ کلمه) باشد، بدون مقدمه یا توضیح اضافه."""


async def evolve_project_playbook(provider, project_id: int, episode_id: int, trigger: str = "decoupage") -> str | None:
    """Automatically grow/refine `projects.style_playbook` after smart decoupage or user edits if enabled."""
    proj = db.get_project(project_id)
    if not proj or not proj.get("style_auto_grow", True):
        return None
    ep = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
    if not ep:
        return None
    plans = db.q("SELECT number, narration, decoupage_text, mood, director_note, frame_text FROM plans WHERE episode_id=? ORDER BY number, id LIMIT 15", (episode_id,))
    if not plans:
        return None

    existing_pb = (proj.get("style_playbook") or "").strip()
    parts: list[str] = []
    if existing_pb:
        parts.append(f"کتابچه سبک فعلی پروژه:\n{existing_pb[:4000]}")
    else:
        parts.append("این پروژه هنوز کتابچه سبک ندارد؛ اولین نسخه پخته را بر اساس قسمت زیر بساز.")
    if (ep.get("smart_analysis") or "").strip():
        parts.append(f"تحلیل هوشمند کارگردانی این قسمت:\n{ep['smart_analysis'][:1500]}")

    trigger_label = (
        "ویرایش دستی کاربر روی دکوپاژ (سلیقه نهایی کاربر را با دقت یاد بگیر)"
        if trigger == "user_edit"
        else "تایید تصویر توسط کاربر (الگوی بصری و پرامپت موفق را در کتابچه سبک تقویت کن)"
        if trigger == "image_approved"
        else "رد تصویر توسط کاربر (نکات اصلاحی را به شکل اصول جلوگیری از خطا ثبت کن)"
        if trigger == "image_rejected"
        else "دکوپاژ هوشمند جدید"
    )
    plan_lines = [f"منبع رشد: {trigger_label} — قسمت «{ep['name']}»:"]
    for p in plans:
        nar = (p.get("narration") or "").strip()[:140]
        dec = (p.get("decoupage_text") or "").strip()[:140]
        frm = (p.get("frame_text") or "").strip()[:180]
        note = (p.get("director_note") or "").strip()[:100]
        src_part = f"نریشن: «{nar}» | دکوپاژ: «{dec}»" if (nar and dec) else f"«{dec or nar}»"
        plan_lines.append(f"- پلان {p['number']}: {src_part} → «{frm}»" + (f" ({note})" if note else ""))
    parts.append("\n".join(plan_lines))

    if trigger in ("image_approved", "image_rejected"):
        review_kind = "approved" if trigger == "image_approved" else "rejected"
        rev_rows = db.q(
            "SELECT i.comment, p.number, p.mood, p.frame_text, p.prompt_en "
            "FROM images i JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id "
            "WHERE e.project_id=? AND i.review=? ORDER BY i.id DESC LIMIT 6",
            (project_id, review_kind),
        )
        if rev_rows:
            label_fa = "تاییدشده" if review_kind == "approved" else "ردشده"
            r_lines = [f"تصاویر {label_fa} اخیر کاربر در این پروژه:"]
            for rr in rev_rows:
                r_lines.append(
                    f"- پلان {rr['number']}: «{(rr.get('frame_text') or '')[:140]}»"
                    + (f" | EN: {(rr.get('prompt_en') or '')[:140]}" if rr.get("prompt_en") else "")
                    + (f" | نظر کاربر: {(rr.get('comment') or '').strip()[:120]}" if (rr.get("comment") or "").strip() else "")
                )
            parts.append("\n".join(r_lines))

    updated_pb = (await provider.generate_text(EVOLVE_PLAYBOOK_SYSTEM, "\n\n".join(parts))).strip()
    if not updated_pb:
        return None
    db.ex(
        "UPDATE projects SET style_playbook=?, style_playbook_updated_at=? WHERE id=?",
        (updated_pb[:6000], db.now(), project_id),
    )
    return updated_pb


# ---- Word (.docx) extraction & smart text cleanup --------------------------

_META_LINE_RE = re.compile(
    r"^\s*(?:عنوان|نام قسمت|قسمت|تاریخ|نویسنده|تدوینگر|توضیحات|یادداشت|منبع|منابع|لینک|تگ|title|episode|date|author|note|notes|source)\s*[:：\-]",
    re.IGNORECASE,
)
_DIVIDER_RE = re.compile(r"^[\s\-_=*~•·.]{3,}$")
_URL_ONLY_RE = re.compile(r"^\s*https?://\S+\s*$", re.IGNORECASE)
_HASHTAG_ONLY_RE = re.compile(r"^\s*(?:#[^\s#]+\s*)+$")


def extract_docx_text(raw_bytes: bytes) -> str:
    """Extract paragraph and table text from a .docx file using Python stdlib only."""
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    if not raw_bytes:
        raise ValueError("فایل ورد خالی است.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("فایل انتخاب‌شده یک سند معتبر Word (.docx) نیست.")
            xml_data = zf.read("word/document.xml")
    except zipfile.BadZipFile:
        raise ValueError("فایل انتخاب‌شده یک سند معتبر Word (.docx) نیست (فایل‌های قدیمی .doc پشتیبانی نمی‌شوند).")

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    w_ns = f"{{{ns['w']}}}"
    root = ET.fromstring(xml_data)
    body = root.find("w:body", ns)
    if body is None:
        return ""

    def _para_text(p_el: ET.Element) -> str:
        parts = []
        for el in p_el.iter():
            if el.tag == f"{w_ns}t" and el.text:
                parts.append(el.text)
            elif el.tag == f"{w_ns}tab":
                parts.append(" ")
            elif el.tag == f"{w_ns}br":
                parts.append("\n")
        return "".join(parts).strip()

    list_counter: dict[str, int] = {}
    lines: list[str] = []
    for child in body:
        if child.tag == f"{w_ns}p":
            txt = _para_text(child)
            if txt:
                # Reset per-list counter whenever a new plan or standalone field heading begins
                if HEAD_RE.match(txt) or STANDALONE_FIELD_RE.match(txt):
                    list_counter.clear()
                num_pr = child.find(f"{w_ns}pPr/{w_ns}numPr")
                if num_pr is not None and not re.match(r"^\s*(?:[0-9۰-۹٠-٩]+[-–—.)]|پلان|شات)", txt):
                    nid_el = num_pr.find(f"{w_ns}numId")
                    nid = nid_el.get(f"{w_ns}val", "0") if nid_el is not None else "0"
                    list_counter[nid] = list_counter.get(nid, 0) + 1
                    txt = f"{list_counter[nid]}- {txt}"
                lines.append(txt)
        elif child.tag == f"{w_ns}tbl":
            rows: list[list[str]] = []
            for tr in child.findall("w:tr", ns):
                cells = [
                    "\n".join(t for t in (_para_text(p) for p in tc.findall("w:p", ns)) if t).strip()
                    for tc in tr.findall("w:tc", ns)
                ]
                if any(cells):
                    rows.append(cells)
            if not rows:
                continue
            hdr_cols: dict[str, int] = {}
            for ci, raw_h in enumerate(rows[0]):
                h = re.sub(r"\s+", " ", _norm(raw_h).strip().lower())
                if any(k in h for k in ("نریشن", "گوینده", "متن", "narration", "script")):
                    hdr_cols.setdefault("narration", ci)
                elif any(k in h for k in ("ویدیو", "ویدئو", "حرکت", "انیمیشن", "video", "motion")):
                    hdr_cols.setdefault("video", ci)
                elif any(k in h for k in ("شرح تصویر", "توصیف تصویر", "دکوپاژ", "صحنه", "تصویر", "decoupage", "scene", "visual")):
                    hdr_cols.setdefault("decoupage", ci)
                elif any(k in h for k in ("سایز", "زاویه")):
                    hdr_cols.setdefault("size", ci)
                elif any(k in h for k in ("شماره", "ردیف", "پلان", "شات", "نما", "plan", "shot")) or h == "#":
                    hdr_cols.setdefault("number", ci)
            if "narration" in hdr_cols and "decoupage" in hdr_cols and len(rows) >= 2:
                seq_num = 1
                for rcells in rows[1:]:
                    ni = hdr_cols.get("number")
                    raw_n = rcells[ni].strip() if (ni is not None and ni < len(rcells)) else ""
                    m_n = re.search(r"\d+", raw_n.translate(_FA))
                    pnum = int(m_n.group(0)) if m_n else seq_num
                    seq_num = pnum + 1
                    nar_c = rcells[hdr_cols["narration"]].strip() if hdr_cols["narration"] < len(rcells) else ""
                    dec_c = rcells[hdr_cols["decoupage"]].strip() if hdr_cols["decoupage"] < len(rcells) else ""
                    vid_c = (
                        rcells[hdr_cols["video"]].strip()
                        if ("video" in hdr_cols and hdr_cols["video"] < len(rcells))
                        else ""
                    )
                    if not (nar_c or dec_c or vid_c):
                        continue
                    lines.append(f"پلان {pnum}:")
                    if nar_c:
                        lines.append(f"نریشن: {nar_c}")
                    if dec_c:
                        lines.append(f"دکوپاژ: {dec_c}")
                    if vid_c:
                        lines.append(f"ویدیو: {vid_c}")
            elif "decoupage" in hdr_cols and ("video" in hdr_cols or "size" in hdr_cols) and len(rows) >= 2:
                # 4-column Pro shot tables where narration sits in a paragraph above the table
                dec_parts: list[str] = []
                vid_parts: list[str] = []
                for idx_r, rcells in enumerate(rows[1:], 1):
                    sz_c = rcells[hdr_cols["size"]].strip() if ("size" in hdr_cols and hdr_cols["size"] < len(rcells)) else ""
                    dc_c = rcells[hdr_cols["decoupage"]].strip() if hdr_cols["decoupage"] < len(rcells) else ""
                    vd_c = rcells[hdr_cols["video"]].strip() if ("video" in hdr_cols and hdr_cols["video"] < len(rcells)) else ""
                    if dc_c or sz_c:
                        shot_txt = f"{sz_c}: {dc_c}" if (sz_c and dc_c) else (dc_c or sz_c)
                        dec_parts.append(f"{idx_r}- {shot_txt}")
                    if vd_c:
                        vid_parts.append(vd_c)
                if dec_parts:
                    lines.append("دکوپاژ:\n" + "\n".join(dec_parts))
                if vid_parts:
                    lines.append("ویدیو:\n" + "\n".join(vid_parts))
            else:
                for rcells in rows:
                    non_empty = [c for c in rcells if c]
                    if non_empty:
                        lines.append(" — ".join(non_empty))
    return "\n".join(lines).strip()


def clean_raw_text_offline(text: str) -> str:
    """Fallback heuristic cleanup that removes obvious non-script noise while preserving @tags."""
    t = _norm(text)
    if not t.strip():
        return ""
    kept: list[str] = []
    for raw in t.split("\n"):
        s = raw.strip()
        if not s:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        if _DIVIDER_RE.match(s) or _URL_ONLY_RE.match(s) or _HASHTAG_ONLY_RE.match(s):
            continue
        if _META_LINE_RE.match(s) and "@" not in s:
            continue
        kept.append(s)
    while kept and kept[-1] == "":
        kept.pop()
    return "\n".join(kept).strip()


TEXT_CLEAN_SYSTEM = """تو یک ویراستار دقیق اسکریپت انیمیشن هستی.
وظیفه: فقط نوشته‌های اضافی غیرمرتبط با متن اصلی (مثل تیتر فایل/قسمت، تاریخ، نام نویسنده، یادداشت‌های تدوینگر، توضیحات مقدماتی/پایانی، جداکننده‌ها، لینک‌ها، هشتگ‌ها، شماره صفحه، پیام‌های چت مثل «سلام این متن جدیده») را حذف کن.

قوانین اکید:
1. متن اصلی نریشن یا دکوپاژ را عیناً و کلمه‌به‌کلمه حفظ کن (هیچ جمله‌ای را بازنویسی، خلاصه یا ترجمه نکن).
2. تمام تگ‌های کاراکتر با @ (مثل @hero یا @قهرمان) را بدون تغییر نگه دار.
3. اگر در نوع «دکوپاژ آماده»، متن ورودی هم شامل «نریشن» (گفتار گوینده) و هم شامل «دکوپاژ / تصویر / توصیف صحنه» (چه با برچسب و چه بدون برچسب) بود، هر بخش متناظر را دقیقاً با این ساختار جفت کن تا مشخص باشد کدام دکوپاژ مربوط به کدام بخش از نریشن است:
پلان 1:
نریشن: <عین متن نریشن این بخش>
دکوپاژ: <عین دکوپاژ/پیشنهادهای شماره‌دار 1-، 2-، 3- مربوط به همین بخش>
   اگر یادداشت «ویدیو» یا حرکت هم وجود داشت، آن را جداگانه زیر برچسب «ویدیو:» همان پلان بنویس و با «نریشن:» یا «دکوپاژ:» قاطی نکن.
   اما اگر متن فقط نریشن است یا فقط دکوپاژ است، بخش دیگر را از خودت اختراع نکن و فقط همان خطوط اصلی را پاک‌سازی و شماره‌گذاری (در صورت وجود) حفظ کن.
4. اگر شماره‌گذاری پلان‌ها (مثل «پلان ۱:» یا «1.») وجود دارد، ساختار و ترتیب آن‌ها را دقیقاً حفظ کن.
5. فقط متن پاک‌سازی‌شده نهایی را برگردان — بدون هیچ توضیح، مقدمه یا ``` markdown."""


async def clean_raw_text_with_llm(provider, text: str, mode: str = "direct") -> str:
    """Use LLM to strip non-script headers/notes while keeping script text & @tags verbatim."""
    raw = (text or "").strip()
    if not raw:
        return ""
    mode_hint = "دکوپاژ آماده" if mode == "direct" else "نریشن خام فارسی"
    user = f"نوع متن: {mode_hint}\n\nمتن ورودی:\n{raw}"
    out = (await provider.generate_text(TEXT_CLEAN_SYSTEM, user)).strip()
    # Strip outer markdown code fences if the model wrapped the output
    if out.startswith("```"):
        out = re.sub(r"^```[^\n]*\n?", "", out)
        out = re.sub(r"\n?```\s*$", "", out).strip()
    return out if out else clean_raw_text_offline(raw)


# ---- Separation of paired Narration vs Decoupage per plan ------------------

SPLIT_NARRATION_DECOUPAGE_SYSTEM = """تو یک دستیار تقطیع دقیق اسکریپت انیمیشن هستی.
برای هر پلان، متن ممکن است ترکیبی از «متن نریشن» (آنچه گوینده می‌خواند)، «دکوپاژ پلان» (توصیف بصری، زاویه دوربین، پیشنهادهای شماره‌دار 1-/2-/3- مربوط به همان تکه از نریشن) و اختیاری «یادداشت ویدیو/حرکت» باشد.

قوانین اکید:
1. هرگز هیچ کلمه‌ای را از خودت اختراع، خلاصه یا بازنویسی نکن؛ متن اصلی را دقیقاً به بخش‌های «narration»، «decoupage_text» و در صورت وجود «video_note» تفکیک کن.
2. تمام تگ‌های کاراکتر با @ (مثل @hero یا @قهرمان) را بدون هیچ تغییری در بخش مربوط به خودشان (معمولاً decoupage_text) نگه دار.
3. پیشنهادهای شماره‌دار 1-، 2-، 3- را با هم در «decoupage_text» همان پلان حفظ کن.
4. اگر پلانی فقط نریشن دارد، «decoupage_text» را خالی ("") بگذار. اگر یادداشت ویدیو ندارد، «video_note» را خالی ("") بگذار.
5. شماره و تعداد پلان‌ها را دقیقاً حفظ کن و هیچ پلانی را حذف یا ادغام نکن.

خروجی فقط و فقط یک آرایه JSON معتبر با کلیدهای shot, narration, decoupage_text, video_note (بدون هیچ توضیح اضافه):
[{"shot":1,"narration":"...","decoupage_text":"...","video_note":""}]"""


def _split_flattened_blob(text: str) -> tuple[str, str, str] | None:
    """Split flattened single-line text like 'نریشن ... تصویر ... ویدیو ...'."""
    t = _norm(text or "").strip()
    if not t:
        return None
    # Strip optional leading 'نریشن' / 'نریشن:' marker
    m_head = re.match(r"^(?:نریشن|متن\s*نریشن|متن\s*کامل)\s*[:：]?\s+(.*)$", t, re.S)
    had_nar_head = bool(m_head)
    body = m_head.group(1).strip() if m_head else t

    # Extract trailing video section if present (match last standalone marker)
    vnote = ""
    v_matches = list(re.finditer(r"(?:\s+|^)(?:ویدیو|ویدئو)\s*[:：]?\s+", body))
    if v_matches:
        vm = v_matches[-1]
        if vm.start() > 0:
            vnote = body[vm.end():].strip()
            body = body[:vm.start()].strip()

    # Split narration vs visual decoupage on explicit marker
    d_match = re.search(r"(?:\s+|^)(?:تصاویر|تصویر|دکوپاژ)\s*[:：]?\s+", body)
    if d_match and (had_nar_head or vnote):
        nar_part = body[:d_match.start()].strip()
        dec_part = body[d_match.end():].strip()
        if nar_part or dec_part or vnote:
            return nar_part, dec_part, vnote
    if had_nar_head and vnote:
        return body, "", vnote
    return None


def split_plans_narration_decoupage_offline(plans: list[dict]) -> list[dict]:
    """Deterministic fallback splitter for labeled, flattened, or '|' / '—' separated plan text."""
    out: list[dict] = []
    for idx, orig in enumerate(plans):
        nar = str(orig.get("narration") or "").strip()
        dec = str(orig.get("decoupage_text") or "").strip()
        vnote = str(orig.get("video_note") or "").strip()
        if nar and not dec:
            # Try structured multiline/standalone/inline labels first
            parsed, _ = parse_decoupage_items(nar)
            if len(parsed) == 1 and ((parsed[0].get("decoupage_text") or "").strip() or (parsed[0].get("video_note") or "").strip()):
                nar = (parsed[0].get("narration") or "").strip()
                dec = (parsed[0].get("decoupage_text") or "").strip()
                if not vnote:
                    vnote = (parsed[0].get("video_note") or "").strip()
            else:
                flat = _split_flattened_blob(nar)
                if flat is not None:
                    nar, dec, fn_v = flat
                    if not vnote and fn_v:
                        vnote = fn_v
                else:
                    # Try explicit separator ' | ' or ' — ' when text has two balanced parts
                    m_sep = re.split(r"\s+(?:\||—|–)\s+", nar, maxsplit=1)
                    if len(m_sep) == 2 and m_sep[0].strip() and m_sep[1].strip():
                        nar, dec = m_sep[0].strip(), m_sep[1].strip()
        out.append({
            **orig,
            "number": int(orig.get("number") or (idx + 1)),
            "narration": nar,
            "decoupage_text": dec,
            "video_note": vnote,
        })
    return out


async def split_plans_narration_decoupage_with_llm(provider, plans: list[dict]) -> list[dict]:
    """Use LLM to separate each plan's combined text into paired narration, decoupage_text, and optional video_note."""
    if not plans:
        return []
    lines = []
    for idx, p in enumerate(plans, 1):
        num = int(p.get("number") or idx)
        nar = (p.get("narration") or "").strip()
        dec = (p.get("decoupage_text") or "").strip()
        vn = (p.get("video_note") or "").strip()
        parts = []
        if nar:
            parts.append(f"نریشن: {nar}")
        if dec:
            parts.append(f"دکوپاژ: {dec}")
        if vn:
            parts.append(f"ویدیو: {vn}")
        combined = "\n".join(parts) if parts else (p.get("frame_text") or "").strip()
        lines.append(f"پلان {num}:\n{combined}")
    raw = await provider.generate_text(SPLIT_NARRATION_DECOUPAGE_SYSTEM, "\n\n".join(lines))
    parsed = extract_json(raw)
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("خروجی تفکیک نریشن و دکوپاژ معتبر نبود.")
    by_num: dict[int, dict] = {}
    for idx, it in enumerate(parsed, 1):
        if isinstance(it, dict):
            shot_n = int(it.get("shot") or it.get("shot_number") or it.get("plan") or idx)
            by_num[shot_n] = it
    merged: list[dict] = []
    for idx, orig in enumerate(plans):
        num = int(orig.get("number") or (idx + 1))
        it = by_num.get(num) or (parsed[idx] if idx < len(parsed) and isinstance(parsed[idx], dict) else None)
        if not it:
            merged.append(dict(orig))
            continue
        new_nar = str(it.get("narration") if it.get("narration") is not None else (orig.get("narration") or "")).strip()
        new_dec = str(it.get("decoupage_text") if it.get("decoupage_text") is not None else (orig.get("decoupage_text") or "")).strip()
        new_vn = str(it.get("video_note") if it.get("video_note") is not None else (orig.get("video_note") or "")).strip()
        if not new_nar and not new_dec:
            new_nar = str(orig.get("narration") or "").strip()
            new_dec = str(orig.get("decoupage_text") or "").strip()
        merged.append({
            **orig,
            "number": num,
            "narration": new_nar,
            "decoupage_text": new_dec,
            "video_note": new_vn,
        })
    return merged
