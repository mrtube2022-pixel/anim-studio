"""Stage 5 AI Video Generation (Gemini Omni / Custom HTTP / Mock) & Guided Web Launcher."""
from __future__ import annotations

import asyncio
import base64
import mimetypes
import re
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .. import config, db
from ..providers import web_provider
from . import storage

ALLOWED_VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi")
VALID_VIDEO_PROVIDERS = ("gemini", "custom_http", "mock")
VALID_VIDEO_RESOLUTIONS = ("360p", "720p", "1080p")
VALID_VIDEO_ASPECT_RATIOS = ("16:9", "9:16")

# Minimal valid ISO BMFF MP4 header stub for offline/mock testing.
MOCK_MP4_BYTES = (
    b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41"
    b"\x00\x00\x00\x08free"
    b"\x00\x00\x00\x08mdat"
)


class VideoGenError(RuntimeError):
    """Sanitized video generation / web launcher error."""


def _redact_secrets(msg: str, active_key: str = "") -> str:
    """Redact API keys, OAuth tokens, Bearer headers, and sensitive query params."""
    text = str(msg or "")
    if not text:
        return ""
    key = (active_key or "").strip()
    if key and len(key) >= 4:
        text = text.replace(key, "[REDACTED_KEY]")
    text = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED_KEY]", text)
    text = re.sub(r"AQ\.[0-9A-Za-z_\-]{20,}", "[REDACTED_KEY]", text)
    text = re.sub(r"ya29\.[0-9A-Za-z_\-]+", "[REDACTED_TOKEN]", text)
    text = re.sub(r"Bearer\s+\S+", "Bearer [REDACTED_TOKEN]", text, flags=re.IGNORECASE)
    text = re.sub(
        r"([?&](?:key|api_key|apiKey|token|access_token|auth|signature)=)[^&\s\"'<>()]+",
        r"\1[REDACTED]",
        text,
        flags=re.IGNORECASE,
    )
    return text.strip()


def validate_http_url(url: str) -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("آدرس سایت باید یک لینک معتبر http:// یا https:// باشد.")
    return raw


def move_to_old(path: Path, expected_parent: Path | None = None) -> Path | None:
    """Safely move an existing file inside Plan_XX into Plan_XX/old/."""
    try:
        if not path or not path.is_file():
            return None
        resolved = path.resolve()
        if expected_parent is not None and resolved.parent != expected_parent.resolve():
            return None
        old_dir = resolved.parent / "old"
        old_dir.mkdir(parents=True, exist_ok=True)
        dst = old_dir / f"{resolved.stem}_{datetime.now():%H%M%S}_{uuid.uuid4().hex[:4]}{resolved.suffix}"
        shutil.move(str(resolved), str(dst))
        return dst
    except Exception:
        return None


def _allocate_video_row(
    plan_id: int,
    source_image_id: int | None,
    source_type: str,
    provider_name: str,
    prompt: str,
    status: str = "running",
    selected: int = 0,
    duration_sec: float | None = None,
) -> tuple[int, int]:
    """Atomically allocate the next per-plan video idx and insert a plan_videos row."""
    with db._lock:
        c = db.conn()
        row = c.execute(
            "SELECT COALESCE(MAX(idx), 0) + 1 AS next_idx FROM plan_videos WHERE plan_id=?",
            (plan_id,),
        ).fetchone()
        idx = int(row["next_idx"])
        now_ts = db.now()
        cur = c.execute(
            "INSERT INTO plan_videos("
            "plan_id, idx, source_image_id, source_type, provider_name, prompt, path, status, selected, duration_sec, error, created_at, updated_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                plan_id,
                idx,
                source_image_id,
                source_type,
                provider_name,
                prompt,
                None,
                status,
                selected,
                duration_sec,
                None,
                now_ts,
                now_ts,
            ),
        )
        c.commit()
        return int(cur.lastrowid), idx


