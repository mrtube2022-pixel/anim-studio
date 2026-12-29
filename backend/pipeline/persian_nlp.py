"""Canonical pure-Python Persian text normalization, counting, ordinals, and audio/glossary helpers.

Zero external dependencies; safe to import from every backend pipeline and provider module.
"""
from __future__ import annotations

import re

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

_AR_TO_FA_BASE = str.maketrans({
    "ي": "ی",
    "ى": "ی",
    "ئ": "ی",
    "ك": "ک",
    "ة": "ه",
    "ۀ": "ه",
    "أ": "ا",
    "إ": "ا",
    "ؤ": "و",
})

_AR_TO_FA_FOLD_ALEF = str.maketrans({
    "ي": "ی",
    "ى": "ی",
    "ئ": "ی",
    "ك": "ک",
    "ة": "ه",
    "ۀ": "ه",
    "أ": "ا",
    "إ": "ا",
    "آ": "ا",
    "ؤ": "و",
})

_INVISIBLE_RE = re.compile(r"[\ufeff\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\u0640]")
_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_WORD_WITH_ZWNJ_RE = re.compile(r"[^\s\W_]+(?:\u200c[^\s\W_]+)*", re.UNICODE)

PERSIAN_ORDINALS: dict[str, int] = {
    "اول": 1, "یکم": 1, "نخست": 1, "نخستین": 1,
    "دوم": 2, "دومین": 2,
    "سوم": 3, "سومین": 3,
    "چهارم": 4, "چهارمین": 4,
    "پنجم": 5, "پنجمین": 5,
    "ششم": 6, "ششمین": 6,
    "هفتم": 7, "هفتمین": 7,
    "هشتم": 8, "هشتمین": 8,
    "نهم": 9, "نهمین": 9,
    "دهم": 10, "دهمین": 10,
    "یازدهم": 11,
    "دوازدهم": 12,
    "سیزدهم": 13,
    "چهاردهم": 14,
    "پانزدهم": 15,
    "شانزدهم": 16,
    "هفدهم": 17,
    "هجدهم": 18,
    "نوزدهم": 19,
    "بیستم": 20,
}

_ONES_FA = (
    "صفر", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه",
    "ده", "یازده", "دوازده", "سیزده", "چهارده", "پانزده", "شانزده", "هفده", "هجده", "نوزده",
)
_TENS_FA = ("", "", "بیست", "سی", "چهل", "پنجاه", "شصت", "هفتاد", "هشتاد", "نود")
_HUNDREDS_FA = ("", "صد", "دویست", "سیصد", "چهارصد", "پانصد", "ششصد", "هفتصد", "هشتصد", "نهصد")


def _int_to_persian_words(n: int) -> str:
    if n < 0 or n > 999:
        return str(n)
    if n < 20:
        return _ONES_FA[n]
    parts: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        parts.append(_HUNDREDS_FA[h])
    if rem:
        if rem < 20:
            parts.append(_ONES_FA[rem])
        else:
            t, o = divmod(rem, 10)
            parts.append(_TENS_FA[t])
            if o:
                parts.append(_ONES_FA[o])
    return "و".join(parts)


_NUM_TOKEN_RE = re.compile(r"(?<![0-9A-Za-z_])([0-9]{1,3})(?![0-9A-Za-z_])")


def expand_persian_numbers_to_words(text: str) -> str:
    """Replace standalone 0..999 Persian/ASCII integers with Persian words for audio alignment."""
    if not text:
        return ""
    norm = text.translate(_FA_DIGITS)
    return _NUM_TOKEN_RE.sub(lambda m: _int_to_persian_words(int(m.group(1))), norm)


def clean_invisible(text: str) -> str:
    """Strip BOM, LRM/RLM, bidi overrides/isolates, ZWSP, and tatweel while keeping ZWNJ (U+200C)."""
    if not text:
        return ""
    return _INVISIBLE_RE.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n")


def normalize_persian(
    text: str,
    *,
    zwnj_mode: str = "keep",
    strip_diacritics: bool = True,
    normalize_digits: bool = True,
    fold_alef: bool = False,
) -> str:
    """Unified Persian/Arabic normalization.

    `zwnj_mode`: "keep" | "space" | "strip".
    """
    if not text:
        return ""
    s = clean_invisible(text)
    s = s.translate(_AR_TO_FA_FOLD_ALEF if fold_alef else _AR_TO_FA_BASE)
    if strip_diacritics:
        s = _DIACRITICS_RE.sub("", s)
    if normalize_digits:
        s = s.translate(_FA_DIGITS)
    if zwnj_mode == "space":
        s = s.replace("\u200c", " ")
    elif zwnj_mode == "strip":
        s = s.replace("\u200c", "")
    return s


