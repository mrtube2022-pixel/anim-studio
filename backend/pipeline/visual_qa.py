"""Hybrid Visual QA (non-blocking local Pillow technical checks + optional API vision).

Never consumes Web ChatGPT quota: API vision runs only when an enabled Gemini or
OpenAI API account with a key is available, and falls back silently to local
technical QA on any error or timeout.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import os
import re
from pathlib import Path
from typing import Any

from .. import db


def _dhash_bits(img) -> int:
    from PIL import Image

    small = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = list(small.get_flattened_data()) if hasattr(small, "get_flattened_data") else list(small.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
    return bits


_mono_ref_cache: dict[tuple[tuple[str, int], ...], dict[str, Any]] = {}


def measure_style_metrics(rgb_img) -> dict[str, float]:
    """Measure color saturation and luminance distribution for style-drift checks."""
    hsv = rgb_img.resize((256, 256)).convert("HSV")
    raw = list(hsv.get_flattened_data()) if hasattr(hsv, "get_flattened_data") else list(hsv.getdata())
    if not raw:
        return {
            "mean_s": 0.0,
            "pct_colored": 0.0,
            "white_pct": 0.0,
            "mid_pct": 0.0,
            "dark_pct": 0.0,
        }
    total = len(raw)
    s_sum = 0
    colored = 0
    white = 0
    mid = 0
    dark = 0
    for px in raw:
        s = px[1]
        v = px[2]
        s_sum += s
        if s > 45 and v > 35:
            colored += 1
        if v < 60:
            dark += 1
        elif v >= 220 and s <= 35:
            white += 1
        else:
            mid += 1
    inv = 100.0 / total
    return {
        "mean_s": s_sum / total,
        "pct_colored": colored * inv,
        "white_pct": white * inv,
        "mid_pct": mid * inv,
        "dark_pct": dark * inv,
    }


def measure_color_saturation(rgb_img) -> tuple[float, float]:
    """Return (mean_saturation_0_255, pct_colored_pixels_0_100) for an RGB PIL image."""
    m = measure_style_metrics(rgb_img)
    return m["mean_s"], m["pct_colored"]


def ref_style_profile(ref_paths: list[str] | None) -> dict[str, Any]:
    """Compute a cached style fingerprint for up to 3 base project reference images."""
    empty: dict[str, Any] = {
        "has_refs": False,
        "is_monochrome": False,
        "is_white_bg_lineart": False,
        "avg_white": 0.0,
        "avg_mid": 0.0,
        "avg_sat": 0.0,
    }
    if not ref_paths:
        return empty
    valid: list[tuple[str, int]] = []
    for rp in ref_paths[:3]:
        p = Path(rp)
        if not p.is_file():
            continue
        try:
            valid.append((str(p.resolve()), p.stat().st_mtime_ns))
        except Exception:
            continue
    if not valid:
        return empty
    cache_key = tuple(valid)
    cached = _mono_ref_cache.get(cache_key)
    if cached is not None:
        return dict(cached)
    from PIL import Image

    metrics_list: list[dict[str, float]] = []
    all_ok = True
    for rpath, _ in valid:
        try:
            with Image.open(rpath) as rim:
                metrics_list.append(measure_style_metrics(rim.convert("RGB")))
        except Exception:
            all_ok = False
            break
    if not all_ok or not metrics_list:
        prof = dict(empty)
        prof["has_refs"] = True
    else:
        n = len(metrics_list)
        avg_sat = sum(m["mean_s"] for m in metrics_list) / n
        avg_white = sum(m["white_pct"] for m in metrics_list) / n
        avg_mid = sum(m["mid_pct"] for m in metrics_list) / n
        is_mono = all(m["mean_s"] < 8.0 and m["pct_colored"] < 2.5 for m in metrics_list)
        is_white_bg_lineart = bool(is_mono and avg_white >= 62.0 and avg_mid <= 28.0)
        prof = {
            "has_refs": True,
            "is_monochrome": is_mono,
            "is_white_bg_lineart": is_white_bg_lineart,
            "avg_white": round(avg_white, 2),
            "avg_mid": round(avg_mid, 2),
            "avg_sat": round(avg_sat, 2),
        }
    if len(_mono_ref_cache) > 128:
        _mono_ref_cache.clear()
    _mono_ref_cache[cache_key] = prof
    return dict(prof)


def is_monochrome_ref_set(ref_paths: list[str] | None) -> bool:
    """True when at least one valid ref exists and all inspected project refs (up to 3) are monochrome B&W."""
    return bool(ref_style_profile(ref_paths)["is_monochrome"])


def _to_white_rgb(im):
    """Convert any PIL image (including RGBA/LA/palette transparency) onto a solid white RGB canvas."""
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    return im.convert("RGB")


def measure_flat_gray_fill_pct(gray_img) -> float:
    """Percentage of flat painted mid-gray interior pixels (0.0% FP on hand-inked white-bg line art)."""
    from PIL import Image, ImageFilter

    w, h = gray_img.size
    if w <= 0 or h <= 0:
        return 0.0
    if w > 512:
        nh = max(1, int(round(h * 512.0 / w)))
        small = gray_img.resize((512, nh), Image.Resampling.BILINEAR)
    else:
        small = gray_img
    mx = small.filter(ImageFilter.MaxFilter(5))
    mn = small.filter(ImageFilter.MinFilter(5))
    l_raw = list(small.get_flattened_data()) if hasattr(small, "get_flattened_data") else list(small.getdata())
    mx_raw = list(mx.get_flattened_data()) if hasattr(mx, "get_flattened_data") else list(mx.getdata())
    mn_raw = list(mn.get_flattened_data()) if hasattr(mn, "get_flattened_data") else list(mn.getdata())
    total = len(l_raw)
    if total == 0:
        return 0.0
    flat_cnt = 0
    for lv, hxv, lnv in zip(l_raw, mx_raw, mn_raw):
        if 60 <= lv <= 215 and (hxv - lnv) <= 28:
            flat_cnt += 1
    return 100.0 * flat_cnt / total


def clean_monochrome_tint(image_path: Path, white_bg: bool = False) -> bool:
    """Atomically desaturate mild color tint on an otherwise valid monochrome line-art image.

    When `white_bg=True`, lifts near-white paper pixels (>= 235) cleanly to pure #FFFFFF.
    """
    p = Path(image_path)
    if not p.is_file():
        return False
    tmp_path = p.with_name(f".{p.stem}_bwtmp{p.suffix or '.png'}")
    try:
        from PIL import Image

        with Image.open(p) as im:
            fmt = (im.format or "").upper()
            if not fmt:
                ext = p.suffix.lower()
                fmt = "JPEG" if ext in (".jpg", ".jpeg") else "WEBP" if ext == ".webp" else "PNG"
            gray = _to_white_rgb(im).convert("L")
            if white_bg:
                lut = [255 if v >= 235 else v for v in range(256)]
                gray = gray.point(lut)
            cleaned = gray.convert("RGB")
            save_kwargs: dict[str, Any] = {}
            if fmt == "JPEG":
                save_kwargs["quality"] = 95
            cleaned.save(tmp_path, format=fmt, **save_kwargs)
        os.replace(tmp_path, p)
        return True
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        return False


def _load_pil_for_guard(img_input: bytes | str | Path):
    """Safely open bytes or a file path as an RGB PIL Image (RGBA/LA composited on white)."""
    from PIL import Image

    try:
        if isinstance(img_input, (bytes, bytearray)):
            if not img_input:
                return None
            with Image.open(io.BytesIO(img_input)) as im:
                im.load()
                return _to_white_rgb(im)
        p = Path(img_input)
        if not p.is_file():
            return None
        with Image.open(p) as im:
            im.load()
            return _to_white_rgb(im)
    except Exception:
        return None


def is_blank_or_corrupt_image(img_input: bytes | str | Path) -> bool:
    """Return True if image bytes/path are unreadable/corrupt or a flat blank frame (min side >= 256)."""
    from PIL import ImageStat

    im = _load_pil_for_guard(img_input)
    if im is None:
        return True
    if min(im.size) < 256:
        return False
    std = float(ImageStat.Stat(im.convert("L")).stddev[0])
    return std < 1.5


def detect_reference_clone(
    img_input: bytes | str | Path,
    ref_paths: list[str] | tuple[str, ...],
    *,
    exact_only: bool = False,
) -> str | None:
    """Return matching ref path if candidate is an exact or near-clone of any reference image."""
    import hashlib
    from PIL import Image, ImageChops, ImageStat

    if not ref_paths:
        return None
    cand = _load_pil_for_guard(img_input)
    if cand is None or min(cand.size) < 64:
        return None
    cand_sha = ""
    try:
        if isinstance(img_input, (bytes, bytearray)):
            cand_sha = hashlib.sha256(img_input).hexdigest()
        else:
            cp = Path(img_input)
            if cp.is_file():
                cand_sha = hashlib.sha256(cp.read_bytes()).hexdigest()
    except Exception:
        cand_sha = ""

    cand_rgb = cand.resize((96, 54), Image.Resampling.BILINEAR)
    cand_gray = cand_rgb.convert("L")
    mad_limit = 1.2 if exact_only else 6.0

    for rp in ref_paths:
        if not rp:
            continue
        p = Path(rp)
        if not p.is_file():
            continue
        if cand_sha:
            try:
                if hashlib.sha256(p.read_bytes()).hexdigest() == cand_sha:
                    return str(rp)
            except Exception:
                pass
        rim = _load_pil_for_guard(p)
        if rim is None or min(rim.size) < 64:
            continue
        # Skip solid-color dummy reference images (e.g. unit-test fixtures) to prevent false clone hits
        if float(ImageStat.Stat(rim.convert("L")).stddev[0]) < 1.5:
            continue
        ref_rgb = rim.resize((96, 54), Image.Resampling.BILINEAR)
        ref_gray = ref_rgb.convert("L")
        rgb_mad = sum(ImageStat.Stat(ImageChops.difference(cand_rgb, ref_rgb)).mean) / 3.0
        gray_mad = float(ImageStat.Stat(ImageChops.difference(cand_gray, ref_gray)).mean[0])
        if rgb_mad < mad_limit or (not exact_only and gray_mad < 5.0):
            return str(rp)
    return None


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _has_letterbox_borders(gray_img, is_white_bg_lineart: bool = False) -> bool:
    from PIL import ImageStat

    w, h = gray_img.size
    if w < 100 or h < 100:
        return False
    strip_h = max(2, int(h * 0.05))
    strip_w = max(2, int(w * 0.05))
    center = gray_img.crop((int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85)))
    c_std = float((ImageStat.Stat(center).stddev or [0.0])[0])
    if c_std <= 20.0:
        return False
    top_st = ImageStat.Stat(gray_img.crop((0, 0, w, strip_h)))
    bot_st = ImageStat.Stat(gray_img.crop((0, h - strip_h, w, h)))
    left_st = ImageStat.Stat(gray_img.crop((0, 0, strip_w, h)))
    right_st = ImageStat.Stat(gray_img.crop((w - strip_w, 0, w, h)))
    t_mean, t_std = float((top_st.mean or [255.0])[0]), float((top_st.stddev or [0.0])[0])
    b_mean, b_std = float((bot_st.mean or [255.0])[0]), float((bot_st.stddev or [0.0])[0])
    l_mean, l_std = float((left_st.mean or [255.0])[0]), float((left_st.stddev or [0.0])[0])
    r_mean, r_std = float((right_st.mean or [255.0])[0]), float((right_st.stddev or [0.0])[0])
    if is_white_bg_lineart:
        # On white-background ink sketches, white margins are natural; only flag dark or off-white bars
        dark_tb = t_mean < 45.0 and b_mean < 45.0 and t_std < 6.0 and b_std < 6.0
        dark_lr = l_mean < 45.0 and r_mean < 45.0 and l_std < 6.0 and r_std < 6.0
        nonw_tb = abs(t_mean - 255.0) > 25.0 and abs(b_mean - 255.0) > 25.0 and t_std < 5.0 and b_std < 5.0
        nonw_lr = abs(l_mean - 255.0) > 25.0 and abs(r_mean - 255.0) > 25.0 and l_std < 5.0 and r_std < 5.0
        return bool(dark_tb or dark_lr or nonw_tb or nonw_lr)
    if t_std < 4.0 and b_std < 4.0:
        return True
    return l_std < 4.0 and r_std < 4.0


def _ref_palette_drift(rgb_img, ref_paths: list[str]) -> float:
    from PIL import Image, ImageStat

    img_mean = ImageStat.Stat(rgb_img).mean
    if not img_mean or len(img_mean) < 3:
        return 0.0
    ref_means: list[tuple[float, float, float]] = []
    for rp in ref_paths[:3]:
        rpath = Path(rp)
        if not rpath.is_file():
            continue
        try:
            with Image.open(rpath) as rim:
                m = ImageStat.Stat(rim.convert("RGB")).mean
                if m and len(m) >= 3:
                    ref_means.append((float(m[0]), float(m[1]), float(m[2])))
        except Exception:
            continue
    if not ref_means:
        return 0.0
    avg_r = sum(x[0] for x in ref_means) / len(ref_means)
    avg_g = sum(x[1] for x in ref_means) / len(ref_means)
    avg_b = sum(x[2] for x in ref_means) / len(ref_means)
    return math.sqrt(
        (float(img_mean[0]) - avg_r) ** 2
        + (float(img_mean[1]) - avg_g) ** 2
        + (float(img_mean[2]) - avg_b) ** 2
    )


def local_technical_qa(
    image_path: Path,
    target_width: int = 1920,
    target_height: int = 1080,
    ref_paths: list[str] | None = None,
    sibling_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Fast, zero-cost Pillow check for corruption, resolution, aspect ratio, flatness, blur, borders, duplicates, and palette drift."""
    p = Path(image_path)
    if not p.is_file():
        return {
            "score": 0.0,
            "notes": "فایل تصویر روی دیسک یافت نشد.",
            "issues": ["missing_file"],
            "provider": "local_tech",
            "fix_hint": "",
        }
    try:
        from PIL import Image, ImageFilter, ImageStat

        with Image.open(p) as im:
            im.load()
            w, h = im.size
            rgb = _to_white_rgb(im)
            gray = rgb.convert("L")
            g_stat = ImageStat.Stat(gray)
            stddev = float(g_stat.stddev[0]) if g_stat.stddev else 0.0
            edge_gray = gray.resize((1024, max(1, int(round(h * 1024.0 / w)))), Image.Resampling.BILINEAR) if w > 1024 else gray
            edges = edge_gray.filter(ImageFilter.FIND_EDGES)
            e_stat = ImageStat.Stat(edges)
            edge_mean = float(e_stat.mean[0]) if e_stat.mean else 0.0
            style_prof = ref_style_profile(ref_paths) if ref_paths else {
                "has_refs": False,
                "is_monochrome": False,
                "is_white_bg_lineart": False,
                "avg_white": 0.0,
                "avg_mid": 0.0,
                "avg_sat": 0.0,
            }
            is_wb_lineart = bool(style_prof["is_white_bg_lineart"])
            has_borders = _has_letterbox_borders(gray, is_white_bg_lineart=is_wb_lineart)
            my_hash = _dhash_bits(gray) if sibling_paths else 0
            drift = _ref_palette_drift(rgb, ref_paths) if ref_paths else 0.0
            mono_project = bool(style_prof["is_monochrome"])
            style_m = measure_style_metrics(rgb) if style_prof["has_refs"] else {
                "mean_s": 0.0,
                "pct_colored": 0.0,
                "white_pct": 0.0,
                "mid_pct": 0.0,
                "dark_pct": 0.0,
            }
            flat_gray_pct = measure_flat_gray_fill_pct(gray) if is_wb_lineart else 0.0
            img_mean_s = style_m["mean_s"]
            img_pct_colored = style_m["pct_colored"]
    except Exception:
        return {
            "score": 0.0,
            "notes": "فایل تصویر خراب یا نامعتبر است.",
            "issues": ["corrupt_image"],
            "provider": "local_tech",
            "fix_hint": "",
        }

    score = 9.0
    issues: list[str] = []
    notes_fa: list[str] = []
    fix_hints: list[str] = []

    if w < 512 or h < 512:
        score -= 2.5
        issues.append("low_resolution")
        notes_fa.append(f"وضوح پایین ({w}×{h})")

    if target_width > 0 and target_height > 0 and w > 0 and h > 0:
        actual_ar = w / h
        target_ar = target_width / target_height
        diff = abs(actual_ar - target_ar) / max(0.01, target_ar)
        if diff > 0.25:
            score -= 1.0
            issues.append("aspect_mismatch")
            notes_fa.append("عدم تطابق نسبت ابعاد")

    if stddev < 6.0:
        score -= 5.5
        issues.append("flat_blank")
        notes_fa.append("تصویر تقریباً تک‌رنگ یا خالی است")
    elif stddev < 18.0:
        score -= 1.5
        issues.append("low_contrast")
        notes_fa.append("کنتراست بسیار پایین")

    if edge_mean < 3.5:
        score -= 2.5
        issues.append("blurry_or_empty")
        notes_fa.append("تصویر بیش از حد تار یا کم‌جزئیات است")
    elif edge_mean > 12.0:
        score += 0.5

    if has_borders:
        score -= 1.5
        issues.append("letterbox_border")
        if is_wb_lineart:
            notes_fa.append("نوار تیره یا حاشیه غیرسفید اضافه دور تصویر")
            fix_hints.append("Remove all dark or off-white borders/letterboxing; keep the background cleanly white edge-to-edge.")
        else:
            notes_fa.append("حاشیه سیاه یا سفید اضافه دور تصویر")
            fix_hints.append("Remove all black or white borders/letterboxing and fill the entire frame edge-to-edge.")

    if sibling_paths:
        from PIL import Image

        for sp in sibling_paths:
            spath = Path(sp)
            if not spath.is_file():
                continue
            try:
                if spath.resolve() == p.resolve():
                    continue
                with Image.open(spath) as sim:
                    sh = _dhash_bits(sim)
                if _hamming(my_hash, sh) <= 5:
                    score -= 1.2
                    issues.append("near_duplicate")
                    notes_fa.append("بسیار شبیه تصویر دیگر همین پلان")
                    fix_hints.append("Use a noticeably different camera angle, framing, and composition from the previous variant.")
                    break
            except Exception:
                continue

    if mono_project and (img_pct_colored > 4.5 or img_mean_s > 16.0):
        score -= 4.5
        issues.append("color_in_monochrome_project")
        notes_fa.append("تصویر رنگی شده در حالی که رفرنس‌های پروژه سیاه‌وسفید هستند")
        fix_hints.append(
            "Strictly black-and-white monochrome ink line art on a pure white background matching the project reference images; remove all colors completely."
        )
    elif (
        mono_project
        and (img_pct_colored > 0.5 or img_mean_s > 3.5)
        and style_m["white_pct"] >= 50.0
        and style_m["mid_pct"] <= 35.0
    ):
        score -= 1.2
        issues.append("mild_color_tint")
        notes_fa.append("ته‌رنگ خفیف روی طرح سیاه‌وسفید")

    if is_wb_lineart and (
        style_m["white_pct"] < 55.0 or style_m["mid_pct"] > 34.0 or flat_gray_pct >= 2.5
    ):
        score -= 3.5
        issues.append("style_lineart_drift")
        notes_fa.append("خروج از سبک خطی سفید (سطح خاکستری تخت، سایه‌زنی مدادی یا پس‌زمینه تیره)")
        fix_hints.append(
            "Pure black ink line art on a flat solid white background matching the attached style references — zero flat gray fills, no pencil/graphite shading, no dark background, no sepia or color."
        )

    if ref_paths and (
        (is_wb_lineart and drift > 55.0 and style_m["white_pct"] < 70.0)
        or (not is_wb_lineart and drift > 115.0)
    ):
        score -= 1.0
        issues.append("style_palette_drift")
        notes_fa.append("اختلاف شدید نور یا پالت رنگ با رفرنس‌ها")
        fix_hints.append("Match the exact lighting, color palette, and visual style of the project reference images.")

    final_score = round(max(0.0, min(10.0, score)), 1)
    summary = "؛ ".join(notes_fa) if notes_fa else f"کیفیت فنی عالی ({w}×{h})"
    return {
        "score": final_score,
        "notes": summary,
        "issues": issues,
        "provider": "local_tech",
        "fix_hint": " ".join(fix_hints[:2]),
    }