def _mark_selected_locked(plan_id: int, video_id: int, path: Path, duration_sec: float | None = None) -> dict:
    with db._lock:
        c = db.conn()
        c.execute("UPDATE plan_videos SET selected=0 WHERE plan_id=?", (plan_id,))
        c.execute(
            "UPDATE plan_videos SET status='done', path=?, selected=1, duration_sec=?, error=NULL, updated_at=? WHERE id=?",
            (str(path), duration_sec, db.now(), video_id),
        )
        c.commit()
    return db.one("SELECT * FROM plan_videos WHERE id=?", (video_id,)) or {}


def save_uploaded_video(
    plan: dict,
    episode: dict,
    filename: str,
    raw_bytes: bytes,
    source_image_id: int | None = None,
    provider_name: str = "manual",
    prompt: str = "",
) -> dict:
    """Persist an uploaded/manual video clip into Plan_XX/video_{idx}{ext} and select it."""
    if not raw_bytes:
        raise ValueError("فایل ویدیو خالی است.")
    ext = Path(filename or "video.mp4").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise ValueError("فرمت ویدیو پشتیبانی نمی‌شود (mp4, mov, webm, mkv, avi مجاز است).")
    folder = (episode.get("folder") or "").strip()
    if not folder:
        raise ValueError("پوشه خروجی این قسمت مشخص نیست.")

    pdir = storage.plan_dir(folder, int(plan["number"]))
    pdir.mkdir(parents=True, exist_ok=True)

    vid, idx = _allocate_video_row(
        plan_id=int(plan["id"]),
        source_image_id=source_image_id,
        source_type="manual",
        provider_name=(provider_name or "manual").strip() or "manual",
        prompt=(prompt or "").strip(),
        status="running",
        selected=0,
    )
    out_path = pdir / f"video_{idx}{ext}"
    if out_path.exists():
        move_to_old(out_path, pdir)
    try:
        out_path.write_bytes(raw_bytes)
    except Exception as e:
        db.ex("UPDATE plan_videos SET status='failed', error=?, updated_at=? WHERE id=?", (_redact_secrets(str(e))[:500], db.now(), vid))
        raise

    return _mark_selected_locked(int(plan["id"]), vid, out_path)


def _resolve_source_image(plan_id: int, source_image_id: int | None) -> dict | None:
    if source_image_id is not None:
        im = db.one("SELECT * FROM images WHERE id=? AND plan_id=?", (int(source_image_id), plan_id))
        if not im or im.get("status") != "done" or not im.get("path") or not Path(im["path"]).is_file():
            raise ValueError("تصویر مرجع انتخاب‌شده یافت نشد یا هنوز تکمیل نشده است.")
        return im
    imgs = db.q(
        "SELECT * FROM images WHERE plan_id=? AND status='done' AND path IS NOT NULL "
        "ORDER BY CASE WHEN review='approved' THEN 0 ELSE 1 END, idx, id",
        (plan_id,),
    )
    for im in imgs:
        if im.get("path") and Path(im["path"]).is_file():
            return im
    return None


def _resolve_gemini_video_key(settings: dict[str, Any]) -> str:
    direct = str(settings.get("video_api_key") or "").strip()
    if direct:
        return direct
    active_id = settings.get("active_account_gemini")
    if active_id is not None:
        acct = db.one("SELECT api_key FROM accounts WHERE id=? AND kind='gemini' AND enabled=1", (int(active_id),))
        if acct and (acct.get("api_key") or "").strip():
            return str(acct["api_key"]).strip()
    acct = db.one(
        "SELECT api_key FROM accounts WHERE kind='gemini' AND enabled=1 AND TRIM(COALESCE(api_key,''))!='' ORDER BY priority, id LIMIT 1"
    )
    if acct and (acct.get("api_key") or "").strip():
        return str(acct["api_key"]).strip()
    raise ValueError("کلید Gemini API برای تولید ویدیو تنظیم نشده است. کلید را در تنظیمات ویدیو وارد کنید یا یک اکانت Gemini فعال اضافه نمایید.")


