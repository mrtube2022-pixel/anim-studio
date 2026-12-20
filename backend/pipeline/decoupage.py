"""Decoupage: parse a ready shot list, or build one from narration with the LLM."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import db, skill_loader
from .prompt import rules_block

_FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
NUM = r"(\d+(?:[.,]\d+)?)"
TIME_RE = re.compile(rf"{NUM}\s*(?:ثانیه|ث|s|sec)?\s*(?:تا|الی|-|–|—|to)\s*(?:ثانیه\s*)?{NUM}")
HEAD_RE = re.compile(r"^\s*(?:پلان|شات|نما|plan|shot)\s*(?:شماره)?\s*(\d+)\s*[:\-–.)]*\s*(.*)$", re.I)
NUMHEAD_RE = re.compile(r"^\s*(\d+)\s*[.)\-–:]\s*(.*)$")
FIELD_RE = re.compile(r"^\s*(بازه\s*متن|حالت|فضا|حس|مود|mood|متن\s*کامل|نریشن|متن|narration|فریم\s*اول|شرح|توصیف\s*تصویر(?:\s*\(موضوع\))?|توصیف|موضوع|frame(?:_1)?)\s*[:：]\s*(.*)$", re.I)


def _f(x: str) -> float:
    return float(x.replace(",", "."))


def _norm(text: str) -> str:
    return text.translate(_FA).replace("\r\n", "\n")


def _from_json_list(data) -> list[dict]:
    plans = []
    for i, it in enumerate(data, 1):
        if not isinstance(it, dict):
            continue
        frame = it.get("frame_1") or it.get("frame_1_description") or it.get("prompt_fa") or it.get("frame") or it.get("description") or ""
        prompt_en = it.get("prompt_en") or it.get("english_prompt") or it.get("frame_1_en") or ""
        plans.append({
            "number": int(it.get("shot") or it.get("shot_number") or it.get("plan") or i),
            "start_sec": it.get("start_sec"), "end_sec": it.get("end_sec"),
            "narration": it.get("narration_segment") or it.get("narration") or it.get("decoupage") or "",
            "mood": it.get("mood") or it.get("action") or "",
            "is_contrast": 1 if (it.get("contrast") or it.get("is_contrast")) else 0,
            "director_note": str(it.get("director_note") or it.get("note") or "").strip(),
            "frame_text": str(frame).strip(),
            "prompt_en": str(prompt_en).strip(),
        })
    return [p for p in plans if p["frame_text"] or p["narration"] or p["prompt_en"]]


def _parse_json_candidate(raw: str):
    cleaned = raw.lstrip("\ufeff").strip()
    cleaned = re.sub(r"[\u200b\u200d-\u200f\u202a-\u202e]", "", cleaned)
    for attempt in (
        cleaned,
        re.sub(r",\s*([}\]])", r"\1", cleaned),
        re.sub(r",\s*([}\]])", r"\1", cleaned.replace("“", '"').replace("”", '"')),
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
    s, e = text.find("["), text.rfind("]")
    if s != -1 and e > s:
        candidates.append(text[s:e + 1])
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
            "mood": "",
            "director_note": "",
            "is_contrast": 0,
            "frame_text": "",
            "prompt_en": "",
        }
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
                    if val:
                        explicit_prompt_count += 1
                continue
            if l.strip():
                rest.append(l.strip())

        body_text = " ".join(rest).strip()
        if not p["narration"] and body_text:
            p["narration"] = body_text
        elif p["narration"] and not p["frame_text"] and body_text:
            p["frame_text"] = body_text
        if not p["narration"] and p["frame_text"]:
            p["narration"] = p["frame_text"]

        if p["narration"] or p["frame_text"]:
            plans.append(p)

    plans = _renumber(plans)
    has_separate_prompts = explicit_prompt_count > 0 and all(bool(p.get("frame_text")) for p in plans)
    return plans, ("prompts" if has_separate_prompts else "decoupage")


def _renumber(plans: list[dict]) -> list[dict]:
    seen = set()
    for i, p in enumerate(plans, 1):
        if not p.get("number") or p["number"] in seen:
            p["number"] = i
        seen.add(p["number"])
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


def build_auto_prompt(narration: str, limit: int, wps: float = 2.5, project_id: int = 1,
                      directing_style: str = "balanced", feedback: str = "",
                      exclude_episode_id: int | None = None) -> tuple[str, str]:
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
        else:
            samples = db.q(
                "SELECT title,narration_text,decoupage_text FROM episode_samples "
                "WHERE project_id=? AND enabled=1 ORDER BY id DESC LIMIT 2",
                (project_id,),
            )
            if samples:
                system += (
                    "\n\nمرجع ریتم و لحن از نمونه‌های فعال پروژه "
                    "(هرگز صحنه‌ها یا موضوعات این نمونه‌ها را کپی نکن؛ فقط ریتم تقطیع، منطق طنز و سطح جزئیات را الهام بگیر):\n"
                )
                for s in samples:
                    hdr = s["title"] or "نمونه"
                    parts = []
                    if (s.get("narration_text") or "").strip():
                        parts.append("نریشن:\n" + s["narration_text"].strip()[:2500])
                    if (s.get("decoupage_text") or "").strip():
                        parts.append("دکوپاژ:\n" + s["decoupage_text"].strip()[:3500])
                    system += f"\n--- {hdr} ---\n" + "\n".join(parts) + "\n"

    if style_key == "smart":
        hist_ctx = _collect_project_history_context(project_id, exclude_episode_id=exclude_episode_id)
        if hist_ctx:
            system += f"\n\n{hist_ctx[:5000]}"

    rb = rules_block("decoupage", limit, project_id=project_id)
    if rb:
        system += f"\n\nقوانین آموخته‌شده از بازخورد کاربر:\n{rb}"
    user_msg = f"نریشن:\n{narration.strip()}"
    if (feedback or "").strip():
        user_msg += f"\n\nاصلاحیه و نظر کاربر برای دکوپاژ مجدد (حتماً اعمال کن):\n{feedback.strip()}"
    return system, user_msg


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


def retime(plans: list[dict], total_sec: float | None = None, wps: float = 2.5,
           force: bool = False) -> list[dict]:
    """Assign contiguous start/end times proportional to each plan's narration words.
    Keeps given times unless force/total_sec is set or times are missing."""
    if not plans:
        return plans
    missing = any(p.get("start_sec") is None or p.get("end_sec") is None for p in plans)
    if not (force or total_sec or missing):
        return plans
    words = [max(word_count(p.get("narration", "")), 1) for p in plans]
    if not any(p.get("narration") for p in plans):
        words = [max(word_count(p.get("frame_text", "")) // 4, 4) for p in plans]
    total = float(total_sec) if total_sec else sum(words) / max(wps, 0.1)
    acc, t = 0, 0.0
    sw = sum(words)
    for p, w in zip(plans, words):
        acc += w
        end = round(total * acc / sw, 1)
        p["start_sec"], p["end_sec"] = round(t, 1), end
        t = end
    plans[-1]["end_sec"] = round(total, 1)
    return plans


def _letters(s: str) -> str:
    return re.sub(r"[\W_]+", "", _norm(s or ""))


def coverage_warning(narration: str, plans: list[dict]) -> str | None:
    import difflib
    a = _letters(narration)
    b = _letters("".join(p.get("narration", "") for p in plans))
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
                         return_analysis: bool = False):
    system, user = build_auto_prompt(
        narration, limit, wps, project_id=project_id, directing_style=directing_style,
        feedback=feedback, exclude_episode_id=exclude_episode_id,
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
            f"خروجی قبلی JSON معتبر نبود؛ آن را اصلاح کن و فقط آرایه JSON معتبر با کلیدهای shot, start_sec, end_sec, narration_segment, mood, contrast, director_note, frame_1 برگردان:\n\n{text[:12000]}",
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
- کلیات سبک گرافیکی، نورپردازی کلی یا کلمات کیفیت (مثل 8k, masterpiece, cartoon style) را ننویس چون در پرامپت ثابت پروژه وجود دارد؛ فقط محتوای صحنه («موضوع») را بنویس.
- اگر تضاد طنزآمیز یا کنایه بصری بین متن و تصویر مناسب‌تر است، مقدار «contrast» را true بگذار و صحنه متضاد را تصویرسازی کن و در «director_note» یک جمله خیلی کوتاه دلیلش را بنویس؛ در غیر این صورت «contrast» را false و «director_note» را خالی ("") بگذار.
- مقدار «prompt_fa» و «prompt_en» باید کاملاً هم‌معنی و منطبق با هم باشند.

خروجی فقط و فقط یک آرایه JSON معتبر با این کلیدها (بدون هیچ توضیح اضافه):
[{{"shot":1,"mood":"...","contrast":false,"director_note":"","prompt_fa":"...","prompt_en":"..."}}]"""