def _make_thumb_b64(image_path: Path, max_side: int = 512) -> str:
    from PIL import Image

    with Image.open(image_path) as im:
        rgb = _to_white_rgb(im)
        rgb.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=80)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_qa_json(text: str) -> dict[str, Any] | None:
    from . import persian_nlp

    cleaned_all = persian_nlp.clean_invisible(text or "")
    m = re.search(r"\{.*\}", cleaned_all, re.S)
    if not m:
        return None
    cand = re.sub(r",\s*([}\]])", r"\1", m.group(0))
    try:
        obj = json.loads(cand)
        if not isinstance(obj, dict) or "score" not in obj:
            return None
        sc = float(obj["score"])
        issues = obj.get("issues") if isinstance(obj.get("issues"), list) else []
        hint = str(obj.get("hint") or "").strip()
        fix_prompt = str(obj.get("fix_prompt") or "").strip()
        if not fix_prompt and sc < 7.5 and hint:
            fix_prompt = hint
        notes = "؛ ".join(str(x).strip() for x in issues if str(x).strip())
        if hint:
            notes = f"{notes} | پیشنهاد: {hint}" if notes else hint
        return {
            "score": round(max(0.0, min(10.0, sc)), 1),
            "notes": notes or "ارزیابی بینایی انجام شد.",
            "issues": [str(x) for x in issues],
            "fix_hint": fix_prompt[:300],
        }
    except Exception:
        return None