def _extract_gemini_video_ref(resp: Any) -> tuple[Any, bytes | None]:
    out_vid = getattr(resp, "output_video", None)
    if out_vid is not None:
        data = getattr(out_vid, "data", None)
        if data:
            raw = bytes(data) if isinstance(data, (bytes, bytearray)) else base64.b64decode(data)
            return out_vid, raw
        if getattr(out_vid, "uri", None) or getattr(out_vid, "name", None):
            return out_vid, None

    for step in reversed(getattr(resp, "steps", None) or []):
        if getattr(step, "type", None) != "model_output":
            continue
        for item in reversed(getattr(step, "content", None) or []):
            if getattr(item, "type", None) == "video":
                data = getattr(item, "data", None)
                if data:
                    raw = bytes(data) if isinstance(data, (bytes, bytearray)) else base64.b64decode(data)
                    return item, raw
                if getattr(item, "uri", None) or getattr(item, "name", None):
                    return item, None
    return None, None


def _poll_file_active_sync(client: Any, file_name: str, max_attempts: int = 40, poll_interval: float = 2.0, max_timeout: float = 180.0) -> Any:
    start = time.monotonic()
    for _ in range(max_attempts):
        if time.monotonic() - start > max_timeout:
            raise TimeoutError(f"مهلت پردازش فایل مرجع ({file_name}) در Gemini به پایان رسید.")
        fobj = client.files.get(name=file_name)
        state = getattr(fobj, "state", None)
        state_name = state.name if hasattr(state, "name") else str(state or "").upper()
        if state_name == "ACTIVE" or state_name.endswith(".ACTIVE"):
            return fobj
        if state_name == "FAILED" or state_name.endswith(".FAILED"):
            raise RuntimeError(f"پردازش فایل مرجع ({file_name}) در Gemini ناموفق بود.")
        time.sleep(poll_interval)
    raise TimeoutError(f"فایل مرجع ({file_name}) پس از {max_attempts} بار بررسی آماده نشد.")


async def _generate_via_gemini(
    key: str,
    model: str,
    prompt: str,
    source_image_path: Path | None,
    duration_sec: int,
    resolution: str,
    aspect_ratio: str,
) -> bytes:
    from google import genai

    client = genai.Client(api_key=key, http_options={"timeout": 600_000})
    parts: list[dict[str, Any]] = []
    if source_image_path and source_image_path.is_file():
        mime_type, _ = mimetypes.guess_type(str(source_image_path))
        if not mime_type or not mime_type.startswith("image/"):
            mime_type = "image/png"
        uploaded = await asyncio.to_thread(lambda: client.files.upload(file=str(source_image_path)))
        file_name = getattr(uploaded, "name", None)
        if file_name:
            active_file = await asyncio.to_thread(lambda: _poll_file_active_sync(client, file_name))
        else:
            active_file = uploaded
        file_uri = getattr(active_file, "uri", None) or getattr(uploaded, "uri", None)
        ret_mime = getattr(active_file, "mime_type", None) or getattr(uploaded, "mime_type", None) or mime_type
        if not file_uri:
            raise RuntimeError("آپلود تصویر مرجع آدرس معتبری برنگرداند.")
        parts.append({"type": "image", "uri": file_uri, "mime_type": ret_mime})

    parts.append({"type": "text", "text": prompt})

    resp = await asyncio.to_thread(
        lambda: client.interactions.create(
            model=model,
            input=parts,
            response_format={
                "type": "video",
                "delivery": "uri",
                "aspect_ratio": aspect_ratio,
                "duration": f"{duration_sec}s",
                "resolution": resolution,
            },
        )
    )
    vid_ref, inline_bytes = _extract_gemini_video_ref(resp)
    if inline_bytes:
        return inline_bytes
    if vid_ref is None:
        raise RuntimeError("پاسخ Gemini خروجی ویدیو نداشت.")
    download_target = getattr(vid_ref, "uri", None) or vid_ref
    downloaded = await asyncio.to_thread(lambda: client.files.download(file=download_target))
    if isinstance(downloaded, (bytes, bytearray)):
        raw = bytes(downloaded)
    elif hasattr(downloaded, "read"):
        raw = downloaded.read()
    else:
        raw = bytes(downloaded or b"")
    if not raw:
        raise RuntimeError("فایل ویدیوی دانلودشده از Gemini خالی است.")
    return raw