def build_prompt_gen_prompt(
    plans: list[dict],
    limit: int,
    project_id: int = 1,
    directing_style: str = "balanced",
    feedback: str = "",
    exclude_episode_id: int | None = None,
    characters: list[dict] | None = None,
    visual_bible: str = "",
) -> tuple[str, str]:
    style_key = directing_style or "balanced"
    style_guidance = DIRECTING_STYLES.get(style_key, DIRECTING_STYLES["balanced"])
    system = PROMPT_GEN_SYSTEM.format(style_guidance=style_guidance)
    if style_key == "smart":
        system += (
            '\n\nقالب خروجی ویژه سبک هوشمند:\n'
            'یک شیء JSON معتبر شامل «analysis» (هدف نویسنده، اثرگذاری بر مخاطب، استراتژی بصری، یادگیری از تاریخچه) و «plans» (آرایه پرامپت پلان‌ها) برگردان:\n'
            '{"analysis":{"author_goal":"...","audience_impact":"...","visual_strategy":"...","learned_from_history":"..."},"plans":[{"shot":1,"mood":"...","contrast":false,"director_note":"...","prompt_fa":"...","prompt_en":"..."}]}'
        )

    proj = db.get_project(project_id)
    playbook_enabled = True if not proj else bool(proj.get("style_playbook_enabled", True))
    playbook = ((proj or {}).get("style_playbook") or "").strip() if playbook_enabled else ""
    if playbook:
        system += (
            "\n\nکتابچه سبک کارگردانی آموخته‌شده این پروژه (برای لحن و فضای بصری الهام بگیر، اما صحنه تکراری کپی نکن):\n"
            f"{playbook[:4500]}"
        )

    if (visual_bible or "").strip():
        system += (
            "\n\nشناسنامه بصری این قسمت (Visual Bible — ثبات لباس، پالت رنگ، نورپردازی و لوکیشن را در تمام پلان‌ها حفظ کن):\n"
            f"{visual_bible.strip()[:2000]}"
        )

    if style_key == "smart":
        query_txt = " ".join((p.get("narration") or p.get("frame_text") or "") for p in plans[:25])
        hist_ctx = _collect_project_history_context(
            project_id,
            exclude_episode_id=exclude_episode_id,
            query_text=query_txt,
        )
        if hist_ctx:
            system += f"\n\n{hist_ctx[:4500]}"

    rb_dec = rules_block("decoupage", limit, project_id=project_id)
    rb_img = rules_block("image", limit, project_id=project_id)
    rules_parts = [x for x in (rb_dec, rb_img) if x]
    if rules_parts:
        system += "\n\nقوانین پروژه:\n" + "\n".join(rules_parts)

    if characters:
        char_lines = []
        for ch in characters:
            nm = (ch.get("name") or "").strip()
            tg = (ch.get("tag") or ch.get("english_tag") or "").strip().lstrip("@#")
            ds = (ch.get("description") or "").strip()
            if not nm and not tg:
                continue
            char_lines.append(f"- {nm} (@{tg})" + (f": {ds}" if ds else ""))
        if char_lines:
            system += (
                "\n\nکاراکترهای خاص این قسمت (در صورت حضور هر کاراکتر در دکوپاژ پلان، تگ @ آن را داخل پرامپت فارسی و انگلیسی حفظ کن):\n"
                + "\n".join(char_lines)
            )

    lines = []
    for i, p in enumerate(plans, 1):
        num = int(p.get("number") or i)
        dec_txt = (p.get("narration") or p.get("frame_text") or "").strip()
        lines.append(f"دکوپاژ پلان {num}: {dec_txt}")
    user_msg = "\n".join(lines)
    if (feedback or "").strip():
        user_msg += f"\n\nاصلاحیه و نظر کاربر (حتماً در پرامپت‌ها اعمال کن):\n{feedback.strip()}"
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
):
    """Generate prompt_fa (frame_text) and prompt_en for Stage-1 decoupage plans."""
    if not plans:
        raise ValueError("هیچ پلانی برای تولید پرامپت وجود ندارد")

    system, user = build_prompt_gen_prompt(
        plans, limit, project_id=project_id, directing_style=directing_style,
        feedback=feedback, exclude_episode_id=exclude_episode_id,
        characters=characters, visual_bible=visual_bible,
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
            "narration": (orig.get("narration") or orig.get("frame_text") or "").strip(),
            "mood": str(it.get("mood") or orig.get("mood") or "").strip(),
            "contrast": bool(it.get("contrast") or it.get("is_contrast")),
            "director_note": str(it.get("director_note") or orig.get("director_note") or "").strip(),
            "frame_text": p_fa,
            "prompt_en": p_en,
        })
    if run_critic and len(merged) >= 2:
        try:
            merged = await critique_and_refine_prompts(
                provider, merged, visual_bible=visual_bible, characters=characters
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
) -> str:
    """Extract a concise visual continuity bible for an episode."""
    if not plans:
        return ""
    proj = db.get_project(project_id)
    parts: list[str] = []
    if proj and (proj.get("style_playbook") or "").strip() and proj.get("style_playbook_enabled", True):
        parts.append("سبک پروژه:\n" + proj["style_playbook"].strip()[:1200])
    if characters:
        c_lines = [
            f"- {ch.get('name', '')} (@{(ch.get('tag') or ch.get('english_tag') or '').lstrip('@#')})"
            + (f": {ch.get('description')}" if ch.get("description") else "")
            for ch in characters
        ]
        parts.append("کاراکترهای خاص قسمت:\n" + "\n".join(c_lines))
    p_lines = [
        f"پلان {p.get('number') or i}: {(p.get('narration') or p.get('frame_text') or '').strip()[:160]}"
        for i, p in enumerate(plans[:30], 1)
    ]
    parts.append("دکوپاژ پلان‌های قسمت:\n" + "\n".join(p_lines))
    try:
        out = (await provider.generate_text(VISUAL_BIBLE_SYSTEM, "\n\n".join(parts))).strip()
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
) -> list[dict]:
    """Second-pass critic that improves camera variety, character tags, and visual continuity."""
    if not plans:
        return plans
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
        lines.append(
            f"پلان {p['number']} | mood={p.get('mood', '')} | fa={p.get('frame_text', '')} | en={p.get('prompt_en', '')}"
        )
    user_parts.append("پرامپت‌های فعلی برای بازبینی:\n" + "\n".join(lines))

    raw = await provider.generate_text(DIRECTOR_CRITIC_SYSTEM, "\n\n".join(user_parts))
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
        refined.append({
            **orig,
            "mood": str(it.get("mood") or orig.get("mood") or "").strip(),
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
    plans = db.q("SELECT number, narration, mood, director_note, frame_text FROM plans WHERE episode_id=? ORDER BY number, id LIMIT 15", (episode_id,))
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
        frm = (p.get("frame_text") or "").strip()[:180]
        note = (p.get("director_note") or "").strip()[:100]
        plan_lines.append(f"- پلان {p['number']}: «{nar}» → «{frm}»" + (f" ({note})" if note else ""))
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