_DIRECTIVE_MARKERS = (
    "[character ref:",
    "[object ref:",
    "[user revision",
    "user_fix:",
    "[qa fix",
    "[edit target:",
    "[ref roles:",
    "[style lock:",
    "[color lock:",
    "[variant ",
    "[continuity ref:",
    "[text lock:",
    "[persian text lock:",
)


def _truncate_prompt_preserving_directives(prompt: str, max_main: int = 700, max_directives: int = 900) -> str:
    """Trim the main scene text without chopping off [Character ref: ...] or USER_FIX: lines."""
    raw = (prompt or "").strip()
    if not raw:
        return ""
    main_lines: list[str] = []
    dir_lines: list[str] = []
    for line in raw.splitlines():
        low = line.strip().lower()
        if any(m in low for m in _DIRECTIVE_MARKERS):
            dir_lines.append(line.strip())
        else:
            main_lines.append(line)
    main_txt = "\n".join(main_lines).strip()[:max_main]
    if not dir_lines:
        return main_txt
    dir_txt = "\n".join(dir_lines)[:max_directives]
    return f"{main_txt}\n{dir_txt}" if main_txt else dir_txt


def _select_qa_ref_paths(
    ref_paths: list[str] | None = None,
    base_ref_paths: list[str] | None = None,
    extra_ref_paths: list[str] | None = None,
) -> tuple[list[Path], int, int]:
    """Select 1 base style ref + up to 2 extra character/object refs (never blindly slicing ref_paths[:2])."""
    picked: list[Path] = []
    seen: set[str] = set()
    base_count = 0
    extra_count = 0

    if base_ref_paths is not None or extra_ref_paths is not None:
        for rp in (base_ref_paths or []):
            if base_count >= 1:
                break
            if not rp:
                continue
            p = Path(rp)
            key = str(p)
            if p.is_file() and key not in seen:
                seen.add(key)
                picked.append(p)
                base_count += 1
        for rp in (extra_ref_paths or []):
            if extra_count >= 2:
                break
            if not rp:
                continue
            p = Path(rp)
            key = str(p)
            if p.is_file() and key not in seen:
                seen.add(key)
                picked.append(p)
                extra_count += 1
        return picked, base_count, extra_count

    for rp in (ref_paths or []):
        if len(picked) >= 3:
            break
        if not rp:
            continue
        p = Path(rp)
        key = str(p)
        if p.is_file() and key not in seen:
            seen.add(key)
            picked.append(p)
    if picked:
        base_count = 1
        extra_count = max(0, len(picked) - 1)
    return picked, base_count, extra_count