async def _generate_via_custom_http(
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    source_image_path: Path | None,
    duration_sec: int,
    resolution: str,
    aspect_ratio: str,
) -> bytes:
    url = validate_http_url(base_url)
    img_b64: str | None = None
    img_mime: str | None = None
    if source_image_path and source_image_path.is_file():
        img_mime, _ = mimetypes.guess_type(str(source_image_path))
        if not img_mime or not img_mime.startswith("image/"):
            img_mime = "image/png"
        img_b64 = base64.b64encode(source_image_path.read_bytes()).decode("ascii")

    payload = {
        "prompt": prompt,
        "model": model,
        "duration_sec": duration_sec,
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
        "image_base64": img_b64,
        "image_mime": img_mime,
    }
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    async with httpx.AsyncClient(timeout=600.0) as client:
        r = await client.post(url, json=payload, headers=headers)
        r.raise_for_status()
        ctype = (r.headers.get("content-type") or "").lower()
        if "application/json" not in ctype and (ctype.startswith("video/") or ctype.startswith("application/octet-stream") or not ctype):
            if not r.content:
                raise RuntimeError("پاسخ سرویس ویدیو خالی است.")
            return r.content
        data = r.json()
        b64 = data.get("video_base64") or data.get("b64") or data.get("data")
        if isinstance(b64, str) and b64.strip():
            return base64.b64decode(b64)
        video_url = data.get("video_url") or data.get("url")
        if isinstance(video_url, str) and video_url.strip():
            dl_url = validate_http_url(video_url)
            r2 = await client.get(dl_url, headers=headers)
            r2.raise_for_status()
            if not r2.content:
                raise RuntimeError("فایل ویدیو از آدرس برگشتی خالی است.")
            return r2.content
        raise RuntimeError("پاسخ JSON سرویس ویدیو فاقد video_base64 یا video_url بود.")


def build_video_prompt(plan: dict, project_id: int = 1) -> str:
    """Build a style-locked, Persian-text-safe I2V prompt (including +1s edit-handle guidance)."""
    import math
    import re

    base_prompt = (plan.get("prompt_en") or "").strip() or (plan.get("frame_text") or "").strip()
    vnote = (plan.get("video_note") or "").strip()
    parts: list[str] = []
    if base_prompt and vnote:
        parts.append(f"{base_prompt} — Motion: {vnote}")
    elif vnote:
        parts.append(vnote)
    else:
        parts.append(base_prompt or (plan.get("narration") or "").strip())

    try:
        from .. import skill_loader
        from . import visual_qa

        if visual_qa.ref_style_profile(skill_loader.get_refs(project_id)).get("is_white_bg_lineart"):
            parts.append("2D hand-drawn black ink line animation on flat solid white background; preserve exact line style, zero color, zero gray fill, no 3D rendering.")
    except Exception:
        pass

    combined_src = f"{base_prompt} {vnote}"
    if re.search(r"[\"«»'][^\"«»']*[\u0600-\u06ff][^\"«»']*[\"«»']", combined_src):
        parts.append("Keep all quoted Persian text sharp, static, and undistorted with properly connected right-to-left letters.")

    s_sec = plan.get("start_sec")
    e_sec = plan.get("end_sec")
    if s_sec is not None and e_sec is not None and float(e_sec) > float(s_sec):
        target_sec = max(2, math.ceil((float(e_sec) - float(s_sec)) + 1.0 - 0.05))
        preset = 10 if target_sec > 6 else 6
        parts.append(f"[Target duration: ~{target_sec}s (+1s edit handle); Grok preset: {preset}s.]")
    return " ".join(p for p in parts if p).strip()


