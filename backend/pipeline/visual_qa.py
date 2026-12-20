"""Hybrid Visual QA (non-blocking local Pillow technical checks + optional API vision).

Never consumes Web ChatGPT quota: API vision runs only when an enabled Gemini or
OpenAI API account with a key is available, and falls back silently to local
technical QA on any error or timeout.
"""
from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path
from typing import Any

from .. import db


def local_technical_qa(image_path: Path, target_width: int = 1920, target_height: int = 1080) -> dict[str, Any]:
    """Fast, zero-cost Pillow check for corruption, resolution, aspect ratio, flatness, and blur."""
    p = Path(image_path)
    if not p.is_file():
        return {
            "score": 0.0,
            "notes": "فایل تصویر روی دیسک یافت نشد.",
            "issues": ["missing_file"],
            "provider": "local_tech",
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
    except Exception:
        return {
            "score": 0.0,
            "notes": "فایل تصویر خراب یا نامعتبر است.",
            "issues": ["corrupt_image"],
            "provider": "local_tech",
        }

    score = 9.0
    issues: list[str] = []
    notes_fa: list[str] = []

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

    final_score = round(max(0.0, min(10.0, score)), 1)
    summary = "؛ ".join(notes_fa) if notes_fa else f"کیفیت فنی عالی ({w}×{h})"
    return {
        "score": final_score,
        "notes": summary,
        "issues": issues,
        "provider": "local_tech",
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
        notes = "؛ ".join(str(x).strip() for x in issues if str(x).strip())
        if hint:
            notes = f"{notes} | پیشنهاد: {hint}" if notes else hint
        return {
            "score": round(max(0.0, min(10.0, sc)), 1),
            "notes": notes or "ارزیابی بینایی انجام شد.",
            "issues": [str(x) for x in issues],
        }
    except Exception:
        return None


async def _api_vision_qa(image_path: Path, prompt: str) -> dict[str, Any] | None:
    """Optional API vision check using enabled Gemini/OpenAI API keys (never Web ChatGPT)."""
    import httpx

    qa_sys = (
        "You are an animation art director performing quick Visual QA on a generated frame. "
        "Rate alignment with the target prompt, visual clarity, and absence of major defects from 0 to 10. "
        'Reply ONLY with JSON: {"score": 8.5, "issues": ["short Persian issue"], "hint": "short Persian hint"}'
    )
    b64 = _make_thumb_b64(image_path, max_side=512)
    clean_prompt = (prompt or "").strip()[:700]

    gem_acct = db.one(
        "SELECT api_key FROM accounts WHERE kind='gemini' AND enabled=1 AND status='ok' "
        "AND TRIM(COALESCE(api_key,''))!='' ORDER BY priority, id LIMIT 1"
    )
    if gem_acct:
        key = str(gem_acct["api_key"]).strip()
        model = str(db.get_setting("gemini_text_model") or "gemini-2.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        payload = {
            "contents": [{
                "parts": [
                    {"text": f"{qa_sys}\n\nTarget prompt:\n{clean_prompt}"},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                ]
            }],
            "generationConfig": {"temperature": 0.1},
        }
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(url, json=payload)
            if r.status_code == 200:
                data = r.json()
                txt = "".join(
                    part.get("text", "")
                    for cand in data.get("candidates", [])
                    for part in (cand.get("content") or {}).get("parts", [])
                )
                parsed = _parse_qa_json(txt)
                if parsed:
                    parsed["provider"] = "gemini_vision"
                    return parsed

    oai_acct = db.one(
        "SELECT api_key FROM accounts WHERE kind='api' AND enabled=1 AND status='ok' "
        "AND TRIM(COALESCE(api_key,''))!='' ORDER BY priority, id LIMIT 1"
    )
    if oai_acct:
        key = str(oai_acct["api_key"]).strip()
        model = str(db.get_setting("api_text_model") or "gpt-4.1-mini")
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": qa_sys},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Target prompt:\n{clean_prompt}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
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
) -> dict[str, Any]:
    """Run local technical QA + optional API vision QA, persisting result on `images`."""
    res = local_technical_qa(Path(image_path), target_width=target_width, target_height=target_height)
    if allow_api_vision and res["score"] >= 3.0 and Path(image_path).is_file():
        try:
            vis = await _api_vision_qa(Path(image_path), prompt)
            if vis:
                # Blend vision (75%) with technical check (25%)
                blended = round(max(0.0, min(10.0, (vis["score"] * 0.75) + (res["score"] * 0.25))), 1)
                combined_notes = vis["notes"] if not res["issues"] else f"{vis['notes']} | فنی: {res['notes']}"
                res = {
                    "score": blended,
                    "notes": combined_notes,
                    "issues": list(dict.fromkeys(res["issues"] + vis["issues"])),
                    "provider": vis["provider"],
                }
        except Exception:
            # Never fail QA when external vision API is unavailable.
            pass

    db.ex(
        "UPDATE images SET qa_score=?, qa_notes=?, qa_provider=? WHERE id=?",
        (float(res["score"]), str(res["notes"])[:400], str(res["provider"]), int(image_id)),
    )
    return res