async def _api_vision_qa(
    image_path: Path,
    prompt: str,
    ref_paths: list[str] | None = None,
    rules: list[dict] | None = None,
    base_ref_paths: list[str] | None = None,
    extra_ref_paths: list[str] | None = None,
) -> dict[str, Any] | None:
    """Optional API vision check using enabled Gemini/OpenAI API keys (never Web ChatGPT)."""
    import httpx

    qa_sys = (
        "You are an animation art director performing strict Visual QA on a generated frame. "
        "Evaluate across 4 axes: "
        "(1) alignment with the target prompt/scene, "
        "(2) style and character consistency with the attached reference images (if any), "
        "(3) visual integrity (no deformed hands/faces, garbled text, watermarks, or extra borders), and "
        "(4) compliance with the project do/don't rules (if any). "
        "Rate overall quality from 0 to 10. "
        'Reply ONLY with JSON: {"score": 8.5, "issues": ["short Persian issue"], '
        '"hint": "short Persian hint", "fix_prompt": "concise English fix instruction if score < 8 else empty"}'
    )
    if ref_style_profile(base_ref_paths or ref_paths).get("is_white_bg_lineart"):
        qa_sys += (
            " For this white-background 2D hand-inked caricature project: sparse irregular black ink hatching is acceptable; "
            "penalize flat gray skin/background fills, soft pencil/graphite shading, color/sepia tint, dark backgrounds, "
            "and unwanted speech bubbles/text when none were requested."
        )
    b64 = _make_thumb_b64(image_path, max_side=512)
    selected_refs, base_cnt, extra_cnt = _select_qa_ref_paths(
        ref_paths=ref_paths,
        base_ref_paths=base_ref_paths,
        extra_ref_paths=extra_ref_paths,
    )
    ref_b64s: list[str] = []
    for rpath in selected_refs:
        try:
            ref_b64s.append(_make_thumb_b64(rpath, max_side=384))
        except Exception:
            continue

    rules_block = ""
    if rules:
        lines = [
            f"- {'DO' if str(r.get('type')) == 'do' else 'DO NOT'}: {str(r.get('text') or '').strip()}"
            for r in rules[:10]
            if str(r.get("text") or "").strip()
        ]
        if lines:
            rules_block = "\n\nProject rules:\n" + "\n".join(lines)

    clean_prompt = _truncate_prompt_preserving_directives(prompt)
    user_text = f"Target prompt:\n{clean_prompt}{rules_block}"
    if ref_b64s:
        if base_cnt and extra_cnt:
            user_text += (
                f"\n\n({len(ref_b64s)} reference image(s) follow the generated frame: "
                f"{base_cnt} base style ref + {extra_cnt} character/object ref(s).)"
            )
        else:
            user_text += f"\n\n({len(ref_b64s)} project reference image(s) follow the generated frame.)"

    gem_acct = db.one(
        "SELECT api_key FROM accounts WHERE kind='gemini' AND enabled=1 AND status='ok' "
        "AND TRIM(COALESCE(api_key,''))!='' ORDER BY priority, id LIMIT 1"
    )
    if gem_acct:
        try:
            from google import genai
            from ..providers.gemini_provider import GeminiAPIProvider, _DEPRECATED_TEXT_MODELS

            key = str(gem_acct["api_key"]).strip()
            model = str(db.get_setting("gemini_text_model") or "gemini-4-hydrogen").strip()
            if model in _DEPRECATED_TEXT_MODELS or model.startswith(("gemini-1.5-", "gemini-2.0-", "gemini-2.5-")):
                model = "gemini-4-hydrogen"
            parts: list[dict[str, Any]] = [
                {"type": "text", "text": user_text},
                {"type": "image", "mime_type": "image/jpeg", "data": b64},
            ]
            for rb in ref_b64s:
                parts.append({"type": "image", "mime_type": "image/jpeg", "data": rb})

            def _call_gemini_qa():
                client = genai.Client(api_key=key, http_options={"timeout": 25_000})
                return client.interactions.create(
                    model=model,
                    system_instruction=qa_sys,
                    input=parts,
                    generation_config={"temperature": 0.1},
                    store=False,
                )

            resp = await asyncio.to_thread(_call_gemini_qa)
            txt = GeminiAPIProvider._extract_text(resp)
            parsed = _parse_qa_json(txt)
            if parsed:
                parsed["provider"] = "gemini_vision"
                return parsed
        except Exception:
            # Fall back to OpenAI Vision (if configured) or local technical QA
            pass

    oai_acct = db.one(
        "SELECT api_key FROM accounts WHERE kind='api' AND enabled=1 AND status='ok' "
        "AND TRIM(COALESCE(api_key,''))!='' ORDER BY priority, id LIMIT 1"
    )
    if oai_acct:
        key = str(oai_acct["api_key"]).strip()
        model = str(db.get_setting("api_text_model") or "gpt-4.1-mini")
        content: list[dict[str, Any]] = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]
        for rb in ref_b64s:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{rb}"}})
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": qa_sys},
                {"role": "user", "content": content},
            ],
            "temperature": 0.1,
        }
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=payload,
            )
            if r.status_code == 200:
                data = r.json()
                txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                parsed = _parse_qa_json(txt)
                if parsed:
                    parsed["provider"] = "openai_vision"
                    return parsed
    return None