async def generate_plan_video(
    plan_id: int,
    prompt: str | None = None,
    source_image_id: int | None = None,
    duration_sec: int | None = None,
    resolution: str | None = None,
    aspect_ratio: str | None = None,
) -> dict:
    """Generate a video clip for a plan using the configured Video API provider."""
    plan = db.one("SELECT * FROM plans WHERE id=?", (int(plan_id),))
    if not plan:
        raise LookupError("پلان یافت نشد")
    ep = db.one("SELECT * FROM episodes WHERE id=?", (int(plan["episode_id"]),))
    if not ep:
        raise LookupError("قسمت یافت نشد")
    folder = (ep.get("folder") or "").strip()
    if not folder:
        raise ValueError("پوشه خروجی این قسمت مشخص نیست.")

    source_image = _resolve_source_image(int(plan_id), source_image_id)
    source_image_path = Path(source_image["path"]) if source_image and source_image.get("path") else None

    explicit_prompt = (prompt or "").strip()
    if explicit_prompt:
        final_prompt = explicit_prompt
    else:
        final_prompt = build_video_prompt(plan, project_id=int(ep.get("project_id") or 1))
    if not final_prompt:
        raise ValueError("پرامپت ویدیو خالی است.")

    s = db.get_settings()
    provider = str(s.get("video_api_provider") or "gemini").strip().lower()
    if provider not in VALID_VIDEO_PROVIDERS:
        provider = "gemini"
    model = str(s.get("video_api_model") or "gemini-omni-1.2-flash").strip() or "gemini-omni-1.2-flash"
    dur = max(3, min(15, int(duration_sec if duration_sec is not None else (s.get("video_duration_sec") or 5))))
    res = str(resolution or s.get("video_resolution") or "720p").strip().lower()
    if res not in VALID_VIDEO_RESOLUTIONS:
        res = "720p"
    proj = db.get_project(int(ep.get("project_id") or 1))
    proj_ar: str | None = None
    if proj:
        pw = int(proj.get("width") or 0)
        ph = int(proj.get("height") or 0)
        if ph > pw > 0:
            proj_ar = "9:16"
    ar = str(aspect_ratio or proj_ar or s.get("video_aspect_ratio") or "16:9").strip()
    if ar not in VALID_VIDEO_ASPECT_RATIOS:
        ar = "16:9"

    pdir = storage.plan_dir(folder, int(plan["number"]))
    pdir.mkdir(parents=True, exist_ok=True)

    vid, idx = _allocate_video_row(
        plan_id=int(plan["id"]),
        source_image_id=int(source_image["id"]) if source_image else None,
        source_type="api",
        provider_name=provider,
        prompt=final_prompt,
        status="running",
        selected=0,
        duration_sec=float(dur),
    )
    out_path = pdir / f"video_{idx}.mp4"
    if out_path.exists():
        move_to_old(out_path, pdir)

    active_key = str(s.get("video_api_key") or "").strip()
    try:
        if provider == "mock":
            video_bytes = MOCK_MP4_BYTES
        elif provider == "gemini":
            active_key = _resolve_gemini_video_key(s)
            video_bytes = await _generate_via_gemini(
                key=active_key,
                model=model,
                prompt=final_prompt,
                source_image_path=source_image_path,
                duration_sec=dur,
                resolution=res,
                aspect_ratio=ar,
            )
        elif provider == "custom_http":
            base_url = str(s.get("video_api_base_url") or "").strip()
            video_bytes = await _generate_via_custom_http(
                base_url=base_url,
                api_key=active_key,
                model=model,
                prompt=final_prompt,
                source_image_path=source_image_path,
                duration_sec=dur,
                resolution=res,
                aspect_ratio=ar,
            )
        else:
            raise ValueError(f"سرویس‌دهنده ویدیو نامعتبر است: {provider}")

        out_path.write_bytes(video_bytes)
        return _mark_selected_locked(int(plan["id"]), vid, out_path, duration_sec=float(dur))
    except Exception as e:
        safe_msg = _redact_secrets(str(e) or e.__class__.__name__, active_key)[:500]
        db.ex(
            "UPDATE plan_videos SET status='failed', error=?, updated_at=? WHERE id=?",
            (safe_msg, db.now(), vid),
        )
        raise VideoGenError(safe_msg) from e


