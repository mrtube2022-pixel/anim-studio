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


_mono_ref_cache: dict[tuple[tuple[str, int], ...], bool] = {}


def measure_color_saturation(rgb_img) -> tuple[float, float]:
    """Return (mean_saturation_0_255, pct_colored_pixels_0_100) for an RGB PIL image."""
    hsv = rgb_img.resize((256, 256)).convert("HSV")
    raw = list(hsv.get_flattened_data()) if hasattr(hsv, "get_flattened_data") else list(hsv.getdata())
    if not raw:
        return 0.0, 0.0
    total = len(raw)
    s_sum = 0
    colored = 0
    for px in raw:
        s = px[1]
        v = px[2]
        s_sum += s
        if s > 45 and v > 35:
            colored += 1
    return (s_sum / total), (100.0 * colored / total)


def is_monochrome_ref_set(ref_paths: list[str] | None) -> bool:
    """True when at least one valid ref exists and all inspected project refs (up to 3) are monochrome B&W."""
    if not ref_paths:
        return False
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
        return False
    cache_key = tuple(valid)
    cached = _mono_ref_cache.get(cache_key)
    if cached is not None:
        return cached
    from PIL import Image

    all_mono = True
    for rpath, _ in valid:
        try:
            with Image.open(rpath) as rim:
                mean_s, pct_colored = measure_color_saturation(rim.convert("RGB"))
            if mean_s >= 8.0 or pct_colored >= 2.5:
                all_mono = False
                break
        except Exception:
            all_mono = False
            break
    if len(_mono_ref_cache) > 128:
        _mono_ref_cache.clear()
    _mono_ref_cache[cache_key] = all_mono
    return all_mono


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _has_letterbox_borders(gray_img) -> bool:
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
    top_std = float((ImageStat.Stat(gray_img.crop((0, 0, w, strip_h))).stddev or [0.0])[0])
    bot_std = float((ImageStat.Stat(gray_img.crop((0, h - strip_h, w, h))).stddev or [0.0])[0])
    if top_std < 4.0 and bot_std < 4.0:
        return True
    left_std = float((ImageStat.Stat(gray_img.crop((0, 0, strip_w, h))).stddev or [0.0])[0])
    right_std = float((ImageStat.Stat(gray_img.crop((w - strip_w, 0, w, h))).stddev or [0.0])[0])
    return left_std < 4.0 and right_std < 4.0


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
            rgb = im.convert("RGB")
            gray = rgb.convert("L")
            g_stat = ImageStat.Stat(gray)
            stddev = float(g_stat.stddev[0]) if g_stat.stddev else 0.0
            edges = gray.filter(ImageFilter.FIND_EDGES)
            e_stat = ImageStat.Stat(edges)
            edge_mean = float(e_stat.mean[0]) if e_stat.mean else 0.0
            has_borders = _has_letterbox_borders(gray)
            my_hash = _dhash_bits(gray) if sibling_paths else 0
            drift = _ref_palette_drift(rgb, ref_paths) if ref_paths else 0.0
            mono_project = is_monochrome_ref_set(ref_paths) if ref_paths else False
            img_mean_s, img_pct_colored = measure_color_saturation(rgb) if mono_project else (0.0, 0.0)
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

    if mono_project and (img_pct_colored > 3.5 or img_mean_s > 12.0):
        score -= 4.5
        issues.append("color_in_monochrome_project")
        notes_fa.append("تصویر رنگی شده در حالی که رفرنس‌های پروژه سیاه‌وسفید هستند")
        fix_hints.append(
            "Strictly black-and-white monochrome ink line art on a pure white background matching the project reference images; remove all colors completely."
        )

    if ref_paths and drift > 115.0:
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
        rgb = im.convert("RGB")
        rgb.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=80)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_qa_json(text: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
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