async def evaluate_image(
    image_id: int,
    image_path: Path,
    prompt: str,
    target_width: int = 1920,
    target_height: int = 1080,
    allow_api_vision: bool = True,
    project_id: int | None = None,
    plan_id: int | None = None,
    ref_paths: list[str] | None = None,
    base_ref_paths: list[str] | None = None,
    extra_ref_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Run local technical QA + optional reference-aware API vision QA, persisting result on `images`."""
    if project_id is None or plan_id is None:
        meta = db.one(
            "SELECT i.plan_id, e.project_id FROM images i "
            "JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id WHERE i.id=?",
            (int(image_id),),
        )
        if meta:
            if plan_id is None:
                plan_id = int(meta["plan_id"])
            if project_id is None:
                project_id = int(meta["project_id"])

    resolved_base: list[str] | None = list(base_ref_paths) if base_ref_paths is not None else None
    resolved_extra: list[str] | None = list(extra_ref_paths) if extra_ref_paths is not None else None
    resolved_refs = list(ref_paths) if ref_paths is not None else []
    if resolved_base is None and project_id is not None:
        try:
            from .. import skill_loader

            proj_base = list(skill_loader.get_refs(int(project_id)))
            if resolved_refs:
                base_set = {os.path.normcase(os.path.normpath(r)) for r in proj_base}
                resolved_base = [r for r in resolved_refs if os.path.normcase(os.path.normpath(r)) in base_set] or proj_base
                if resolved_extra is None:
                    resolved_extra = [r for r in resolved_refs if os.path.normcase(os.path.normpath(r)) not in base_set]
            else:
                resolved_base = proj_base
                resolved_refs = list(proj_base)
        except Exception:
            if not resolved_refs:
                resolved_refs = []
    elif not resolved_refs and (resolved_base or resolved_extra):
        resolved_refs = list(resolved_base or []) + [
            r for r in (resolved_extra or []) if r not in set(resolved_base or [])
        ]

    sibling_paths: list[str] = []
    if plan_id is not None:
        sib_rows = db.q(
            "SELECT path FROM images WHERE plan_id=? AND id!=? AND status='done' AND path IS NOT NULL",
            (int(plan_id), int(image_id)),
        )
        sibling_paths = [str(r["path"]) for r in sib_rows if r.get("path") and Path(r["path"]).is_file()]

    rules: list[dict] = []
    if project_id is not None:
        try:
            from . import memory

            rules = memory.retrieve_relevant_rules(int(project_id), prompt, "image", limit=10)
        except Exception:
            rules = db.q(
                "SELECT type, text FROM rules WHERE project_id=? AND enabled=1 AND scope IN ('image', 'both') "
                "ORDER BY weight DESC, id DESC LIMIT 10",
                (int(project_id),),
            )

    res = local_technical_qa(
        Path(image_path),
        target_width=target_width,
        target_height=target_height,
        ref_paths=resolved_base or resolved_refs,
        sibling_paths=sibling_paths,
    )
    if allow_api_vision and res["score"] >= 3.0 and Path(image_path).is_file():
        try:
            vis = await _api_vision_qa(
                Path(image_path),
                prompt,
                ref_paths=resolved_refs,
                rules=rules,
                base_ref_paths=resolved_base,
                extra_ref_paths=resolved_extra,
            )
            if vis:
                # Blend vision (75%) with technical check (25%)
                blended = round(max(0.0, min(10.0, (vis["score"] * 0.75) + (res["score"] * 0.25))), 1)
                combined_notes = vis["notes"] if not res["issues"] else f"{vis['notes']} | فنی: {res['notes']}"
                combined_fix = (vis.get("fix_hint") or res.get("fix_hint") or "").strip()
                res = {
                    "score": blended,
                    "notes": combined_notes,
                    "issues": list(dict.fromkeys(res["issues"] + vis["issues"])),
                    "provider": vis["provider"],
                    "fix_hint": combined_fix[:400],
                }
        except Exception:
            # Never fail QA when external vision API is unavailable.
            pass

    db.ex(
        "UPDATE images SET qa_score=?, qa_notes=?, qa_provider=?, qa_fix_hint=? WHERE id=?",
        (
            float(res["score"]),
            str(res["notes"])[:400],
            str(res["provider"]),
            str(res.get("fix_hint") or "")[:400],
            int(image_id),
        ),
    )
    return res