def video_cdp_port_for(vacct: dict) -> int:
    return 9750 + (int(vacct["id"]) % 200)


async def open_video_site(
    site_id: str | None = None,
    custom_url: str | None = None,
    account_id: int | None = None,
    video_account_id: int | None = None,
) -> dict:
    """Open a video generation website (Flow / Seedance / custom) in a persistent Chrome profile."""
    s = db.get_settings()

    if custom_url and custom_url.strip():
        target_url = validate_http_url(custom_url)
    else:
        sites = s.get("video_web_sites") or []
        chosen_id = (site_id or s.get("video_active_site_id") or "").strip()
        match = next((item for item in sites if isinstance(item, dict) and item.get("id") == chosen_id), None)
        if not match and sites:
            match = next((item for item in sites if isinstance(item, dict) and item.get("url")), None)
        raw_url = (match or {}).get("url") or "https://labs.google/fx/tools/flow"
        target_url = validate_http_url(str(raw_url))

    acct = None
    # 1. Prefer dedicated isolated video_accounts table
    cand_vid_id = video_account_id if video_account_id is not None else s.get("video_active_account_id")
    if cand_vid_id is not None:
        vacct = db.one("SELECT * FROM video_accounts WHERE id=?", (int(cand_vid_id),))
        if vacct:
            pdir = (vacct.get("profile_dir") or "").strip() or str(config.PROFILES_DIR / f"video_acct_{vacct['id']}")
            acct = {
                "id": int(vacct["id"]),
                "name": vacct["name"],
                "profile_dir": pdir,
                "cdp_port": video_cdp_port_for(vacct),
            }
            db.ex("UPDATE video_accounts SET last_used=? WHERE id=?", (db.now(), int(vacct["id"])))

    # 2. Legacy fallback: explicit web account_id if provided
    if not acct:
        cand_acct_id = account_id if account_id is not None else s.get("video_web_account_id")
        if cand_acct_id is not None:
            acct = db.one("SELECT * FROM accounts WHERE id=? AND kind='web'", (int(cand_acct_id),))

    # 3. Dedicated default Video Studio profile
    if not acct:
        acct = {
            "id": 499,
            "name": "Video Studio",
            "profile_dir": str(config.PROFILES_DIR / "video_web"),
        }

    profile = web_provider._resolve_profile_dir(acct)
    probe_port = web_provider._read_devtools_port(profile) or web_provider.cdp_port_for(acct)
    already = await web_provider._cdp_alive(probe_port)

    port = await web_provider.ensure_browser_running(acct, s, open_url=target_url, headless=False)
    if already:
        new_tab_url = f"http://127.0.0.1:{port}/json/new?{quote(target_url, safe='')}"
        async with httpx.AsyncClient(timeout=5.0) as client:
            try:
                r = await client.put(new_tab_url)
                if r.status_code >= 400:
                    await client.get(new_tab_url)
            except Exception:
                await client.get(new_tab_url)

    return {
        "ok": True,
        "url": target_url,
        "port": port,
        "profile_name": acct["name"],
    }