def count_persian_words(text: str) -> int:
    """Count words treating ZWNJ (U+200C) as intra-word (e.g. 'آمریکایی‌ها' == 1 word)."""
    if not text:
        return 0
    s = normalize_persian(text, zwnj_mode="keep", strip_diacritics=True, normalize_digits=True)
    return len(_WORD_WITH_ZWNJ_RE.findall(s))


_PHONETIC_MAP = str.maketrans({
    "ث": "س",
    "ص": "س",
    "ذ": "ز",
    "ض": "ز",
    "ظ": "ز",
    "ط": "ت",
    "غ": "ق",
    "ح": "ه",
})

_AUDIO_KEEP_RE = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)

_COLLOQUIAL_AUDIO_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<!\w)(?:اونها|اونا)(?!\w)"), "انها"),
    (re.compile(r"(?<!\w)اینا(?!\w)"), "اینها"),
    (re.compile(r"(?<!\w)میشه(?!\w)"), "میشود"),
    (re.compile(r"(?<!\w)نمیشه(?!\w)"), "نمیشود"),
    (re.compile(r"(?<!\w)واسه(?!\w)"), "برای"),
    (re.compile(r"(?<!\w)یه(?!\w)"), "یک"),
    (re.compile(r"(?<!\w)رو(?!\w)"), "را"),
)


def normalize_for_audio(text: str) -> str:
    """Compact phonetically-folded Persian stream for robust Whisper-to-narration alignment."""
    if not text:
        return ""
    s = normalize_persian(text, zwnj_mode="strip", strip_diacritics=True, normalize_digits=True, fold_alef=True).lower()
    s = expand_persian_numbers_to_words(s)
    for pat, repl in _COLLOQUIAL_AUDIO_SUBS:
        s = pat.sub(repl, s)
    s = s.translate(_PHONETIC_MAP)
    s = _AUDIO_KEEP_RE.sub("", s)
    return s


# Curated bilingual animation/cinema glossary for offline Persian <-> English semantic retrieval.
BILINGUAL_CINEMA_GLOSSARY: dict[str, tuple[str, ...]] = {
    "background": ("پسزمینه", "پس زمینه", "بکگراند", "بک گراند", "زمینه", "background", "bg", "backdrop"),
    "closeup": ("کلوزاپ", "کلوز اپ", "نزدیک", "چهره", "صورت", "closeup", "close", "portrait", "face"),
    "wideshot": ("وایدشات", "واید شات", "لانگشات", "لانگ شات", "دور", "wide", "long", "establishing"),
    "mediumshot": ("مدیوم", "متوسط", "medium", "midshot"),
    "ots": ("اورشولدر", "شانه", "shoulder", "ots"),
    "monochrome": ("سیاهوسفید", "سیاه سفید", "خطی", "جوهر", "مرکب", "تکرنگ", "monochrome", "black", "white", "ink", "lineart"),
    "color": ("رنگی", "رنگ", "قرمز", "ابی", "سبز", "زرد", "طلایی", "color", "colored", "red", "blue", "green", "yellow", "golden"),
    "hat": ("کلاه", "hat", "cap"),
    "flag": ("پرچم", "flag"),
    "map": ("نقشه", "map"),
    "ship": ("کشتی", "ship", "boat", "vessel"),
    "desert": ("بیابان", "صحرا", "کویر", "desert", "sand"),
    "city": ("شهر", "خیابان", "ساختمان", "city", "street", "building"),
    "crowd": ("جمعیت", "مردم", "crowd", "people"),
    "money": ("پول", "دلار", "سکه", "طلا", "money", "dollar", "coin", "gold"),
    "smile": ("لبخند", "خنده", "شوخی", "طنز", "smile", "grin", "laugh", "satire", "ironic"),
    "angry": ("عصبانی", "خشم", "داد", "فریاد", "angry", "furious", "shout", "rage"),
    "border": ("حاشیه", "کادر", "لبه", "border", "frame", "letterbox", "crop"),
    "text": ("نوشته", "تابلو", "ابر", "دیالوگ", "text", "sign", "bubble", "caption", "label"),
    "shadow": ("سایه", "نور", "تیره", "روشن", "shadow", "lighting", "dark", "bright", "contrast"),
}
