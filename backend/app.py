"""FastAPI app: REST API + serves the built React frontend."""
from __future__ import annotations

import asyncio
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, imaging, mcp_server, skill_loader
from .config import COVERS_DIR, DATA_DIR, DB_PATH, FONTS_DIR, FRONTEND_DIST, PLACEHOLDER, PROFILES_DIR, PROMPT_FILE, REFS_DIR, ROOT, SAMPLE_IMAGES_DIR, SAMPLES_DIR
from .pipeline import audio_align, decoupage, excel_io, premiere, storage, video_gen
from .pipeline.prompt import add_feedback_rule, build_image_prompt
from .pipeline.queue import (
    NoAccount,
    QueuePaused,
    _norm_asset_key,
    _normalize_match_text,
    enqueue_episode,
    enqueue_regenerate,
    runner,
    select_plan_characters,
)
from .providers import account_pool as pool

LOAD_REPORT: dict = {}
SERVER_STARTED_AT: float = time.time()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.conn()
    db.backup_db()
    LOAD_REPORT.update(skill_loader.ensure_defaults())
    runner.recover_stale_jobs()
    if not os.environ.get("DECOUPAGE_TEST_MODE"):
        from . import diag_log

        diag_log.record_startup_snapshot()
    runner.start()
    if not os.environ.get("DECOUPAGE_TEST_MODE"):
        for row in db.q("SELECT id, audio_path FROM episodes WHERE audio_align_status='running'"):
            ap_str = (row.get("audio_path") or "").strip()
            has_plan = db.one("SELECT id FROM plans WHERE episode_id=? LIMIT 1", (row["id"],))
            if ap_str and Path(ap_str).is_file() and has_plan:
                _schedule_audio_alignment(int(row["id"]))
            else:
                db.ex("UPDATE episodes SET audio_align_status='', audio_align_error='' WHERE id=?", (row["id"],))
    yield
    await runner.reset_providers()


app = FastAPI(title="Anim Studio", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def err(msg: str, code: int = 400):
    raise HTTPException(status_code=code, detail=msg)


VALID_DIRECTING_STYLES = ("literal", "balanced", "ironic", "smart")
VALID_PROVIDERS = ("web", "api", "gemini", "mock")


def _clean_style(v: Optional[str], fallback: str = "balanced") -> str:
    return v if v in VALID_DIRECTING_STYLES else fallback


def _clean_provider(v: Optional[str]) -> str | None:
    s = (v or "").strip()
    if not s:
        return None
    if s not in VALID_PROVIDERS:
        err("موتور انتخاب‌شده نامعتبر است")
    return s


def _clean_premiere_audio_mode(val: str | None) -> str:
    return "trim_to_video" if str(val or "").strip().lower() == "trim_to_video" else "full"


# ---- projects --------------------------------------------------------------
class ProjectIn(BaseModel):
    name: str
    description: Optional[str] = ""
    english_slug: Optional[str] = None
    aspect_ratio: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    output_dir: Optional[str] = None
    images_per_plan: Optional[int] = None
    crop_16_9: Optional[bool] = True
    words_per_sec: Optional[float] = None
    allowed_accounts: Optional[list[int]] = None
    directing_style: Optional[str] = "balanced"
    style_auto_grow: Optional[bool] = True
    text_provider: Optional[str] = None
    image_provider: Optional[str] = None
    premiere_audio_mode: Optional[str] = None
    clone_from_id: Optional[int] = None


class ProjectUpdateIn(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    english_slug: Optional[str] = None
    aspect_ratio: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    output_dir: Optional[str] = None
    images_per_plan: Optional[int] = None
    crop_16_9: Optional[bool] = None
    words_per_sec: Optional[float] = None
    allowed_accounts: Optional[list[int]] = None
    directing_style: Optional[str] = None
    style_auto_grow: Optional[bool] = None
    text_provider: Optional[str] = None
    image_provider: Optional[str] = None
    premiere_audio_mode: Optional[str] = None


def _project_summary(p: dict) -> dict:
    pid = p["id"]
    stats = db.one(
        "SELECT COUNT(*) AS episode_count, "
        "SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) AS running_count, "
        "SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) AS done_count "
        "FROM episodes WHERE project_id=?",
        (pid,),
    ) or {}
    rc = db.one("SELECT COUNT(*) AS n FROM rules WHERE project_id=? AND enabled=1", (pid,)) or {}
    sc = db.one("SELECT COUNT(*) AS n FROM episode_samples WHERE project_id=?", (pid,)) or {}
    refs = db.q("SELECT id,slot,path_or_text FROM assets WHERE kind='ref' AND active=1 AND project_id=? ORDER BY slot", (pid,))
    valid_refs = [
        {"slot": r["slot"], "url": f"/api/assets/ref/{r['slot']}?project_id={pid}&v={r['id']}"}
        for r in refs
        if Path(r["path_or_text"]).exists()
    ]
    has_prompt = bool(skill_loader.get_prompt(pid))

    cover_url: str | None = None
    cover_source = "none"
    cp = p.get("cover_path")
    if cp and Path(cp).is_file():
        cover_url = f"/api/projects/{pid}/cover?v={int(Path(cp).stat().st_mtime)}"
        cover_source = "custom"
    else:
        latest_img = db.one(
            "SELECT i.id, i.version, i.path FROM images i "
            "JOIN plans pl ON pl.id=i.plan_id JOIN episodes e ON e.id=pl.episode_id "
            "WHERE e.project_id=? AND i.status='done' AND i.path IS NOT NULL "
            "ORDER BY i.id DESC LIMIT 1",
            (pid,),
        )
        if latest_img and latest_img.get("path") and Path(latest_img["path"]).is_file():
            cover_url = f"/api/images/{latest_img['id']}/file?v={latest_img['version']}"
            cover_source = "latest_image"
        elif valid_refs:
            cover_url = valid_refs[0]["url"]
            cover_source = "ref"

    return {
        **p,
        "episode_count": int(stats.get("episode_count") or 0),
        "running_count": int(stats.get("running_count") or 0),
        "done_count": int(stats.get("done_count") or 0),
        "rule_count": int(rc.get("n") or 0),
        "sample_count": int(sc.get("n") or 0),
        "has_style_playbook": bool((p.get("style_playbook") or "").strip()),
        "style_playbook_enabled": bool(p.get("style_playbook_enabled", True)),
        "cover_url": cover_url,
        "cover_source": cover_source,
        "has_prompt": has_prompt,
        "refs": valid_refs,
    }


def _require_project(pid: int) -> dict:
    p = db.get_project(pid)
    if not p:
        err("پروژه یافت نشد", 404)
    return p


@app.get("/api/projects")
def list_projects():
    return [_project_summary(p) for p in db.list_projects()]


@app.get("/api/projects/{pid}")
def get_project(pid: int):
    return _project_summary(_require_project(pid))


@app.post("/api/projects")
def create_project(body: ProjectIn):
    name = body.name.strip()
    if not name:
        err("نام پروژه را وارد کنید")
    s = db.get_settings()
    out_dir = (body.output_dir or "").strip() or str(ROOT / "output" / storage.safe_name(name))
    try:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        err(f"مسیر پوشه خروجی معتبر نیست: {e}")
    ipp = max(1, min(4, int(body.images_per_plan if body.images_per_plan is not None else s.get("images_per_plan", 2))))
    crop = 1 if (body.crop_16_9 if body.crop_16_9 is not None else bool(s.get("crop_16_9", True))) else 0
    wps = max(0.5, min(10.0, float(body.words_per_sec if body.words_per_sec is not None else s.get("words_per_sec", 2.5))))
    allowed = [int(x) for x in (body.allowed_accounts or [])]
    style = _clean_style(body.directing_style)
    t_prov = _clean_provider(body.text_provider)
    i_prov = _clean_provider(body.image_provider)
    en_slug = storage.slugify_english((body.english_slug or "").strip() or name, fallback="project")
    ar, w, h = imaging.resolve_dimensions(body.aspect_ratio, body.width, body.height)
    auto_grow = 1 if (body.style_auto_grow if body.style_auto_grow is not None else True) else 0
    prem_audio_mode = _clean_premiere_audio_mode(body.premiere_audio_mode)
    pid = db.ex(
        "INSERT INTO projects(name,description,english_slug,aspect_ratio,width,height,output_dir,images_per_plan,crop_16_9,words_per_sec,allowed_accounts,directing_style,style_auto_grow,text_provider,image_provider,premiere_audio_mode,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (name, (body.description or "").strip(), en_slug, ar, w, h, out_dir, ipp, crop, wps, json.dumps(allowed), style, auto_grow, t_prov, i_prov, prem_audio_mode, db.now()),
    )
    if body.clone_from_id:
        src_id = int(body.clone_from_id)
        src_proj = _require_project(src_id)
        if body.premiere_audio_mode is None and src_proj.get("premiere_audio_mode"):
            db.ex(
                "UPDATE projects SET premiere_audio_mode=? WHERE id=?",
                (_clean_premiere_audio_mode(src_proj.get("premiere_audio_mode")), pid),
            )
        if not t_prov and src_proj.get("text_provider"):
            db.ex("UPDATE projects SET text_provider=? WHERE id=?", (src_proj["text_provider"], pid))
        if not i_prov and src_proj.get("image_provider"):
            db.ex("UPDATE projects SET image_provider=? WHERE id=?", (src_proj["image_provider"], pid))
        if body.aspect_ratio is None and body.width is None and body.height is None:
            db.ex(
                "UPDATE projects SET aspect_ratio=?, width=?, height=? WHERE id=?",
                (src_proj.get("aspect_ratio") or "16:9", int(src_proj.get("width") or 1920), int(src_proj.get("height") or 1080), pid),
            )
        if src_proj.get("style_playbook"):
            db.ex(
                "UPDATE projects SET style_playbook=?, style_playbook_enabled=?, style_playbook_updated_at=? WHERE id=?",
                (src_proj["style_playbook"], 1 if src_proj.get("style_playbook_enabled", True) else 0, src_proj.get("style_playbook_updated_at"), pid),
            )
        src_prompt = skill_loader.get_prompt(src_id)
        if src_prompt:
            db.ex(
                "INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','کپی از پروژه',?,?,?)",
                (src_prompt, pid, db.now()),
            )
        rdir = skill_loader.project_refs_dir(pid)
        for r in db.q("SELECT slot,path_or_text FROM assets WHERE kind='ref' AND active=1 AND project_id=? ORDER BY slot", (src_id,)):
            src_p = Path(r["path_or_text"])
            if src_p.is_file():
                dst = rdir / f"ref_{r['slot']}{src_p.suffix.lower()}"
                shutil.copyfile(src_p, dst)
                db.ex(
                    "INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',?,?,?,?)",
                    (r["slot"], str(dst), pid, db.now()),
                )
        for sm in db.q("SELECT title,narration_text,decoupage_text,enabled FROM episode_samples WHERE project_id=?", (src_id,)):
            db.ex(
                "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) VALUES(?,?,?,?,?,?)",
                (pid, sm["title"], sm["narration_text"], sm["decoupage_text"], sm["enabled"], db.now()),
            )
        for rl in db.q("SELECT type,scope,text,weight,enabled FROM rules WHERE project_id=?", (src_id,)):
            db.ex(
                "INSERT INTO rules(type,scope,text,weight,enabled,project_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (rl["type"], rl["scope"], rl["text"], rl["weight"], rl["enabled"], pid, db.now()),
            )
    else:
        # Provide a clean minimal prompt placeholder so a fresh project is immediately ready to customize/run.
        db.ex(
            "INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','پرامپت اولیه',?,?,?)",
            (f"{PLACEHOLDER}", pid, db.now()),
        )
    return _project_summary(_require_project(pid))


@app.put("/api/projects/{pid}")
def update_project(pid: int, body: ProjectUpdateIn):
    old_p = _require_project(pid)
    old_name = (old_p.get("name") or "").strip()
    old_slug = (old_p.get("english_slug") or "").strip()
    old_auto_slug = storage.slugify_english(old_name, fallback=f"project_{pid}")
    if body.name is not None:
        nm = body.name.strip()
        if not nm:
            err("نام پروژه نمی‌تواند خالی باشد")
        db.ex("UPDATE projects SET name=? WHERE id=?", (nm, pid))
        if body.english_slug is None and (not old_slug or old_slug == old_auto_slug):
            auto_slug = storage.slugify_english(nm, fallback=f"project_{pid}")
            db.ex("UPDATE projects SET english_slug=? WHERE id=?", (auto_slug, pid))
    if body.description is not None:
        db.ex("UPDATE projects SET description=? WHERE id=?", (body.description.strip(), pid))
    if body.english_slug is not None:
        cur_p = _require_project(pid)
        slug_val = storage.slugify_english(body.english_slug.strip() or cur_p["name"], fallback=f"project_{pid}")
        db.ex("UPDATE projects SET english_slug=? WHERE id=?", (slug_val, pid))
    if body.aspect_ratio is not None or body.width is not None or body.height is not None:
        cur_p = _require_project(pid)
        if body.aspect_ratio is not None:
            req_ar = body.aspect_ratio
        elif body.width is not None or body.height is not None:
            req_ar = "custom"
        else:
            req_ar = cur_p.get("aspect_ratio")
        req_w = body.width if body.width is not None else (None if body.aspect_ratio in imaging.ASPECT_PRESETS else cur_p.get("width"))
        req_h = body.height if body.height is not None else (None if body.aspect_ratio in imaging.ASPECT_PRESETS else cur_p.get("height"))
        ar, w, h = imaging.resolve_dimensions(req_ar, req_w, req_h)
        db.ex("UPDATE projects SET aspect_ratio=?, width=?, height=? WHERE id=?", (ar, w, h, pid))
    if body.style_auto_grow is not None:
        db.ex("UPDATE projects SET style_auto_grow=? WHERE id=?", (1 if body.style_auto_grow else 0, pid))
    if body.output_dir is not None:
        od = body.output_dir.strip()
        if not od:
            err("مسیر پوشه خروجی نمی‌تواند خالی باشد")
        try:
            Path(od).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            err(f"مسیر پوشه خروجی معتبر نیست: {e}")
        db.ex("UPDATE projects SET output_dir=? WHERE id=?", (od, pid))
    if body.images_per_plan is not None:
        db.ex("UPDATE projects SET images_per_plan=? WHERE id=?", (max(1, min(4, int(body.images_per_plan))), pid))
    if body.crop_16_9 is not None:
        db.ex("UPDATE projects SET crop_16_9=? WHERE id=?", (1 if body.crop_16_9 else 0, pid))
    if body.words_per_sec is not None:
        db.ex("UPDATE projects SET words_per_sec=? WHERE id=?", (max(0.5, min(10.0, float(body.words_per_sec))), pid))
    if body.allowed_accounts is not None:
        allowed = [int(x) for x in body.allowed_accounts]
        db.ex("UPDATE projects SET allowed_accounts=? WHERE id=?", (json.dumps(allowed), pid))
        runner.kick()
    if body.directing_style is not None:
        db.ex("UPDATE projects SET directing_style=? WHERE id=?", (_clean_style(body.directing_style), pid))
    if "text_provider" in body.model_fields_set:
        db.ex("UPDATE projects SET text_provider=? WHERE id=?", (_clean_provider(body.text_provider), pid))
    if "image_provider" in body.model_fields_set:
        db.ex("UPDATE projects SET image_provider=? WHERE id=?", (_clean_provider(body.image_provider), pid))
        runner.kick()
    if body.premiere_audio_mode is not None:
        db.ex("UPDATE projects SET premiere_audio_mode=? WHERE id=?", (_clean_premiere_audio_mode(body.premiere_audio_mode), pid))
    return _project_summary(_require_project(pid))


@app.delete("/api/projects/{pid}")
def delete_project(pid: int):
    proj = _require_project(pid)
    if len(db.list_projects()) <= 1:
        err("حداقل یک پروژه باید وجود داشته باشد")
    running = db.one(
        "SELECT j.id FROM jobs j JOIN images i ON i.id=j.image_id JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id WHERE e.project_id=? AND j.state='running' LIMIT 1",
        (pid,),
    )
    if running:
        err("این پروژه تصویر در حال تولید دارد؛ ابتدا آن را متوقف کنید.")
    if proj.get("cover_path"):
        Path(proj["cover_path"]).unlink(missing_ok=True)
    for sm in db.q("SELECT id FROM episode_samples WHERE project_id=?", (pid,)):
        sdir = SAMPLE_IMAGES_DIR / f"sample_{sm['id']}"
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
    db.ex("DELETE FROM episode_samples WHERE project_id=?", (pid,))
    for srow in db.q("SELECT id FROM series WHERE project_id=?", (pid,)):
        sdir = REFS_DIR / f"series_{srow['id']}"
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
        db.ex("DELETE FROM series_assets WHERE series_id=?", (srow["id"],))
    db.ex("DELETE FROM series WHERE project_id=?", (pid,))
    for eprow in db.q("SELECT id FROM episodes WHERE project_id=?", (pid,)):
        edir = REFS_DIR / f"episode_{eprow['id']}"
        if edir.exists():
            shutil.rmtree(edir, ignore_errors=True)
    db.ex("DELETE FROM episodes WHERE project_id=?", (pid,))
    db.ex("DELETE FROM project_assets WHERE project_id=?", (pid,))
    db.ex("DELETE FROM assets WHERE project_id=?", (pid,))
    db.ex("DELETE FROM rules WHERE project_id=?", (pid,))
    db.ex("DELETE FROM projects WHERE id=?", (pid,))
    pcdir = REFS_DIR / f"project_{pid}_chars"
    if pcdir.exists():
        shutil.rmtree(pcdir, ignore_errors=True)
    if pid != 1:
        rdir = REFS_DIR / f"project_{pid}"
        if rdir.exists():
            shutil.rmtree(rdir, ignore_errors=True)
    return {"ok": True}


@app.get("/api/projects/{pid}/cover")
def get_project_cover(pid: int):
    proj = _require_project(pid)
    cp = proj.get("cover_path")
    if not cp or not Path(cp).is_file():
        err("تصویر کاور یافت نشد", 404)
    return FileResponse(cp, headers={"Cache-Control": "no-cache"})


@app.post("/api/projects/{pid}/cover")
async def upload_project_cover(pid: int, file: UploadFile = File(...)):
    _require_project(pid)
    ext = Path(file.filename or "cover.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        err("فرمت تصویر کاور باید png/jpg/webp باشد")
    for old in COVERS_DIR.glob(f"project_{pid}.*"):
        old.unlink(missing_ok=True)
    dst = COVERS_DIR / f"project_{pid}{ext}"
    with dst.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    db.ex("UPDATE projects SET cover_path=? WHERE id=?", (str(dst), pid))
    return _project_summary(_require_project(pid))


@app.delete("/api/projects/{pid}/cover")
def delete_project_cover(pid: int):
    proj = _require_project(pid)
    if proj.get("cover_path"):
        Path(proj["cover_path"]).unlink(missing_ok=True)
    for old in COVERS_DIR.glob(f"project_{pid}.*"):
        old.unlink(missing_ok=True)
    db.ex("UPDATE projects SET cover_path=NULL WHERE id=?", (pid,))
    return _project_summary(_require_project(pid))


class StyleUpdateIn(BaseModel):
    style_playbook: Optional[str] = None
    style_playbook_enabled: Optional[bool] = None
    style_auto_grow: Optional[bool] = None


class LearnStyleIn(BaseModel):
    mode: Optional[str] = "merge"


def _project_style_payload(pid: int) -> dict:
    proj = _require_project(pid)
    counts = db.one(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN enabled=1 THEN 1 ELSE 0 END) AS enabled_n "
        "FROM episode_samples WHERE project_id=?",
        (pid,),
    ) or {}
    img_cnt = db.one(
        "SELECT COUNT(*) AS n FROM sample_images si "
        "JOIN episode_samples es ON es.id=si.sample_id "
        "WHERE es.project_id=? AND es.enabled=1",
        (pid,),
    ) or {}
    return {
        "project_id": pid,
        "style_playbook": proj.get("style_playbook") or "",
        "style_playbook_enabled": bool(proj.get("style_playbook_enabled", True)),
        "style_auto_grow": bool(proj.get("style_auto_grow", True)),
        "style_playbook_updated_at": proj.get("style_playbook_updated_at"),
        "total_samples": int(counts.get("total") or 0),
        "enabled_samples": int(counts.get("enabled_n") or 0),
        "sample_images_count": int(img_cnt.get("n") or 0),
    }


@app.get("/api/projects/{pid}/style")
def get_project_style(pid: int):
    return _project_style_payload(pid)


@app.put("/api/projects/{pid}/style")
def put_project_style(pid: int, body: StyleUpdateIn):
    _require_project(pid)
    if body.style_playbook is not None:
        db.ex(
            "UPDATE projects SET style_playbook=?, style_playbook_updated_at=? WHERE id=?",
            (body.style_playbook.strip(), db.now(), pid),
        )
    if body.style_playbook_enabled is not None:
        db.ex("UPDATE projects SET style_playbook_enabled=? WHERE id=?", (1 if body.style_playbook_enabled else 0, pid))
    if body.style_auto_grow is not None:
        db.ex("UPDATE projects SET style_auto_grow=? WHERE id=?", (1 if body.style_auto_grow else 0, pid))
    try:
        mcp_server.export_project_agent_memory(pid)
    except Exception:
        pass
    return _project_style_payload(pid)


@app.get("/api/projects/{pid}/agent_memory")
def get_project_agent_memory(pid: int):
    _require_project(pid)
    return mcp_server.export_project_agent_memory(pid)


@app.get("/api/mcp/config")
def get_mcp_config():
    return {
        "config": mcp_server.build_mcp_client_config(),
        "tools_count": len(mcp_server._TOOLS),
        "tools": [t["name"] for t in mcp_server._TOOLS],
    }


@app.post("/api/projects/{pid}/learn_style")
async def learn_project_style_route(pid: int, body: Optional[LearnStyleIn] = None):
    proj = _require_project(pid)
    mode = "replace" if (body and body.mode == "replace") else "merge"
    s = db.get_settings()
    allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None
    eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
    pname = "api" if eff_text_prov == "mock" else eff_text_prov
    if runner.paused and (eff_text_prov == "mock" or pool.pick(pname, allowed=allowed)):
        runner.resume()
    try:
        from .providers.base import ProviderError

        async def _run():
            return await runner.run_with_failover(
                lambda prov: decoupage.learn_project_style(prov, pid, mode=mode),
                allowed=allowed,
                provider_override=eff_text_prov,
            )

        try:
            res, _ = await _run()
        except ProviderError:
            res, _ = await _run()
        try:
            mcp_server.export_project_agent_memory(pid)
        except Exception:
            pass
        return {**res, **_project_style_payload(pid)}
    except (QueuePaused, NoAccount) as e:
        err(str(e) or runner.message or "صف متوقف است")
    except ValueError as e:
        err(str(e))
    except Exception as e:
        err(f"تحلیل و یادگیری سبک ناموفق بود: {e}")


# ---- settings & assets -----------------------------------------------------
def _public_settings() -> dict[str, Any]:
    s = db.get_settings()
    raw_key = str(s.get("video_api_key") or "").strip()
    s["video_api_key"] = ""
    s["video_api_key_set"] = bool(raw_key)
    s["video_api_key_hint"] = ("…" + raw_key[-4:]) if raw_key else None
    return s


@app.get("/api/settings")
def get_settings():
    return _public_settings()


@app.put("/api/settings")
async def put_settings(values: dict[str, Any]):
    patch = dict(values)
    clear_key = bool(patch.pop("clear_video_api_key", False))
    if clear_key:
        patch["video_api_key"] = ""
    elif "video_api_key" in patch:
        vk = patch["video_api_key"]
        vk_str = "" if vk is None else str(vk).strip()
        if not vk_str or vk_str.startswith("…"):
            patch.pop("video_api_key", None)
        else:
            patch["video_api_key"] = vk_str

    if "video_api_provider" in patch and patch["video_api_provider"] is not None:
        vp = str(patch["video_api_provider"]).strip().lower()
        if vp not in video_gen.VALID_VIDEO_PROVIDERS:
            err("سرویس‌دهنده API ویدیو نامعتبر است")
        patch["video_api_provider"] = vp
    if "video_duration_sec" in patch:
        raw_dur = patch["video_duration_sec"]
        if isinstance(raw_dur, bool):
            err("مدت ویدیو باید یک عدد معتبر بین ۳ تا ۱۵ ثانیه باشد")
        try:
            dur = int(raw_dur)
        except (TypeError, ValueError):
            err("مدت ویدیو باید یک عدد معتبر بین ۳ تا ۱۵ ثانیه باشد")
        patch["video_duration_sec"] = max(3, min(15, dur))
    if "video_resolution" in patch and patch["video_resolution"] is not None:
        vr = str(patch["video_resolution"]).strip().lower()
        if vr not in video_gen.VALID_VIDEO_RESOLUTIONS:
            err("رزولوشن ویدیو باید 360p، 720p یا 1080p باشد")
        patch["video_resolution"] = vr
    if "video_aspect_ratio" in patch and patch["video_aspect_ratio"] is not None:
        var = str(patch["video_aspect_ratio"]).strip()
        if var not in video_gen.VALID_VIDEO_ASPECT_RATIOS:
            err("نسبت تصویر ویدیو باید 16:9 یا 9:16 باشد")
        patch["video_aspect_ratio"] = var
    if "video_api_base_url" in patch:
        bu = str(patch["video_api_base_url"] or "").strip()
        if bu:
            try:
                bu = video_gen.validate_http_url(bu)
            except ValueError as e:
                err(str(e))
        patch["video_api_base_url"] = bu
    if "video_web_sites" in patch and patch["video_web_sites"] is not None:
        raw_sites = patch["video_web_sites"]
        if not isinstance(raw_sites, list):
            err("فهرست سایت‌های ویدیو نامعتبر است")
        cleaned_sites: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_sites):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or f"site_{idx + 1}").strip()
            sname = str(item.get("name") or sid).strip()
            surl = str(item.get("url") or "").strip()
            if not surl:
                continue
            try:
                surl = video_gen.validate_http_url(surl)
            except ValueError as e:
                err(str(e))
            cleaned_sites.append({
                "id": sid,
                "name": sname or sid,
                "url": surl,
                "builtin": bool(item.get("builtin", False)),
            })
        patch["video_web_sites"] = cleaned_sites
    if "video_web_account_id" in patch:
        raw_aid = patch["video_web_account_id"]
        if raw_aid is None or str(raw_aid).strip() == "":
            patch["video_web_account_id"] = None
        elif isinstance(raw_aid, bool):
            err("شناسه اکانت مرورگر نامعتبر است")
        else:
            try:
                patch["video_web_account_id"] = int(raw_aid)
            except (TypeError, ValueError):
                err("شناسه اکانت مرورگر نامعتبر است")
    if "video_active_account_id" in patch:
        raw_vid = patch["video_active_account_id"]
        if raw_vid is None or str(raw_vid).strip() == "":
            patch["video_active_account_id"] = None
        elif isinstance(raw_vid, bool):
            err("شناسه اکانت ویدیو نامعتبر است")
        else:
            try:
                patch["video_active_account_id"] = int(raw_vid)
            except (TypeError, ValueError):
                err("شناسه اکانت ویدیو نامعتبر است")

    if "images_per_plan" in patch and patch["images_per_plan"] is not None:
        if isinstance(patch["images_per_plan"], bool):
            err("تعداد تصویر هر پلان نامعتبر است")
        try:
            patch["images_per_plan"] = max(1, min(4, int(patch["images_per_plan"])))
        except (TypeError, ValueError):
            err("تعداد تصویر هر پلان نامعتبر است")
    if "words_per_sec" in patch and patch["words_per_sec"] is not None:
        if isinstance(patch["words_per_sec"], bool):
            err("سرعت خوانش نامعتبر است")
        try:
            patch["words_per_sec"] = max(0.5, min(10.0, float(patch["words_per_sec"])))
        except (TypeError, ValueError):
            err("سرعت خوانش نامعتبر است")
    if "parallel_workers" in patch and patch["parallel_workers"] is not None:
        if isinstance(patch["parallel_workers"], bool):
            err("تعداد پردازش هم‌زمان نامعتبر است")
        try:
            patch["parallel_workers"] = max(0, min(100, int(patch["parallel_workers"])))
        except (TypeError, ValueError):
            err("تعداد پردازش هم‌زمان نامعتبر است")
    before = db.get_setting("provider")
    db.set_settings(patch)
    if patch.get("provider") and patch["provider"] != before:
        await runner.reset_providers()
    if any(k in patch for k in ("parallel_workers", "auto_switch_account", "provider")):
        runner.kick()
    return _public_settings()


@app.get("/api/assets")
def get_assets(project_id: int = 1):
    proj = _require_project(project_id)
    refs = db.q("SELECT id,slot,path_or_text FROM assets WHERE kind='ref' AND active=1 AND project_id=? ORDER BY slot", (project_id,))
    valid_refs = [r for r in refs if Path(r["path_or_text"]).exists()]
    _, named_files, refs_hash = skill_loader.prepare_named_refs(
        project_id,
        ref_paths=[r["path_or_text"] for r in valid_refs],
        english_slug=proj.get("english_slug"),
    ) if valid_refs else ([], [], "")
    sync_rows = db.q(
        "SELECT s.account_id, a.name AS account_name, s.chatgpt_project_url, s.refs_hash, s.supported, s.last_synced_at, s.last_error "
        "FROM chatgpt_project_sync s JOIN accounts a ON a.id=s.account_id WHERE s.project_id=?",
        (project_id,),
    )
    synced_up_to_date = sum(1 for r in sync_rows if refs_hash and r.get("refs_hash") == refs_hash and r.get("supported"))
    return {"prompt": skill_loader.get_prompt(project_id), "placeholder": PLACEHOLDER,
            "refs": [{"slot": r["slot"], "url": f"/api/assets/ref/{r['slot']}?project_id={project_id}&v={r['id']}"}
                     for r in valid_refs],
            "english_slug": proj.get("english_slug") or "",
            "named_ref_files": named_files,
            "chatgpt_sync": {
                "refs_hash": refs_hash[:12] if refs_hash else "",
                "synced_accounts": synced_up_to_date,
                "total_tracked": len(sync_rows),
            },
            "load_report": LOAD_REPORT,
            "fonts": sorted(p.name for p in FONTS_DIR.glob("*") if p.suffix.lower() in (".ttf", ".woff", ".woff2", ".otf"))}


@app.post("/api/assets/reset_chat_sync")
def reset_chat_sync(project_id: int = 1):
    _require_project(project_id)
    existing = db.one("SELECT COUNT(*) AS n FROM chatgpt_project_sync WHERE project_id=?", (project_id,))
    cleared = int((existing or {}).get("n") or 0)
    db.ex("DELETE FROM chatgpt_project_sync WHERE project_id=?", (project_id,))
    return {"ok": True, "cleared": cleared}


class PromptIn(BaseModel):
    prompt: str
    project_id: Optional[int] = 1


@app.put("/api/assets/prompt")
def put_prompt(body: PromptIn):
    pid = int(body.project_id or 1)
    _require_project(pid)
    if PLACEHOLDER not in body.prompt:
        err(f"پرامپت باید شامل {PLACEHOLDER} باشد")
    db.ex("UPDATE assets SET active=0 WHERE kind='prompt' AND project_id=?", (pid,))
    db.ex("INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','ویرایش کاربر',?,?,?)",
          (body.prompt, pid, db.now()))
    if pid == 1:
        PROMPT_FILE.write_text(body.prompt, encoding="utf-8")
    return {"ok": True}


@app.get("/api/assets/ref/{slot}")
def get_ref(slot: int, project_id: int = 1):
    r = db.one("SELECT path_or_text FROM assets WHERE kind='ref' AND slot=? AND active=1 AND project_id=? ORDER BY id DESC",
               (slot, project_id))
    if not r or not Path(r["path_or_text"]).exists():
        err("یافت نشد", 404)
    return FileResponse(r["path_or_text"])


@app.post("/api/assets/ref/{slot}")
async def put_ref(slot: int, project_id: int = 1, file: UploadFile = File(...)):
    _require_project(project_id)
    if slot not in (1, 2, 3):
        err("اسلات نامعتبر")
    ext = Path(file.filename or "x.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        err("فرمت تصویر باید png/jpg/webp باشد")
    rdir = skill_loader.project_refs_dir(project_id)
    for old in rdir.glob(f"ref_{slot}.*"):
        old.unlink()
    dst = rdir / f"ref_{slot}{ext}"
    with dst.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    db.ex("UPDATE assets SET active=0 WHERE kind='ref' AND slot=? AND project_id=?", (slot, project_id))
    db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',?,?,?,?)",
          (slot, str(dst), project_id, db.now()))
    return {"ok": True}


@app.delete("/api/assets/ref/{slot}")
def del_ref(slot: int, project_id: int = 1):
    _require_project(project_id)
    if slot not in (1, 2, 3):
        err("اسلات نامعتبر")
    rdir = skill_loader.project_refs_dir(project_id)
    for old in rdir.glob(f"ref_{slot}.*"):
        old.unlink(missing_ok=True)
    db.ex("UPDATE assets SET active=0 WHERE kind='ref' AND slot=? AND project_id=?", (slot, project_id))
    return {"ok": True}


@app.get("/api/fonts/{name}")
def get_font(name: str):
    p = FONTS_DIR / Path(name).name
    if not p.exists():
        err("یافت نشد", 404)
    return FileResponse(p)


@app.post("/api/fonts")
async def upload_font(file: UploadFile = File(...)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".woff2", ".woff", ".ttf", ".otf"):
        err("فرمت فونت باید woff2، woff، ttf یا otf باشد")
    name = storage.safe_name(Path(file.filename or "custom").stem) + ext
    dst = FONTS_DIR / name
    with dst.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"ok": True, "name": name}


# ---- rich episode samples --------------------------------------------------
def _decode_uploaded_text(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    # Only attempt BOM-less UTF-16 when a high share of null bytes indicates UTF-16 encoding
    null_ratio = raw.count(0) / max(1, len(raw))
    if null_ratio >= 0.2 and len(raw) % 2 == 0:
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    for enc in ("utf-8-sig", "cp1256"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_plan_num(filename: str) -> int | None:
    from .pipeline import persian_nlp

    stem = persian_nlp.normalize_persian(Path(filename or "").stem, zwnj_mode="space", normalize_digits=True)
    m = re.search(r"(?:plan|shot|پلان|شات|نما)[_\-\s]*(\d+)", stem, re.I) or re.match(r"^(\d+)(?:[_\-\s.]|$)", stem)
    if m:
        val = int(m.group(1))
        return val if 1 <= val <= 999 else None
    return None


def _save_sample_image(sid: int, upload: UploadFile, caption: str = "", plan_number: int | None = None) -> dict | None:
    fname = upload.filename or "img.png"
    ext = Path(fname).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        return None
    sdir = SAMPLE_IMAGES_DIR / f"sample_{sid}"
    sdir.mkdir(parents=True, exist_ok=True)
    pnum = plan_number if plan_number is not None else _extract_plan_num(fname)
    stem = storage.safe_name(Path(fname).stem) or "img"
    dst = sdir / f"{stem}_{int(time.time() * 1000) % 1000000}_{uuid.uuid4().hex[:6]}{ext}"
    with dst.open("wb") as f:
        shutil.copyfileobj(upload.file, f)
    img_id = db.ex(
        "INSERT INTO sample_images(sample_id,path,caption,plan_number,created_at) VALUES(?,?,?,?,?)",
        (sid, str(dst), caption.strip(), pnum, db.now()),
    )
    return {
        "id": img_id,
        "sample_id": sid,
        "caption": caption.strip(),
        "plan_number": pnum,
        "url": f"/api/sample_images/{img_id}",
    }


def _sample_full(row: dict) -> dict:
    sid = row["id"]
    imgs = db.q(
        "SELECT id,sample_id,path,caption,plan_number,created_at FROM sample_images "
        "WHERE sample_id=? ORDER BY COALESCE(plan_number, 9999), id",
        (sid,),
    )
    valid_imgs = [
        {
            "id": im["id"],
            "sample_id": sid,
            "caption": im.get("caption") or "",
            "plan_number": im.get("plan_number"),
            "url": f"/api/sample_images/{im['id']}",
        }
        for im in imgs
        if im.get("path") and Path(im["path"]).is_file()
    ]
    nar = row.get("narration_text") or ""
    dec = row.get("decoupage_text") or ""
    return {
        "id": sid,
        "project_id": int(row.get("project_id") or 1),
        "title": row.get("title") or "نمونه",
        "narration_text": nar,
        "decoupage_text": dec,
        "narration_preview": nar[:260],
        "decoupage_preview": dec[:260],
        "preview": (dec or nar)[:280],
        "size": len(nar) + len(dec),
        "enabled": int(row.get("enabled", 1)),
        "source_episode_id": row.get("source_episode_id"),
        "created_at": row.get("created_at") or "",
        "images": valid_imgs,
    }


@app.get("/api/samples")
def list_samples(project_id: int = 1):
    rows = db.q("SELECT * FROM episode_samples WHERE project_id=? ORDER BY id DESC", (project_id,))
    return [_sample_full(r) for r in rows]


@app.post("/api/samples")
async def add_sample(
    title: str = Form(""),
    narration_text: str = Form(""),
    decoupage_text: str = Form(""),
    text: str = Form(""),
    project_id: int = Form(1),
    file: Optional[UploadFile] = File(None),
    narration_file: Optional[UploadFile] = File(None),
    decoupage_file: Optional[UploadFile] = File(None),
    files: list[UploadFile] = File(default=[]),
):
    _require_project(project_id)
    nar = narration_text
    dec = decoupage_text or text
    if narration_file is not None:
        raw_nf = await narration_file.read()
        if Path(narration_file.filename or "").suffix.lower() == ".docx":
            nar = decoupage.extract_docx_text(raw_nf)
        else:
            nar = _decode_uploaded_text(raw_nf)
        title = title or Path(narration_file.filename or "").stem
    if decoupage_file is not None:
        raw_df = await decoupage_file.read()
        if Path(decoupage_file.filename or "").suffix.lower() == ".docx":
            dec = decoupage.extract_docx_text(raw_df)
        else:
            dec = _decode_uploaded_text(raw_df)
        title = title or Path(decoupage_file.filename or "").stem
    if file is not None:
        raw_ff = await file.read()
        if Path(file.filename or "").suffix.lower() == ".docx":
            dec = decoupage.extract_docx_text(raw_ff)
        else:
            dec = _decode_uploaded_text(raw_ff)
        title = title or Path(file.filename or "").stem
    if not nar.strip() and not dec.strip():
        err("حداقل متن نریشن یا دکوپاژ نمونه را وارد کنید.")
    sid = db.ex(
        "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) VALUES(?,?,?,?,1,?)",
        (project_id, (title or "نمونه قسمت").strip(), nar.strip(), dec.strip(), db.now()),
    )
    for uf in files or []:
        _save_sample_image(sid, uf)
    row = db.one("SELECT * FROM episode_samples WHERE id=?", (sid,))
    return _sample_full(row)


@app.post("/api/samples/from_episode/{eid}")
def add_sample_from_episode(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    pid = int(ep.get("project_id") or 1)
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    dec_txt = storage.render_decoupage_txt(ep, plans) if plans else ""
    nar_txt = (ep.get("source_text") or "").strip()
    if not nar_txt and not dec_txt.strip():
        err("این قسمت متن یا پلانی برای ذخیره به‌عنوان نمونه ندارد")
    sid = db.ex(
        "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,source_episode_id,created_at) "
        "VALUES(?,?,?,?,1,?,?)",
        (pid, ep["name"], nar_txt, dec_txt, eid, db.now()),
    )
    imgs = db.q(
        "SELECT i.path, i.review, p.number AS plan_number, p.mood FROM images i "
        "JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=? AND i.status='done' AND i.path IS NOT NULL "
        "ORDER BY CASE WHEN i.review='approved' THEN 0 ELSE 1 END, p.number, i.idx LIMIT 24",
        (eid,),
    )
    if imgs:
        sdir = SAMPLE_IMAGES_DIR / f"sample_{sid}"
        sdir.mkdir(parents=True, exist_ok=True)
        for idx, im in enumerate(imgs, 1):
            src = Path(im["path"])
            if not src.is_file():
                continue
            dst = sdir / f"plan_{int(im['plan_number']):02d}_{idx}{src.suffix.lower()}"
            shutil.copyfile(src, dst)
            db.ex(
                "INSERT INTO sample_images(sample_id,path,caption,plan_number,created_at) VALUES(?,?,?,?,?)",
                (sid, str(dst), im.get("mood") or "", int(im["plan_number"]), db.now()),
            )
    return _sample_full(db.one("SELECT * FROM episode_samples WHERE id=?", (sid,)))


class SampleUpdateIn(BaseModel):
    title: Optional[str] = None
    narration_text: Optional[str] = None
    decoupage_text: Optional[str] = None
    enabled: Optional[int] = None


@app.put("/api/samples/{sid}")
def update_sample(sid: int, body: SampleUpdateIn):
    row = db.one("SELECT * FROM episode_samples WHERE id=?", (sid,))
    if not row:
        err("نمونه یافت نشد", 404)
    if body.title is not None:
        db.ex("UPDATE episode_samples SET title=? WHERE id=?", (body.title.strip() or "نمونه", sid))
    if body.narration_text is not None:
        db.ex("UPDATE episode_samples SET narration_text=? WHERE id=?", (body.narration_text.strip(), sid))
    if body.decoupage_text is not None:
        db.ex("UPDATE episode_samples SET decoupage_text=? WHERE id=?", (body.decoupage_text.strip(), sid))
    if body.enabled is not None:
        db.ex("UPDATE episode_samples SET enabled=? WHERE id=?", (1 if body.enabled else 0, sid))
    return _sample_full(db.one("SELECT * FROM episode_samples WHERE id=?", (sid,)))


@app.delete("/api/samples/{sid}")
def del_sample(sid: int):
    sdir = SAMPLE_IMAGES_DIR / f"sample_{sid}"
    if sdir.exists():
        shutil.rmtree(sdir, ignore_errors=True)
    db.ex("DELETE FROM episode_samples WHERE id=?", (sid,))
    return {"ok": True}


@app.post("/api/samples/{sid}/images")
async def add_sample_images(sid: int, files: list[UploadFile] = File(...)):
    row = db.one("SELECT * FROM episode_samples WHERE id=?", (sid,))
    if not row:
        err("نمونه یافت نشد", 404)
    added = 0
    for uf in files:
        if _save_sample_image(sid, uf):
            added += 1
    if added == 0:
        err("فرمت تصویر باید png/jpg/webp باشد")
    return _sample_full(db.one("SELECT * FROM episode_samples WHERE id=?", (sid,)))


@app.get("/api/sample_images/{img_id}")
def get_sample_image(img_id: int):
    im = db.one("SELECT path FROM sample_images WHERE id=?", (img_id,))
    if not im or not Path(im["path"]).is_file():
        err("تصویر یافت نشد", 404)
    return FileResponse(im["path"])


@app.delete("/api/sample_images/{img_id}")
def del_sample_image(img_id: int):
    im = db.one("SELECT path FROM sample_images WHERE id=?", (img_id,))
    if im and im.get("path"):
        Path(im["path"]).unlink(missing_ok=True)
    db.ex("DELETE FROM sample_images WHERE id=?", (img_id,))
    return {"ok": True}


class UseSampleImageIn(BaseModel):
    target: str  # cover | ref_1 | ref_2 | ref_3


@app.post("/api/sample_images/{img_id}/use_as")
def use_sample_image_as(img_id: int, body: UseSampleImageIn):
    im = db.one(
        "SELECT si.*, es.project_id FROM sample_images si "
        "JOIN episode_samples es ON es.id=si.sample_id WHERE si.id=?",
        (img_id,),
    )
    if not im or not Path(im["path"]).is_file():
        err("تصویر یافت نشد", 404)
    src = Path(im["path"])
    pid = int(im["project_id"] or 1)
    ext = src.suffix.lower() or ".png"
    if body.target == "cover":
        for old in COVERS_DIR.glob(f"project_{pid}.*"):
            old.unlink(missing_ok=True)
        dst = COVERS_DIR / f"project_{pid}{ext}"
        shutil.copyfile(src, dst)
        db.ex("UPDATE projects SET cover_path=? WHERE id=?", (str(dst), pid))
        return {"ok": True, "project": _project_summary(_require_project(pid))}
    if body.target in ("ref_1", "ref_2", "ref_3"):
        slot = int(body.target.split("_")[1])
        rdir = skill_loader.project_refs_dir(pid)
        for old in rdir.glob(f"ref_{slot}.*"):
            old.unlink(missing_ok=True)
        dst = rdir / f"ref_{slot}{ext}"
        shutil.copyfile(src, dst)
        db.ex("UPDATE assets SET active=0 WHERE kind='ref' AND slot=? AND project_id=?", (slot, pid))
        db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',?,?,?,?)",
              (slot, str(dst), pid, db.now()))
        return {"ok": True}
    err("مقصد نامعتبر است")


# ---- accounts --------------------------------------------------------------
class AccountIn(BaseModel):
    kind: str
    name: str
    email: Optional[str] = None
    api_key: Optional[str] = None
    enabled: Optional[bool] = True
    priority: Optional[int] = 0
    source: Optional[str] = ""


class WebConnectIn(BaseModel):
    name: Optional[str] = ""
    email: Optional[str] = None
    account_id: Optional[int] = None
    source: Optional[str] = None


def _chrome_identity_sets() -> tuple[set[str], set[str]]:
    try:
        from .providers.web_provider import list_chrome_profiles
        profs = list_chrome_profiles()
    except Exception:
        profs = []
    emails = {(p.get("email") or "").strip().lower() for p in profs if (p.get("email") or "").strip()}
    # Only use display names for fallback matching on Chrome profiles that lack an email
    names_without_email = {
        (p.get("name") or "").strip().lower()
        for p in profs
        if not (p.get("email") or "").strip() and (p.get("name") or "").strip()
    }
    return emails, names_without_email


def _public(a: dict, chrome_emails: set[str] | None = None, chrome_names: set[str] | None = None) -> dict:
    from .providers.web_provider import has_saved_profile, has_session_backup, is_watching_login

    a = dict(a)
    k = a.pop("api_key", None)
    a["api_key_hint"] = ("…" + k[-4:]) if k else None
    a["busy"] = runner.is_account_busy(a["id"])
    a["watching_login"] = is_watching_login(a["id"]) if a["kind"] == "web" else False
    a["has_saved_profile"] = has_saved_profile(a) if a["kind"] == "web" else False
    a["has_session_backup"] = has_session_backup(a) if a["kind"] == "web" else False
    src = (a.get("source") or "").strip().lower()
    from_chrome = src == "chrome"
    if not from_chrome and a["kind"] == "web":
        em = (a.get("email") or "").strip().lower()
        nm = (a.get("name") or "").strip().lower()
        if chrome_emails and ((em and em in chrome_emails) or (nm and nm in chrome_emails)):
            from_chrome = True
        elif not em and chrome_names and nm and nm in chrome_names:
            from_chrome = True
    a["source"] = "chrome" if from_chrome else (src or "manual")
    a["from_chrome"] = from_chrome
    a["health_score"] = pool.account_health_score(a)
    a.update(pool.account_usage_stats(a))
    return a


async def _test_one_account(a: dict, s: dict) -> dict:
    aid = int(a["id"])
    if runner.is_account_busy(aid):
        return {"id": aid, "name": a["name"], "ok": True,
                "message": f"اکانت «{a['name']}» هم‌اکنون متصل و در حال تولید تصویر است."}
    runner._busy.add(aid)
    from .providers.base import AuthError
    try:
        if a["kind"] == "web":
            from .providers.web_provider import test_web_account
            res = await test_web_account(a, s)
        elif a["kind"] == "gemini":
            from .providers.gemini_provider import GeminiAPIProvider
            prov = GeminiAPIProvider(a, s)
            await prov.verify_key()
            res = {"ok": True, "message": f"کلید Gemini API اکانت «{a['name']}» معتبر و متصل است."}
        else:
            from .providers.api_provider import OpenAIAPIProvider
            prov = OpenAIAPIProvider(a, s)
            try:
                await prov.client.models.list()
            finally:
                await prov.client.close()
            res = {"ok": True, "message": f"کلید API اکانت «{a['name']}» معتبر و متصل است."}
        pool.mark_test_ok(aid, email=res.get("email"))
        return {"id": aid, "name": a["name"], **res}
    except AuthError as e:
        msg = str(e)[:500] or e.__class__.__name__
        pool.mark_auth_error(aid, msg)
        return {"id": aid, "name": a["name"], "ok": False, "message": msg}
    except Exception as e:
        msg = str(e)[:500] or e.__class__.__name__
        db.ex("UPDATE accounts SET last_error=? WHERE id=?", (msg, aid))
        return {"id": aid, "name": a["name"], "ok": False, "message": msg}
    finally:
        runner._busy.discard(aid)


@app.get("/api/chrome_profiles")
def get_chrome_profiles():
    from .providers.web_provider import list_chrome_profiles
    return {"profiles": list_chrome_profiles()}


@app.get("/api/accounts")
def get_accounts():
    s = db.get_settings()
    chrome_emails, chrome_names = _chrome_identity_sets()
    return {
        "accounts": [_public(a, chrome_emails=chrome_emails, chrome_names=chrome_names) for a in pool.list_accounts()],
        "active": {
            "api": s.get("active_account_api"),
            "web": s.get("active_account_web"),
            "gemini": s.get("active_account_gemini"),
        },
    }


@app.post("/api/accounts")
def add_account(body: AccountIn):
    if body.kind not in ("api", "web", "gemini"):
        err("نوع نامعتبر")
    if body.kind in ("api", "gemini") and not (body.api_key or "").strip():
        err("کلید API لازم است")
    clean_email = (body.email or "").strip() or None
    clean_source = (body.source or "").strip().lower()
    aid = db.ex("INSERT INTO accounts(kind,name,email,api_key,enabled,priority,source) VALUES(?,?,?,?,?,?,?)",
                (body.kind, body.name.strip() or clean_email or body.kind, clean_email, (body.api_key or "").strip() or None,
                 int(body.enabled), body.priority or 0, clean_source))
    if body.kind == "web":
        prof = PROFILES_DIR / f"acct_{aid}"
        prof.mkdir(parents=True, exist_ok=True)
        db.ex("UPDATE accounts SET profile_dir=? WHERE id=?", (str(prof), aid))
    runner.kick()
    return {"id": aid}


@app.post("/api/accounts/test_all")
async def test_all_accounts(kind: Optional[str] = None):
    s = db.get_settings()
    if kind and kind != "all":
        if kind not in ("api", "web", "gemini"):
            err("نوع اکانت نامعتبر است")
        accts = [a for a in pool.list_accounts(kind) if a["enabled"]]
    else:
        accts = [a for a in pool.list_accounts() if a["enabled"]]
    if not accts:
        return {"results": [], "ok_count": 0, "total": 0}
    has_web = any(a.get("kind") == "web" for a in accts)
    max_conc = min(3, len(accts)) if has_web else max(3, min(8, len(accts)))
    sem = asyncio.Semaphore(max(1, max_conc))

    async def run_test(acct: dict) -> dict:
        async with sem:
            return await _test_one_account(acct, s)

    results = await asyncio.gather(*(run_test(a) for a in accts))
    ok_count = sum(1 for r in results if r.get("ok"))
    return {"results": results, "ok_count": ok_count, "total": len(results)}


@app.put("/api/accounts/{aid}")
async def edit_account(aid: int, body: dict[str, Any]):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a:
        err("یافت نشد", 404)
    for k in ("name", "enabled", "priority", "api_key"):
        if k in body and body[k] is not None and (k != "api_key" or body[k].strip()):
            db.ex(f"UPDATE accounts SET {k}=? WHERE id=?", (int(body[k]) if k == "enabled" else body[k], aid))
    if body.get("reset"):
        db.ex("UPDATE accounts SET status='ok', limited_at=NULL, cooldown_until=NULL, session_images=0, last_error=NULL WHERE id=?", (aid,))
        if runner.blocked_account_id == aid:
            runner.blocked_account_id = None
            runner.blocked_account_name = None
    if not runner.is_account_busy(aid):
        await runner.reset_provider(aid)
    runner.kick()
    return {"ok": True}


@app.delete("/api/accounts/{aid}")
async def del_account(aid: int):
    if runner.is_account_busy(aid):
        err("این اکانت هم‌اکنون در حال ساخت تصویر است")
    await runner.reset_provider(aid)
    db.ex("DELETE FROM accounts WHERE id=?", (aid,))
    return {"ok": True}


@app.post("/api/accounts/{aid}/activate")
def activate_account(aid: int):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a:
        err("یافت نشد", 404)
    db.set_settings({f"active_account_{a['kind']}": aid})
    db.ex("UPDATE accounts SET status='ok', limited_at=NULL, cooldown_until=NULL, session_images=0 WHERE id=? AND status IN ('limited','bot_check')", (aid,))
    if runner.blocked_account_id == aid:
        runner.blocked_account_id = None
        runner.blocked_account_name = None
    runner.kick()
    return {"ok": True}


@app.post("/api/quick_web_login")
async def quick_web_login():
    """1-click switch to Web mode + open Chrome for the active/default web account."""
    s = db.get_settings()
    if s.get("provider") != "web":
        db.set_settings({"provider": "web"})
        await runner.reset_providers()
    aid = s.get("active_account_web")
    a = db.one("SELECT * FROM accounts WHERE id=? AND kind='web'", (aid,)) if aid else None
    if not a:
        a = db.one("SELECT * FROM accounts WHERE kind='web' ORDER BY priority, id")
    if not a:
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,priority) VALUES('web','اکانت اصلی',1,0)")
        prof = PROFILES_DIR / f"acct_{aid}"
        prof.mkdir(parents=True, exist_ok=True)
        db.ex("UPDATE accounts SET profile_dir=? WHERE id=?", (str(prof), aid))
        a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    db.set_settings({"active_account_web": a["id"]})
    return await login_account(a["id"])


@app.post("/api/accounts/web_connect")
async def web_connect_account(body: WebConnectIn):
    """Create or reuse a ChatGPT web profile by email/name, launch Chrome, and watch login."""
    s = db.get_settings()
    if s.get("provider") == "mock":
        db.set_settings({"provider": "web"})
        await runner.reset_providers()

    clean_email = (body.email or "").strip()
    clean_name = (body.name or "").strip()
    acct = None
    if body.account_id:
        acct = db.one("SELECT * FROM accounts WHERE id=? AND kind='web'", (int(body.account_id),))
        if not acct:
            err("اکانت وب یافت نشد", 404)
    else:
        lookup = clean_email or clean_name
        if not lookup:
            err("ایمیل یا نام اکانت را وارد کنید")
        acct = db.one(
            "SELECT * FROM accounts WHERE kind='web' AND ("
            "LOWER(TRIM(COALESCE(email,'')))=LOWER(?) OR LOWER(TRIM(name))=LOWER(?)"
            ") ORDER BY id LIMIT 1",
            (lookup, lookup),
        )
        if not acct:
            display = clean_name or clean_email
            src_val = (body.source or "").strip().lower()
            aid = db.ex(
                "INSERT INTO accounts(kind,name,email,enabled,priority,source) VALUES('web',?,?,1,0,?)",
                (display, clean_email or None, src_val),
            )
            prof = PROFILES_DIR / f"acct_{aid}"
            prof.mkdir(parents=True, exist_ok=True)
            db.ex("UPDATE accounts SET profile_dir=? WHERE id=?", (str(prof), aid))
            acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        else:
            if clean_email and not (acct.get("email") or "").strip():
                db.ex("UPDATE accounts SET email=? WHERE id=?", (clean_email, acct["id"]))
            if (body.source or "").strip().lower() == "chrome" and (acct.get("source") or "").strip().lower() != "chrome":
                db.ex("UPDATE accounts SET source='chrome' WHERE id=?", (acct["id"],))

    aid = int(acct["id"])
    cur_active = db.get_setting("active_account_web")
    cur_row = db.one("SELECT logged_in FROM accounts WHERE id=?", (cur_active,)) if cur_active else None
    if not cur_active or not cur_row or not cur_row.get("logged_in"):
        db.set_settings({"active_account_web": aid})

    res = await login_account(aid)
    return {"account_id": aid, **res}


@app.post("/api/accounts/{aid}/login")
async def login_account(aid: int):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a or a["kind"] != "web":
        err("فقط برای اکانت‌های وب")
    if not runner.is_account_busy(aid):
        await runner.reset_provider(aid)
    from .providers.web_provider import open_login, start_login_watcher

    def _on_signed_in(acct_id: int, detected_email: str | None = None):
        pool.mark_ok(acct_id, email=detected_email)
        cur_active = db.get_setting("active_account_web")
        cur_row = db.one("SELECT logged_in FROM accounts WHERE id=?", (cur_active,)) if cur_active else None
        if not cur_row or not cur_row.get("logged_in"):
            db.set_settings({"active_account_web": acct_id})
        runner.kick()

    try:
        res = await open_login(a, db.get_settings())
        db.ex("UPDATE accounts SET last_error=NULL WHERE id=?", (aid,))
        if runner.blocked_account_id == aid:
            runner.blocked_account_id = None
            runner.blocked_account_name = None
        start_login_watcher(a, _on_signed_in, port=res.get("port"))
        return {"ok": True, **res}
    except Exception as e:
        db.ex("UPDATE accounts SET last_error=? WHERE id=?", (str(e)[:500], aid))
        err(str(e))


@app.post("/api/accounts/{aid}/test")
async def test_account(aid: int):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a:
        err("یافت نشد", 404)
    res = await _test_one_account(a, db.get_settings())
    if not res.get("ok"):
        err(res.get("message") or "خطا در تست اکانت")
    return res


# ---- rules -----------------------------------------------------------------
@app.get("/api/rules")
def get_rules(project_id: int = 1):
    return db.q("SELECT * FROM rules WHERE project_id=? ORDER BY enabled DESC, weight DESC, id DESC", (project_id,))


@app.post("/api/rules")
def add_rule(body: dict[str, Any]):
    pid = int(body.get("project_id") or 1)
    _require_project(pid)
    t = (body.get("text") or "").strip()
    if not t or body.get("type") not in ("do", "dont"):
        err("متن و نوع قانون لازم است")
    rid = db.ex("INSERT INTO rules(type,scope,text,project_id,created_at) VALUES(?,?,?,?,?)",
                (body["type"], body.get("scope") or "both", t, pid, db.now()))
    return {"id": rid}


@app.put("/api/rules/{rid}")
def edit_rule(rid: int, body: dict[str, Any]):
    for k in ("type", "scope", "text", "weight", "enabled"):
        if k in body:
            db.ex(f"UPDATE rules SET {k}=? WHERE id=?", (int(body[k]) if k in ("weight", "enabled") else body[k], rid))
    return {"ok": True}


@app.delete("/api/rules/{rid}")
def del_rule(rid: int):
    db.ex("DELETE FROM rules WHERE id=?", (rid,))
    return {"ok": True}


# ---- episodes --------------------------------------------------------------
class EpisodeIn(BaseModel):
    name: str
    mode: str  # direct | narration
    text: str
    audio_sec: Optional[float] = None
    project_id: Optional[int] = 1
    directing_style: Optional[str] = None
    series_id: Optional[int] = None
    episode_number: Optional[int] = None


class EpisodeUpdateIn(BaseModel):
    name: Optional[str] = None
    audio_sec: Optional[float] = None
    series_id: Optional[int] = None
    episode_number: Optional[int] = None


def _has_running_job(eid: int) -> bool:
    return bool(db.one(
        "SELECT j.id FROM jobs j JOIN images i ON i.id=j.image_id JOIN plans p ON p.id=i.plan_id "
        "WHERE p.episode_id=? AND j.state='running' LIMIT 1",
        (eid,),
    ))


def _open_local_file(file_path: str | Path) -> dict:
    p = Path(file_path)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as e:
        return {"ok": False, "path": str(p), "error": str(e)}
    return {"ok": True, "path": str(p)}


def _sync_excel_files_for_episode(ep: dict, plans: list[dict], stages: tuple[str, ...] | None = None) -> tuple[list[Path], str | None]:
    folder = (ep.get("folder") or "").strip()
    if not folder:
        return [], None
    proj = db.get_project(int(ep.get("project_id") or 1))
    proj_name = proj["name"] if proj else ""
    if stages is None:
        st = (ep.get("workflow_stage") or "prompts").strip()
        stages = ("decoupage",) if st == "decoupage" else ("decoupage", "prompts")
    written: list[Path] = []
    lock_warn: str | None = None
    for st in stages:
        try:
            written.append(excel_io.write_episode_excel(folder, ep, plans, project_name=proj_name, stage=st))
        except PermissionError as e:
            lock_warn = str(e)
    return written, lock_warn


def _load_plan_videos(plan_id: int) -> list[dict]:
    vids = db.q(
        "SELECT id,plan_id,idx,source_image_id,source_type,provider_name,prompt,path,status,selected,duration_sec,error,created_at,updated_at "
        "FROM plan_videos WHERE plan_id=? ORDER BY selected DESC, idx, id",
        (plan_id,),
    )
    for v in vids:
        vp = (v.get("path") or "").strip()
        v["url"] = (
            f"/api/videos/{v['id']}/file?v={v['id']}"
            if v.get("status") == "done" and vp and Path(vp).is_file()
            else None
        )
    return vids


def episode_full(eid: int) -> dict:
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    for p in plans:
        p["images"] = db.q(
            "SELECT i.id, i.idx, i.status, i.review, i.comment, i.error, i.version, i.updated_at, "
            "i.qa_score, i.qa_notes, i.qa_provider, i.qa_fix_hint, i.regen_hint, i.qa_retries, "
            "i.account_id, i.chat_url, a.name AS account_name "
            "FROM images i LEFT JOIN accounts a ON a.id = i.account_id "
            "WHERE i.plan_id=? ORDER BY i.idx",
            (p["id"],),
        )
        for im in p["images"]:
            im["url"] = f"/api/images/{im['id']}/file?v={im['version']}" if im["status"] == "done" else None
        p["videos"] = _load_plan_videos(p["id"])
    ep["plans"] = plans
    folder = (ep.get("folder") or "").strip()
    dec_p = excel_io.excel_path(folder, "decoupage") if folder else None
    prm_p = excel_io.excel_path(folder, "prompts") if folder else None
    ep["excel_files"] = {
        "decoupage_exists": bool(dec_p and dec_p.is_file()),
        "prompts_exists": bool(prm_p and prm_p.is_file()),
        "decoupage_name": excel_io.DEC_FILENAME,
        "prompts_name": excel_io.PROMPTS_FILENAME,
    }
    ap_str = (ep.get("audio_path") or "").strip()
    ap = Path(ap_str) if ap_str else None
    ep["audio_name"] = ap.name if (ap and ap.is_file()) else None
    ep["audio_url"] = f"/api/episodes/{eid}/audio?v={int(ap.stat().st_mtime)}" if (ap and ap.is_file()) else None
    ep["audio_align_status"] = ep.get("audio_align_status") or ""
    ep["audio_align_error"] = ep.get("audio_align_error") or ""
    ep["smart_analysis"] = ep.get("smart_analysis") or ""
    ep["visual_bible"] = ep.get("visual_bible") or ""
    px = premiere.premiere_xml_path(folder, ep["name"]) if folder else None
    ep["premiere_xml_exists"] = bool(px and px.is_file())
    sid = ep.get("series_id")
    if sid:
        srow = db.one("SELECT name FROM series WHERE id=?", (int(sid),))
        ep["series_name"] = (srow["name"] if srow else "") or ""
        ep["series_assets"] = _load_series_assets(int(sid)) if srow else []
    else:
        ep["series_name"] = ""
        ep["series_assets"] = []
    ep["characters"] = _load_episode_characters(eid)
    ep["project_assets"] = _load_project_assets(int(ep.get("project_id") or 1), include_path=False)
    try:
        eff_chars = _load_effective_episode_characters(eid)
        if eff_chars:
            for p in plans:
                matched = select_plan_characters(eff_chars, p, plans)
                p["matched_characters"] = [
                    {
                        "name": c.get("name") or "",
                        "tag": (c.get("tag") or c.get("english_tag") or "").strip().lstrip("@#"),
                        "scope": c.get("scope") or "episode",
                        "kind": c.get("kind") or "character",
                    }
                    for c in matched
                ]
        else:
            for p in plans:
                p["matched_characters"] = []
    except Exception:
        for p in plans:
            p.setdefault("matched_characters", [])
    return ep


_GENERIC_MANUAL_ONLY_NAMES = {
    "مرد",
    "مردم",
    "زن",
    "سرباز",
    "پلیس",
    "پلیس امریکایی",
    "پلیس هیکلی",
    "سرباز هیکلی",
    "مردم سیاهپوست",
}


def _clean_upload_stem(filename: str) -> str:
    raw = Path(filename or "character.png").name
    stem = re.sub(r"(?:\.(?:png|jpe?g|webp))+$", "", raw, flags=re.I)
    stem = re.sub(r"[\s_]+", " ", stem).strip()
    return stem or "کاراکتر"


def _parse_bool_form(val: Any, default: bool = True) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in ("0", "false", "no", "off"):
        return False
    if s in ("1", "true", "yes", "on"):
        return True
    return default


def _load_project_assets(pid: int, include_path: bool = False) -> list[dict]:
    rows = db.q(
        "SELECT id, project_id, kind, name, tag, english_tag, aliases, description, auto_match, path, created_at "
        "FROM project_assets WHERE project_id=? ORDER BY kind, id",
        (pid,),
    )
    out = []
    for r in rows:
        p = Path(r.get("path") or "")
        item = {
            "id": r["id"],
            "project_id": r["project_id"],
            "kind": r.get("kind") or "character",
            "scope": "project",
            "name": r["name"],
            "tag": r.get("tag") or "",
            "english_tag": r.get("english_tag") or "",
            "aliases": r.get("aliases") or "",
            "description": r.get("description") or "",
            "auto_match": bool(int(r.get("auto_match", 1) if r.get("auto_match") is not None else 1)),
            "url": f"/api/project_assets/{r['id']}/file" if p.is_file() else "",
            "created_at": r.get("created_at") or "",
        }
        if include_path:
            item["path"] = r.get("path") or ""
        out.append(item)
    return out


def _load_series_assets(sid: int) -> list[dict]:
    rows = db.q(
        "SELECT id, series_id, kind, name, tag, english_tag, aliases, description, auto_match, path, created_at "
        "FROM series_assets WHERE series_id=? ORDER BY kind, id",
        (sid,),
    )
    out = []
    for r in rows:
        p = Path(r.get("path") or "")
        out.append({
            "id": r["id"],
            "series_id": r["series_id"],
            "kind": r.get("kind") or "character",
            "scope": "series",
            "name": r["name"],
            "tag": r.get("tag") or "",
            "english_tag": r.get("english_tag") or "",
            "aliases": r.get("aliases") or "",
            "description": r.get("description") or "",
            "auto_match": bool(int(r.get("auto_match", 1) if r.get("auto_match") is not None else 1)),
            "path": r.get("path") or "",
            "url": f"/api/series_assets/{r['id']}/file" if p.is_file() else "",
            "created_at": r.get("created_at") or "",
        })
    return out


def _clean_optional_style(val: Optional[str]) -> str:
    s = (val or "").strip().lower()
    if not s or s == "inherit":
        return ""
    return _clean_style(s)


def _series_context_for_episode(ep: dict) -> str:
    sid = ep.get("series_id")
    if not sid:
        return ""
    srow = db.one("SELECT name, description FROM series WHERE id=?", (int(sid),))
    if not srow:
        return ""
    desc = (srow.get("description") or "").strip()
    if not desc:
        return ""
    return f"{srow['name']}: {desc}"


def _series_full(sid: int) -> dict:
    s = db.one("SELECT * FROM series WHERE id=?", (sid,))
    if not s:
        err("مجموعه یافت نشد", 404)
    ep_stats = db.one(
        "SELECT COUNT(*) AS cnt, COALESCE(MAX(episode_number), COUNT(*)) AS max_num FROM episodes WHERE series_id=?",
        (sid,),
    ) or {"cnt": 0, "max_num": 0}
    assets_out = _load_series_assets(sid)
    for a in assets_out:
        a.pop("path", None)
    return {
        **s,
        "episode_count": int(ep_stats["cnt"] or 0),
        "next_episode_number": int(ep_stats["max_num"] or 0) + 1,
        "assets": assets_out,
    }


def _load_episode_characters(eid: int) -> list[dict]:
    rows = db.q(
        "SELECT id, episode_id, name, tag, english_tag, aliases, description, auto_match, path, created_at "
        "FROM episode_characters WHERE episode_id=? ORDER BY id",
        (eid,),
    )
    out = []
    for r in rows:
        p = Path(r.get("path") or "")
        out.append({
            "id": r["id"],
            "episode_id": r["episode_id"],
            "kind": "character",
            "scope": "episode",
            "name": r["name"],
            "tag": r.get("tag") or "",
            "english_tag": r.get("english_tag") or "",
            "aliases": r.get("aliases") or "",
            "description": r.get("description") or "",
            "auto_match": bool(int(r.get("auto_match", 1) if r.get("auto_match") is not None else 1)),
            "url": f"/api/episode_characters/{r['id']}/file" if p.is_file() else "",
            "created_at": r.get("created_at") or "",
        })
    return out


def _load_effective_episode_characters(eid: int) -> list[dict]:
    """Return episode > series > project characters/objects (deduped via normalized key)."""
    ep = db.one("SELECT project_id, series_id FROM episodes WHERE id=?", (eid,))
    pid = int(ep.get("project_id") or 1) if ep else 1
    combined: list[dict] = []
    seen_tags: set[str] = set()
    for r in db.q("SELECT * FROM episode_characters WHERE episode_id=? ORDER BY id", (eid,)):
        tk = _norm_asset_key(r)
        if tk:
            seen_tags.add(tk)
        combined.append({**r, "kind": "character", "scope": "episode"})
    if ep and ep.get("series_id"):
        for sa in db.q("SELECT * FROM series_assets WHERE series_id=? ORDER BY kind, id", (int(ep["series_id"]),)):
            tk = _norm_asset_key(sa)
            if tk and tk in seen_tags:
                continue
            if tk:
                seen_tags.add(tk)
            combined.append({**sa, "scope": "series"})
    for pa in db.q("SELECT * FROM project_assets WHERE project_id=? ORDER BY kind, id", (pid,)):
        tk = _norm_asset_key(pa)
        if tk and tk in seen_tags:
            continue
        if tk:
            seen_tags.add(tk)
        combined.append({**pa, "scope": "project"})
    return combined


async def _maybe_auto_grow_playbook(pid: int, eid: int, trigger: str = "decoupage") -> None:
    """Safely evolve `projects.style_playbook` when `style_auto_grow` is enabled."""
    try:
        proj = db.get_project(pid)
        if not proj or not proj.get("style_auto_grow", True):
            return
        s = db.get_settings()
        eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
        # Never open unrequested ChatGPT Web browser chats just to evolve style_playbook in background
        if eff_text_prov == "web":
            return
        allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None
        pname = "api" if eff_text_prov == "mock" else eff_text_prov
        if eff_text_prov != "mock" and pool.pick(pname, allowed=allowed) is None:
            return
        await runner.run_with_failover(
            lambda prov: decoupage.evolve_project_playbook(prov, pid, eid, trigger=trigger),
            allowed=allowed,
            provider_override=eff_text_prov,
        )
        try:
            mcp_server.export_project_agent_memory(pid)
        except Exception:
            pass
    except Exception:
        # Auto-growth must never fail the primary user action.
        return


_bg_evolution_tasks: dict[int, asyncio.Task] = {}


def _schedule_background_playbook_grow(pid: int, eid: int, trigger: str = "user_edit") -> None:
    proj = db.get_project(pid)
    if not proj or not proj.get("style_auto_grow", True):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    prev = _bg_evolution_tasks.get(pid)
    if prev and not prev.done():
        prev.cancel()
    _bg_evolution_tasks[pid] = loop.create_task(_maybe_auto_grow_playbook(pid, eid, trigger=trigger))


@app.get("/api/episodes")
def list_episodes(project_id: int = 1):
    return db.q(
        "SELECT episodes.id,episodes.project_id,episodes.series_id,episodes.episode_number,"
        "COALESCE(s.name, '') AS series_name,"
        "episodes.name,episodes.date_label,episodes.status,episodes.mode,episodes.workflow_stage,"
        "episodes.directing_style,episodes.created_at,episodes.folder,episodes.audio_sec,episodes.warning,episodes.error,"
        "(SELECT COUNT(*) FROM plans p WHERE p.episode_id=episodes.id) AS plan_count,"
        "(SELECT COUNT(*) FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=episodes.id) AS image_count,"
        "(SELECT COUNT(*) FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=episodes.id AND i.status='done') AS done_count,"
        "(SELECT COUNT(*) FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=episodes.id AND i.review='approved') AS approved_count,"
        "(SELECT COUNT(*) FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=episodes.id AND i.status='failed') AS failed_count "
        "FROM episodes LEFT JOIN series s ON s.id=episodes.series_id "
        "WHERE episodes.project_id=? ORDER BY episodes.id DESC",
        (project_id,),
    )


@app.get("/api/episodes/{eid}")
def get_episode(eid: int):
    return episode_full(eid)


def _insert_plans(eid: int, plans: list[dict]):
    db.ex("DELETE FROM plans WHERE episode_id=?", (eid,))
    for p in plans:
        db.ex(
            "INSERT INTO plans(episode_id,number,start_sec,end_sec,narration,decoupage_text,video_note,selected_decoupages,mood,director_note,is_contrast,frame_text,prompt_en) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                eid,
                int(p["number"]),
                p.get("start_sec"),
                p.get("end_sec"),
                (p.get("narration") or "").strip(),
                (p.get("decoupage_text") or "").strip(),
                (p.get("video_note") or "").strip(),
                (p.get("selected_decoupages") or "").strip(),
                (p.get("mood") or "").strip(),
                (p.get("director_note") or "").strip(),
                1 if p.get("is_contrast") else 0,
                (p.get("frame_text") or "").strip(),
                (p.get("prompt_en") or "").strip(),
            ),
        )


def _save_plans(eid: int, plans: list[dict]):
    existing = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY id", (eid,))
    by_key: dict[tuple[int, str], list[dict]] = {}
    by_num: dict[int, list[dict]] = {}
    for row in existing:
        by_key.setdefault((int(row["number"]), (row["frame_text"] or "").strip()), []).append(row)
        by_num.setdefault(int(row["number"]), []).append(row)
    kept_ids: set[int] = set()
    for p in plans:
        num = int(p["number"])
        ft = (p.get("frame_text") or "").strip()
        pe = (p.get("prompt_en") or "").strip()
        nar = (p.get("narration") or "").strip()
        dec = (p.get("decoupage_text") or "").strip()
        vn = (p.get("video_note") or "").strip()
        sel_dec = (p.get("selected_decoupages") or "").strip()
        matches = by_key.get((num, ft)) or (by_num.get(num) if len(existing) == len(plans) else None)
        row = None
        if matches:
            for cand in matches:
                if cand["id"] not in kept_ids:
                    row = cand
                    break
        if row:
            kept_ids.add(row["id"])
            db.ex(
                "UPDATE plans SET start_sec=?, end_sec=?, narration=?, decoupage_text=?, video_note=?, selected_decoupages=?, mood=?, director_note=?, is_contrast=?, frame_text=?, prompt_en=? WHERE id=?",
                (
                    p.get("start_sec"),
                    p.get("end_sec"),
                    nar,
                    dec,
                    vn,
                    sel_dec,
                    (p.get("mood") or "").strip(),
                    (p.get("director_note") or "").strip(),
                    1 if p.get("is_contrast") else 0,
                    ft,
                    pe,
                    row["id"],
                ),
            )
        else:
            pid = db.ex(
                "INSERT INTO plans(episode_id,number,start_sec,end_sec,narration,decoupage_text,video_note,selected_decoupages,mood,director_note,is_contrast,frame_text,prompt_en) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    num,
                    p.get("start_sec"),
                    p.get("end_sec"),
                    nar,
                    dec,
                    vn,
                    sel_dec,
                    (p.get("mood") or "").strip(),
                    (p.get("director_note") or "").strip(),
                    1 if p.get("is_contrast") else 0,
                    ft,
                    pe,
                ),
            )
            kept_ids.add(pid)
    for row in existing:
        if row["id"] not in kept_ids:
            db.ex("DELETE FROM plans WHERE id=?", (row["id"],))


@app.post("/api/episodes")
async def create_episode(body: EpisodeIn):
    if not body.text.strip():
        err("متن خالی است")
    pid = int(body.project_id or 1)
    proj = _require_project(pid)
    sid_val: int | None = int(body.series_id) if (body.series_id and int(body.series_id) > 0) else None
    ep_num_val: int | None = int(body.episode_number) if (body.episode_number and int(body.episode_number) > 0) else None
    series_row = None
    if sid_val is not None:
        series_row = db.one("SELECT * FROM series WHERE id=? AND project_id=?", (sid_val, pid))
        if not series_row:
            err("مجموعه انتخاب‌شده یافت نشد", 404)
        if ep_num_val is None:
            st = db.one("SELECT COALESCE(MAX(episode_number), COUNT(*)) AS m FROM episodes WHERE series_id=?", (sid_val,))
            ep_num_val = int((st or {}).get("m") or 0) + 1
    name = body.name.strip()
    if not name and series_row and ep_num_val:
        name = f"{series_row['name']} - قسمت {ep_num_val}"
    if not name:
        err("نام قسمت را وارد کنید")
    s = db.get_settings()
    audio_sec = float(body.audio_sec) if body.audio_sec and body.audio_sec > 0 else None
    wps = float(proj.get("words_per_sec") or s.get("words_per_sec") or 2.5)
    style_fallback = (
        _clean_style(series_row["directing_style"])
        if (series_row and (series_row.get("directing_style") or "").strip())
        else _clean_style(proj.get("directing_style"))
    )
    style = _clean_style(body.directing_style, fallback=style_fallback)
    out_base = proj.get("output_dir") or s["output_dir"]
    label = storage.date_label(s["date_calendar"])
    folder = storage.episode_folder(out_base, label, name)
    eid = db.ex(
        "INSERT INTO episodes(project_id,series_id,episode_number,name,created_at,date_label,folder,mode,workflow_stage,directing_style,source_text,audio_sec,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, sid_val, ep_num_val, name, db.now(), label, str(folder), body.mode, "decoupage" if body.mode == "direct" else "prompts", style, body.text, audio_sec, "draft"),
    )
    if body.mode == "direct":
        plans, wf_stage = decoupage.parse_decoupage_items(body.text)
        if not plans:
            db.ex("DELETE FROM episodes WHERE id=?", (eid,))
            err("هیچ پلانی در متن دکوپاژ تشخیص داده نشد")
        decoupage.retime(plans, total_sec=audio_sec, wps=wps, force=bool(audio_sec))
        _insert_plans(eid, plans)
        db.ex("UPDATE episodes SET workflow_stage=? WHERE id=?", (wf_stage, eid))
        ep_row = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
        saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
        stages = ("decoupage",) if wf_stage == "decoupage" else ("decoupage", "prompts")
        _sync_excel_files_for_episode(ep_row, saved_plans, stages=stages)
        return episode_full(eid)

    db.ex("UPDATE episodes SET status='decoupaging' WHERE id=?", (eid,))
    try:
        limit = int(s.get("max_rules_injected", 15))
        allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None
        eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
        pname = "api" if eff_text_prov == "mock" else eff_text_prov
        if runner.paused and (eff_text_prov == "mock" or pool.pick(pname, allowed=allowed)):
            runner.resume()
        async def _run_decoupage():
            eff_chars = _load_effective_episode_characters(eid)
            return await runner.run_with_failover(
                lambda p: decoupage.auto_decoupage(
                    p, body.text, limit, wps=wps, total_sec=audio_sec, project_id=pid,
                    directing_style=style, exclude_episode_id=eid, return_analysis=True,
                    characters=eff_chars,
                ),
                allowed=allowed,
                provider_override=eff_text_prov,
            )
        from .providers.base import ProviderError
        try:
            (plans, warning, smart_analysis), _ = await _run_decoupage()
        except ProviderError:
            (plans, warning, smart_analysis), _ = await _run_decoupage()
    except asyncio.CancelledError:
        db.ex("DELETE FROM episodes WHERE id=?", (eid,))
        raise
    except (QueuePaused, NoAccount) as e:
        db.ex("DELETE FROM episodes WHERE id=?", (eid,))
        err(str(e) or runner.message or "صف متوقف است")
    except Exception as e:
        db.ex("DELETE FROM episodes WHERE id=?", (eid,))
        err(f"دکوپاژ خودکار ناموفق بود: {e}")
    _insert_plans(eid, plans)
    db.ex(
        "UPDATE episodes SET status='draft', workflow_stage='prompts', error=NULL, warning=?, smart_analysis=? WHERE id=?",
        (warning, smart_analysis or "", eid),
    )
    if style == "smart":
        await _maybe_auto_grow_playbook(pid, eid, trigger="decoupage")
    ep_row = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    _sync_excel_files_for_episode(ep_row, saved_plans, stages=("decoupage", "prompts"))
    return episode_full(eid)


class QuickTestEpisodeIn(BaseModel):
    project_id: Optional[int] = 1
    name: Optional[str] = None
    target_stage: Optional[int] = 1
    prompt_text: Optional[str] = None


@app.post("/api/episodes/quick_test")
def create_quick_test_episode(body: Optional[QuickTestEpisodeIn] = None):
    """Create a prerequisite-free test episode when `free_stage_testing` is enabled in Settings."""
    s = db.get_settings()
    if not s.get("free_stage_testing"):
        err("حالت تست آزاد مراحل در تنظیمات فعال نیست.")
    pid = int((body.project_id if body and body.project_id else 1))
    proj = _require_project(pid)
    target_stage = int(body.target_stage if body and body.target_stage else 1)
    ep_name = ((body.name if body else "") or "").strip() or "قسمت آزمایشی"
    out_base = proj.get("output_dir") or s["output_dir"]
    label = storage.date_label(s["date_calendar"])
    folder = storage.episode_folder(out_base, label, ep_name)
    folder.mkdir(parents=True, exist_ok=True)
    wf_stage = "decoupage" if target_stage <= 1 else "prompts" if target_stage == 2 else "images"
    ep_status = "draft" if target_stage <= 2 else "done"
    prompt_txt = ((body.prompt_text if body else "") or "").strip()
    eid = db.ex(
        "INSERT INTO episodes(project_id,name,created_at,date_label,folder,mode,workflow_stage,directing_style,source_text,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (pid, ep_name, db.now(), label, str(folder), "direct", wf_stage, _clean_style(proj.get("directing_style")), prompt_txt, ep_status),
    )
    sample_nar = prompt_txt or "پلان آزمایشی ۱"
    sample_en = prompt_txt or "A clean test animation scene"
    _insert_plans(
        eid,
        [{
            "number": 1,
            "start_sec": 0.0,
            "end_sec": 4.0,
            "narration": sample_nar,
            "mood": "آزمایشی",
            "director_note": "",
            "is_contrast": 0,
            "frame_text": sample_nar,
            "prompt_en": sample_en,
        }],
    )
    ep_row = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    _sync_excel_files_for_episode(ep_row, saved_plans, stages=("decoupage", "prompts"))
    return episode_full(eid)


@app.post("/api/episodes/from_excel")
async def create_episode_from_excel(
    file: UploadFile = File(...),
    project_id: int = Form(1),
    name: str = Form(""),
    series_id: Optional[int] = Form(None),
    episode_number: Optional[int] = Form(None),
):
    raw = await file.read()
    if not raw:
        err("فایل اکسل خالی است")
    try:
        plans, detected_stage = excel_io.read_plans_excel(raw)
    except Exception as e:
        err(f"خواندن فایل اکسل ناموفق بود: {e}")
    pid = int(project_id or 1)
    proj = _require_project(pid)
    sid_val: int | None = int(series_id) if (series_id and int(series_id) > 0) else None
    ep_num_val: int | None = int(episode_number) if (episode_number and int(episode_number) > 0) else None
    series_row = None
    if sid_val is not None:
        series_row = db.one("SELECT * FROM series WHERE id=? AND project_id=?", (sid_val, pid))
        if not series_row:
            err("مجموعه انتخاب‌شده یافت نشد", 404)
        if ep_num_val is None:
            st = db.one("SELECT COALESCE(MAX(episode_number), COUNT(*)) AS m FROM episodes WHERE series_id=?", (sid_val,))
            ep_num_val = int((st or {}).get("m") or 0) + 1
    s = db.get_settings()
    ep_name = (name or "").strip() or (f"{series_row['name']} - قسمت {ep_num_val}" if series_row and ep_num_val else "") or Path(file.filename or "قسمت جدید").stem or "قسمت جدید"
    style = _clean_style(proj.get("directing_style"))
    out_base = proj.get("output_dir") or s["output_dir"]
    label = storage.date_label(s["date_calendar"])
    folder = storage.episode_folder(out_base, label, ep_name)
    src_lines = []
    for p in plans:
        nar_p = (p.get("narration") or "").strip()
        dec_p = (p.get("decoupage_text") or "").strip()
        if nar_p and dec_p:
            src_lines.append(f"پلان {p['number']}:\nنریشن: {nar_p}\nدکوپاژ: {dec_p}")
        elif dec_p:
            src_lines.append(f"پلان {p['number']}: {dec_p}")
        elif nar_p:
            src_lines.append(f"پلان {p['number']}: {nar_p}")
    src_txt = "\n".join(src_lines)
    eid = db.ex(
        "INSERT INTO episodes(project_id,series_id,episode_number,name,created_at,date_label,folder,mode,workflow_stage,directing_style,source_text,audio_sec,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, sid_val, ep_num_val, ep_name, db.now(), label, str(folder), "direct", detected_stage, style, src_txt, None, "draft"),
    )
    _insert_plans(eid, plans)
    ep_row = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    stages = ("decoupage",) if detected_stage == "decoupage" else ("decoupage", "prompts")
    _sync_excel_files_for_episode(ep_row, saved_plans, stages=stages)
    return episode_full(eid)


class RedecoupageIn(BaseModel):
    feedback: Optional[str] = ""
    directing_style: Optional[str] = None
    audio_sec: Optional[float] = None


@app.post("/api/episodes/{eid}/redecoupage")
async def redecoupage_episode(eid: int, body: RedecoupageIn):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    prev_status = ep["status"]
    if prev_status not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، دکوپاژ مجدد ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان دکوپاژ مجدد نیست؛ ابتدا متوقف کنید.")
    source = (ep.get("source_text") or "").strip()
    if not source and free_test:
        cur_plans = db.q("SELECT narration, frame_text FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
        source = "\n".join((p.get("narration") or p.get("frame_text") or "").strip() for p in cur_plans if (p.get("narration") or p.get("frame_text") or "").strip())
    if not source:
        err("متن اصلی نریشن برای دکوپاژ مجدد موجود نیست")
    pid = int(ep.get("project_id") or 1)
    proj = _require_project(pid)
    s = db.get_settings()
    wps = float(proj.get("words_per_sec") or s.get("words_per_sec") or 2.5)
    style = _clean_style(body.directing_style, fallback=_clean_style(ep.get("directing_style") or proj.get("directing_style")))
    audio_sec = float(body.audio_sec) if body.audio_sec and body.audio_sec > 0 else ep.get("audio_sec")
    limit = int(s.get("max_rules_injected", 15))
    allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None

    restore_status = prev_status if (free_test and prev_status not in ("draft", "decoupaging", "failed")) else "draft"
    db.ex("UPDATE episodes SET status='decoupaging', error=NULL WHERE id=?", (eid,))
    try:
        eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
        pname = "api" if eff_text_prov == "mock" else eff_text_prov
        if runner.paused and (eff_text_prov == "mock" or pool.pick(pname, allowed=allowed)):
            runner.resume()
        async def _run_redo():
            eff_chars = _load_effective_episode_characters(eid)
            return await runner.run_with_failover(
                lambda p: decoupage.auto_decoupage(
                    p, source, limit, wps=wps, total_sec=audio_sec, project_id=pid,
                    directing_style=style, feedback=body.feedback or "",
                    exclude_episode_id=eid, return_analysis=True,
                    characters=eff_chars,
                ),
                allowed=allowed,
                provider_override=eff_text_prov,
            )
        from .providers.base import ProviderError
        try:
            (plans, warning, smart_analysis), _ = await _run_redo()
        except ProviderError:
            (plans, warning, smart_analysis), _ = await _run_redo()
    except asyncio.CancelledError:
        db.ex("UPDATE episodes SET status=? WHERE id=?", (restore_status, eid))
        raise
    except (QueuePaused, NoAccount) as e:
        msg = str(e) or runner.message or "صف متوقف است"
        db.ex("UPDATE episodes SET status=?, error=? WHERE id=?", (restore_status, msg, eid))
        err(msg)
    except Exception as e:
        msg = str(e)[:500]
        db.ex("UPDATE episodes SET status=?, error=? WHERE id=?", (restore_status, msg, eid))
        err(f"دکوپاژ مجدد ناموفق بود: {e}")

    _insert_plans(eid, plans)
    db.ex(
        "UPDATE episodes SET status=?, directing_style=?, audio_sec=?, error=NULL, warning=?, smart_analysis=? WHERE id=?",
        (restore_status, style, audio_sec, warning, smart_analysis or "", eid),
    )
    if style == "smart":
        await _maybe_auto_grow_playbook(pid, eid, trigger="decoupage")
    return episode_full(eid)


class PlanIn(BaseModel):
    number: int
    start_sec: Optional[float] = None
    end_sec: Optional[float] = None
    narration: Optional[str] = ""
    decoupage_text: Optional[str] = ""
    video_note: Optional[str] = ""
    selected_decoupages: Optional[str] = ""
    mood: Optional[str] = ""
    director_note: Optional[str] = ""
    is_contrast: Optional[int] = 0
    frame_text: Optional[str] = ""
    prompt_en: Optional[str] = ""


@app.put("/api/episodes/{eid}/plans")
async def put_plans(eid: int, plans: list[PlanIn]):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",) and not free_test:
        err("پس از شروع تولید، دکوپاژ قابل ویرایش نیست")
    clean = [
        p.model_dump()
        for p in plans
        if (p.narration or "").strip() or (p.decoupage_text or "").strip() or (p.frame_text or "").strip() or (p.prompt_en or "").strip()
    ]
    if not clean:
        err("حداقل یک پلان لازم است")
    prev_plans = db.q("SELECT number, narration, decoupage_text, video_note, selected_decoupages, mood, director_note, frame_text, prompt_en FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    prev_sig = [
        (r["number"], (r["narration"] or "").strip(), (r["decoupage_text"] or "").strip(), (r["video_note"] or "").strip(), (r["selected_decoupages"] or "").strip(), (r["mood"] or "").strip(), (r["director_note"] or "").strip(), (r["frame_text"] or "").strip(), (r["prompt_en"] or "").strip())
        for r in prev_plans
    ]
    new_sig = [
        (int(p["number"]), (p.get("narration") or "").strip(), (p.get("decoupage_text") or "").strip(), (p.get("video_note") or "").strip(), (p.get("selected_decoupages") or "").strip(), (p.get("mood") or "").strip(), (p.get("director_note") or "").strip(), (p.get("frame_text") or "").strip(), (p.get("prompt_en") or "").strip())
        for p in clean
    ]
    _save_plans(eid, clean)
    warning = decoupage.coverage_warning(ep.get("source_text") or "", clean) if ep["mode"] == "narration" else None
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if ep.get("folder") and Path(ep["folder"]).exists():
        storage.write_decoupage_txt(ep["folder"], ep, saved_plans)
    _, lock_warn = _sync_excel_files_for_episode(ep, saved_plans)
    db.ex("UPDATE episodes SET warning=? WHERE id=?", (lock_warn or warning, eid))
    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    if prev_sig != new_sig and (ep.get("directing_style") == "smart" or (proj and proj.get("directing_style") == "smart")):
        _schedule_background_playbook_grow(pid, eid, trigger="user_edit")
    return episode_full(eid)


class GeneratePromptsIn(BaseModel):
    feedback: Optional[str] = ""
    directing_style: Optional[str] = None


class StageSwitchIn(BaseModel):
    stage: str  # decoupage | prompts


@app.post("/api/episodes/{eid}/stage")
def set_episode_stage(eid: int, body: StageSwitchIn):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",) and not free_test:
        err("در این وضعیت امکان تغییر مرحله نیست")
    st = "decoupage" if body.stage == "decoupage" else "prompts"
    db.ex("UPDATE episodes SET workflow_stage=? WHERE id=?", (st, eid))
    ep["workflow_stage"] = st
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    _sync_excel_files_for_episode(ep, plans, stages=(st,))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/expand_decoupages")
def expand_episode_decoupages_route(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، تفکیک شات‌ها ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان تفکیک شات‌ها نیست؛ ابتدا متوقف کنید.")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if not plans:
        err("هیچ پلانی برای تفکیک وجود ندارد.")
    expanded = decoupage.expand_selected_decoupages(plans)
    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    s = db.get_settings()
    wps = float((proj or {}).get("words_per_sec") or s.get("words_per_sec") or 2.5)
    if len(expanded) != len(plans) and ep.get("audio_sec") and ep.get("audio_align_status") != "done":
        decoupage.retime(expanded, total_sec=ep.get("audio_sec"), wps=wps, force=True)
    _save_plans(eid, expanded)
    db.ex("UPDATE episodes SET workflow_stage='prompts' WHERE id=?", (eid,))
    ep_updated = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if ep_updated.get("folder") and Path(ep_updated["folder"]).exists():
        storage.write_decoupage_txt(ep_updated["folder"], ep_updated, saved_plans)
    _, lock_warn = _sync_excel_files_for_episode(ep_updated, saved_plans, stages=("decoupage", "prompts"))
    if lock_warn:
        db.ex("UPDATE episodes SET warning=? WHERE id=?", (lock_warn, eid))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/generate_prompts")
async def generate_prompts_endpoint(eid: int, body: Optional[GeneratePromptsIn] = None):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    prev_status = ep["status"]
    if prev_status not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، تولید مجدد پرامپت ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان تولید مجدد پرامپت نیست؛ ابتدا متوقف کنید.")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if not plans:
        err("هیچ پلانی برای تولید پرامپت وجود ندارد")
    pid = int(ep.get("project_id") or 1)
    proj = _require_project(pid)
    s = db.get_settings()
    style = _clean_style(body.directing_style if body else None, fallback=_clean_style(ep.get("directing_style") or proj.get("directing_style")))
    feedback = (body.feedback if body else "") or ""
    limit = int(s.get("max_rules_injected", 15))
    allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None
    eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
    pname = "api" if eff_text_prov == "mock" else eff_text_prov

    effective_plans = decoupage.expand_selected_decoupages(plans)
    expanded_changed = len(effective_plans) != len(plans)
    wps = float(proj.get("words_per_sec") or s.get("words_per_sec") or 2.5)

    restore_status = prev_status if (free_test and prev_status not in ("draft", "decoupaging", "failed")) else "draft"
    db.ex("UPDATE episodes SET status='decoupaging', error=NULL WHERE id=?", (eid,))
    try:
        if runner.paused and (eff_text_prov == "mock" or pool.pick(pname, allowed=allowed)):
            runner.resume()

        ep_chars = _load_effective_episode_characters(eid)
        ep_vb = (ep.get("visual_bible") or "").strip()
        ep_series_ctx = _series_context_for_episode(ep)
        run_critic = bool(s.get("director_critic_pass", False))

        async def _run_gen():
            return await runner.run_with_failover(
                lambda p: decoupage.generate_prompts_for_plans(
                    p, effective_plans, limit, project_id=pid, directing_style=style, feedback=feedback,
                    exclude_episode_id=eid, return_analysis=True, characters=ep_chars,
                    visual_bible=ep_vb, run_critic=run_critic, series_context=ep_series_ctx,
                ),
                allowed=allowed,
                provider_override=eff_text_prov,
            )

        from .providers.base import ProviderError
        try:
            (merged_plans, smart_analysis), _ = await _run_gen()
        except ProviderError:
            (merged_plans, smart_analysis), _ = await _run_gen()
    except asyncio.CancelledError:
        db.ex("UPDATE episodes SET status=? WHERE id=?", (restore_status, eid))
        raise
    except (QueuePaused, NoAccount) as e:
        msg = str(e) or runner.message or "صف متوقف است"
        db.ex("UPDATE episodes SET status=?, error=? WHERE id=?", (restore_status, msg, eid))
        err(msg)
    except Exception as e:
        msg = str(e)[:500]
        db.ex("UPDATE episodes SET status=?, error=? WHERE id=?", (restore_status, msg, eid))
        err(f"تولید پرامپت ناموفق بود: {e}")

    if expanded_changed and ep.get("audio_sec") and ep.get("audio_align_status") != "done":
        decoupage.retime(merged_plans, total_sec=ep.get("audio_sec"), wps=wps, force=True)

    _save_plans(eid, merged_plans)
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if ep.get("folder"):
        Path(ep["folder"]).mkdir(parents=True, exist_ok=True)
        storage.write_decoupage_txt(ep["folder"], ep, saved_plans)
    _, lock_warn = _sync_excel_files_for_episode(ep, saved_plans, stages=("decoupage", "prompts"))
    db.ex(
        "UPDATE episodes SET status=?, workflow_stage='prompts', directing_style=?, error=NULL, warning=?, smart_analysis=CASE WHEN ?!='' THEN ? ELSE smart_analysis END WHERE id=?",
        (restore_status, style, lock_warn, smart_analysis or "", smart_analysis or "", eid),
    )
    if style == "smart":
        await _maybe_auto_grow_playbook(pid, eid, trigger="decoupage")
    return episode_full(eid)


@app.get("/api/episodes/{eid}/excel")
def download_episode_excel(eid: int, stage: str = ""):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    st = "prompts" if (stage or ep.get("workflow_stage") or "prompts") == "prompts" else "decoupage"
    folder = (ep.get("folder") or "").strip()
    if not folder:
        err("پوشه قسمت تنظیم نشده است")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    out = excel_io.excel_path(folder, st)
    if not out.is_file():
        _, lock_warn = _sync_excel_files_for_episode(ep, plans, stages=(st,))
        if not out.is_file():
            err(lock_warn or "ساخت فایل اکسل ناموفق بود")
    else:
        try:
            proj = db.get_project(int(ep.get("project_id") or 1))
            excel_io.write_episode_excel(folder, ep, plans, project_name=proj["name"] if proj else "", stage=st)
        except PermissionError:
            pass
    dl_name = quote(f"{storage.safe_name(ep['name'])}_{'02_prompts' if st == 'prompts' else '01_decoupage'}.xlsx")
    return FileResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename=\"{out.name}\"; filename*=UTF-8''{dl_name}",
            "Cache-Control": "no-cache",
        },
    )


@app.post("/api/episodes/{eid}/excel/open")
def open_episode_excel(eid: int, stage: str = ""):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    st = "prompts" if (stage or ep.get("workflow_stage") or "prompts") == "prompts" else "decoupage"
    folder = (ep.get("folder") or "").strip()
    if not folder:
        err("پوشه قسمت تنظیم نشده است")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    out = excel_io.excel_path(folder, st)
    try:
        proj = db.get_project(int(ep.get("project_id") or 1))
        excel_io.write_episode_excel(folder, ep, plans, project_name=proj["name"] if proj else "", stage=st)
    except PermissionError:
        # File is already open in Microsoft Excel — still bring it to focus below if it exists
        pass
    if not out.is_file():
        err("ساخت فایل اکسل ناموفق بود")
    res = _open_local_file(out)
    if not res.get("ok"):
        err(res.get("error") or "باز کردن فایل اکسل ناموفق بود")
    return res


@app.post("/api/episodes/{eid}/excel/sync")
def sync_episode_excel(eid: int, stage: str = ""):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، همگام‌سازی اکسل ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان همگام‌سازی اکسل نیست؛ ابتدا متوقف کنید.")
    st = "prompts" if (stage or ep.get("workflow_stage") or "prompts") == "prompts" else "decoupage"
    folder = (ep.get("folder") or "").strip()
    if not folder:
        err("پوشه قسمت تنظیم نشده است")
    src = excel_io.excel_path(folder, st)
    if not src.is_file():
        err(f"فایل اکسل {src.name} در پوشه قسمت یافت نشد")
    try:
        imported_plans, _ = excel_io.read_plans_excel(src)
    except Exception as e:
        err(f"خواندن فایل اکسل ناموفق بود: {e}")

    existing_by_num = {int(r["number"]): r for r in db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))}
    if st == "decoupage":
        for p in imported_plans:
            old = existing_by_num.get(int(p["number"]))
            if old:
                p["start_sec"] = old.get("start_sec")
                p["end_sec"] = old.get("end_sec")
                p["mood"] = old.get("mood") or ""
                p["director_note"] = old.get("director_note") or ""
                p["is_contrast"] = old.get("is_contrast") or 0
                if not p.get("decoupage_text"):
                    p["decoupage_text"] = old.get("decoupage_text") or ""
                if (p.get("decoupage_text") or "").strip() == (old.get("decoupage_text") or "").strip():
                    p["selected_decoupages"] = old.get("selected_decoupages") or ""
                if not p.get("video_note"):
                    p["video_note"] = old.get("video_note") or ""
                if not p["frame_text"]:
                    p["frame_text"] = old.get("frame_text") or ""
                if not p["prompt_en"]:
                    p["prompt_en"] = old.get("prompt_en") or ""
    else:
        for p in imported_plans:
            old = existing_by_num.get(int(p["number"]))
            if old:
                p["start_sec"] = old.get("start_sec")
                p["end_sec"] = old.get("end_sec")
                p["mood"] = old.get("mood") or ""
                p["director_note"] = old.get("director_note") or ""
                p["is_contrast"] = old.get("is_contrast") or 0
                if not p.get("decoupage_text"):
                    p["decoupage_text"] = old.get("decoupage_text") or ""
                if (p.get("decoupage_text") or "").strip() == (old.get("decoupage_text") or "").strip():
                    p["selected_decoupages"] = old.get("selected_decoupages") or ""
                if not p.get("video_note"):
                    p["video_note"] = old.get("video_note") or ""

    _save_plans(eid, imported_plans)
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    _, lock_warn = _sync_excel_files_for_episode(ep, saved_plans, stages=(st,))
    if lock_warn:
        db.ex("UPDATE episodes SET warning=? WHERE id=?", (lock_warn, eid))
    else:
        db.ex("UPDATE episodes SET warning=NULL WHERE id=?", (eid,))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/excel/import")
async def import_episode_excel(eid: int, file: UploadFile = File(...), stage: str = Form("")):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، جایگزینی اکسل ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان جایگزینی اکسل نیست؛ ابتدا متوقف کنید.")
    raw = await file.read()
    if not raw:
        err("فایل اکسل خالی است")
    try:
        imported_plans, detected_stage = excel_io.read_plans_excel(raw)
    except Exception as e:
        err(f"خواندن فایل اکسل ناموفق بود: {e}")

    target_stage = stage.strip() if stage.strip() in ("decoupage", "prompts") else detected_stage
    existing_by_num = {int(r["number"]): r for r in db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))}
    for p in imported_plans:
        old = existing_by_num.get(int(p["number"]))
        if old:
            p["start_sec"] = old.get("start_sec")
            p["end_sec"] = old.get("end_sec")
            p["mood"] = old.get("mood") or ""
            p["director_note"] = old.get("director_note") or ""
            p["is_contrast"] = old.get("is_contrast") or 0
            if not p.get("decoupage_text"):
                p["decoupage_text"] = old.get("decoupage_text") or ""
            if (p.get("decoupage_text") or "").strip() == (old.get("decoupage_text") or "").strip():
                p["selected_decoupages"] = old.get("selected_decoupages") or ""
            if not p.get("video_note"):
                p["video_note"] = old.get("video_note") or ""
            if target_stage == "decoupage":
                if not p["frame_text"]:
                    p["frame_text"] = old.get("frame_text") or ""
                if not p["prompt_en"]:
                    p["prompt_en"] = old.get("prompt_en") or ""

    _save_plans(eid, imported_plans)
    db.ex("UPDATE episodes SET workflow_stage=?, warning=NULL WHERE id=?", (target_stage, eid))
    ep_updated = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    stages = ("decoupage",) if target_stage == "decoupage" else ("decoupage", "prompts")
    _sync_excel_files_for_episode(ep_updated, saved_plans, stages=stages)
    if ep_updated.get("folder") and Path(ep_updated["folder"]).exists():
        storage.write_decoupage_txt(ep_updated["folder"], ep_updated, saved_plans)
    return episode_full(eid)


@app.put("/api/episodes/{eid}")
def update_episode(eid: int, body: EpisodeUpdateIn):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    if body.name is not None:
        new_name = body.name.strip()
        if not new_name:
            err("نام قسمت نمی‌تواند خالی باشد")
        if new_name != ep["name"]:
            if _has_running_job(eid):
                err("هنگام ساخت تصویر امکان تغییر نام قسمت نیست؛ ابتدا متوقف کنید.")
            old_folder = Path(ep["folder"])
            s = db.get_settings()
            proj = db.get_project(int(ep.get("project_id") or 1))
            label = ep.get("date_label") or storage.date_label(s["date_calendar"])
            fallback_base = str(proj["output_dir"]) if proj else str(s["output_dir"])
            base = str(old_folder.parent) if old_folder.parent.exists() else fallback_base
            new_folder = storage.episode_folder(base, label, new_name)
            old_str, new_str = str(old_folder), str(new_folder)
            if old_folder.exists() and old_str != new_str:
                new_folder.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(old_str, new_str)
            db.ex(
                "UPDATE images SET path=REPLACE(path, ?, ?) "
                "WHERE plan_id IN (SELECT id FROM plans WHERE episode_id=?) AND path IS NOT NULL",
                (old_str, new_str, eid),
            )
            db.ex(
                "UPDATE plan_videos SET path=REPLACE(path, ?, ?) "
                "WHERE plan_id IN (SELECT id FROM plans WHERE episode_id=?) AND path IS NOT NULL",
                (old_str, new_str, eid),
            )
            db.ex(
                "UPDATE episodes SET audio_path=REPLACE(audio_path, ?, ?) "
                "WHERE id=? AND audio_path IS NOT NULL",
                (old_str, new_str, eid),
            )
            db.ex("UPDATE episodes SET name=?, folder=? WHERE id=?", (new_name, new_str, eid))
            ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
            if Path(ep["folder"]).exists():
                plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
                storage.write_decoupage_txt(ep["folder"], ep, plans)
    if body.audio_sec is not None:
        val = float(body.audio_sec) if body.audio_sec > 0 else None
        db.ex("UPDATE episodes SET audio_sec=? WHERE id=?", (val, eid))
    if body.series_id is not None:
        sid_raw = int(body.series_id)
        if sid_raw <= 0:
            db.ex("UPDATE episodes SET series_id=NULL, episode_number=NULL WHERE id=?", (eid,))
        else:
            srow = db.one("SELECT id FROM series WHERE id=? AND project_id=?", (sid_raw, int(ep.get("project_id") or 1)))
            if not srow:
                err("مجموعه یافت نشد", 404)
            next_num = body.episode_number if (body.episode_number and body.episode_number > 0) else None
            if next_num is None and ep.get("series_id") != sid_raw:
                st = db.one("SELECT COALESCE(MAX(episode_number), COUNT(*)) AS m FROM episodes WHERE series_id=?", (sid_raw,))
                next_num = int((st or {}).get("m") or 0) + 1
            if next_num is not None:
                db.ex("UPDATE episodes SET series_id=?, episode_number=? WHERE id=?", (sid_raw, int(next_num), eid))
            else:
                db.ex("UPDATE episodes SET series_id=? WHERE id=?", (sid_raw, eid))
    elif body.episode_number is not None:
        ep_n = int(body.episode_number) if body.episode_number > 0 else None
        db.ex("UPDATE episodes SET episode_number=? WHERE id=?", (ep_n, eid))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/duplicate")
def duplicate_episode(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    s = db.get_settings()
    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    out_base = proj["output_dir"] if proj else s["output_dir"]
    label = storage.date_label(s["date_calendar"])
    new_name = f"{ep['name']} (کپی)"
    folder = storage.episode_folder(out_base, label, new_name)
    sid_val = ep.get("series_id")
    ep_num_val = None
    if sid_val:
        st = db.one("SELECT COALESCE(MAX(episode_number), COUNT(*)) AS m FROM episodes WHERE series_id=?", (int(sid_val),))
        ep_num_val = int((st or {}).get("m") or 0) + 1
    new_id = db.ex(
        "INSERT INTO episodes(project_id,series_id,episode_number,name,created_at,date_label,folder,mode,workflow_stage,directing_style,source_text,audio_sec,warning,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, sid_val, ep_num_val, new_name, db.now(), label, str(folder), ep["mode"],
         "decoupage" if ep.get("workflow_stage") == "decoupage" else "prompts",
         ep.get("directing_style") or "balanced", ep.get("source_text") or "",
         ep.get("audio_sec"), ep.get("warning"), "draft"),
    )
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    _insert_plans(new_id, plans)
    new_ep = db.one("SELECT * FROM episodes WHERE id=?", (new_id,))
    new_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (new_id,))
    _sync_excel_files_for_episode(new_ep, new_plans)
    return episode_full(new_id)


@app.post("/api/episodes/{eid}/edit")
def edit_episode(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    if _has_running_job(eid):
        err("ابتدا تصویر در حال تولید را متوقف کنید.")
    db.ex(
        "DELETE FROM jobs WHERE state!='running' AND image_id IN "
        "(SELECT i.id FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=?)",
        (eid,),
    )
    db.ex("UPDATE episodes SET status='draft', workflow_stage='prompts' WHERE id=?", (eid,))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/stop")
def stop_episode(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    db.ex(
        "DELETE FROM jobs WHERE state='queued' AND image_id IN "
        "(SELECT i.id FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=?)",
        (eid,),
    )
    db.ex("UPDATE episodes SET status='stopped' WHERE id=?", (eid,))
    return episode_full(eid)


@app.post("/api/episodes/{eid}/start")
def start_episode(eid: int, body: Optional[dict[str, Any]] = None):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("یافت نشد", 404)
    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    free_test = bool(db.get_setting("free_stage_testing"))
    if not skill_loader.get_prompt(pid) and not free_test:
        err("پرامپت ثابت این پروژه تنظیم نشده است")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if not plans:
        err("هیچ پلانی برای تولید تصویر وجود ندارد.")
    if not free_test and not any(((p.get("prompt_en") or "").strip() or (p.get("frame_text") or "").strip()) for p in plans):
        err("ابتدا در مرحله ۲ پرامپت پلان‌ها را بسازید.")
    default_n = proj["images_per_plan"] if proj else db.get_setting("images_per_plan")
    n = int((body or {}).get("images_per_plan") or default_n or 2)
    db.ex("UPDATE episodes SET workflow_stage='images' WHERE id=?", (eid,))
    _sync_excel_files_for_episode(ep, plans, stages=("decoupage", "prompts"))
    enqueue_episode(eid, max(1, min(4, n)))
    if runner.paused and runner.message.startswith("هیچ اکانت"):
        runner.resume()
    runner.kick()
    return episode_full(eid)


@app.get("/api/episodes/{eid}/decoupage.txt")
def export_decoupage_txt(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    txt = storage.render_decoupage_txt(ep, plans)
    fname = quote(storage.safe_name(ep["name"]) + "_decoupage.txt")
    return Response(
        content=txt.encode("utf-8-sig"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=\"decoupage.txt\"; filename*=UTF-8''{fname}"},
    )


@app.delete("/api/episodes/{eid}")
def delete_episode(eid: int, files: int = 0):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    if _has_running_job(eid):
        err("هنگام ساخت تصویر امکان حذف قسمت نیست؛ ابتدا متوقف کنید.")
    folder = ep.get("folder")
    db.ex("DELETE FROM episodes WHERE id=?", (eid,))
    ep_char_dir = REFS_DIR / f"episode_{eid}"
    if ep_char_dir.exists():
        shutil.rmtree(ep_char_dir, ignore_errors=True)
    if files and folder:
        fp = Path(folder).resolve()
        proj = db.get_project(int(ep.get("project_id") or 1))
        out_root = Path(str(proj["output_dir"] if proj else db.get_setting("output_dir"))).resolve()
        if fp.exists() and fp != out_root and fp != fp.parent:
            shutil.rmtree(fp, ignore_errors=True)
    return {"ok": True}


@app.post("/api/episodes/{eid}/retry_failed")
def retry_failed(eid: int):
    for im in db.q("SELECT i.id FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=? AND i.status='failed'", (eid,)):
        enqueue_regenerate(im["id"], priority=5)
    runner.kick()
    return episode_full(eid)


@app.get("/api/preview_prompt")
def preview_prompt(frame: str = "…", project_id: int = 1):
    return {"prompt": build_image_prompt(skill_loader.get_prompt(project_id), frame, int(db.get_setting("max_rules_injected") or 15), project_id=project_id)}


# ---- Stage 4: Adobe Premiere Pro timeline & audio --------------------------
def _load_plans_with_images(eid: int) -> list[dict]:
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    for p in plans:
        p["images"] = db.q("SELECT * FROM images WHERE plan_id=? ORDER BY idx", (p["id"],))
        p["videos"] = _load_plan_videos(p["id"])
    return plans


def _clean_video_mode(val: Optional[str]) -> str:
    m = (val or "images_only").strip().lower()
    return m if m in ("images_only", "replace_with_videos", "video_overlay") else "images_only"


def _selected_video_clips_for_plans(plans: list[dict]) -> dict[int, dict]:
    clips: dict[int, dict] = {}
    for p in plans:
        for v in p.get("videos") or []:
            vp = (v.get("path") or "").strip()
            if v.get("status") == "done" and vp and Path(vp).is_file():
                clips[int(p["id"])] = v
                break
    return clips


@app.get("/api/system/premiere")
def system_premiere_info():
    return {
        "installations": premiere.detect_premiere_installations(),
        "preferred": db.get_setting("premiere_version") or "auto",
        "bridge": premiere.bridge_status(),
    }


@app.post("/api/system/premiere/install_plugin")
def install_premiere_plugin():
    try:
        res = premiere.install_cep_extension()
    except Exception as e:
        err(f"نصب پلاگین پریمیر ناموفق بود: {e}")
    return {**res, "bridge": premiere.bridge_status()}


class PremiereAckIn(BaseModel):
    ok: bool = True
    message: Optional[str] = ""


@app.get("/api/premiere/pending")
def premiere_bridge_pending(project: str = ""):
    job = premiere.pop_pending_job(project)
    return {"ok": True, "job": job}


@app.get("/api/premiere/latest")
def premiere_bridge_latest(project: str = ""):
    job = premiere.get_latest_job(project)
    return {"ok": True, "job": job}


@app.post("/api/premiere/ack/{job_id}")
def premiere_bridge_ack(job_id: str, body: PremiereAckIn):
    res = premiere.ack_job(job_id, body.ok, body.message or "")
    return {"ok": True, "result": res}


@app.get("/api/episodes/{eid}/audio")
def get_episode_audio(eid: int):
    ep = db.one("SELECT audio_path FROM episodes WHERE id=?", (eid,))
    if not ep or not ep.get("audio_path"):
        err("فایل صوتی یافت نشد", 404)
    p = Path(ep["audio_path"])
    if not p.is_file():
        err("فایل صوتی روی دیسک یافت نشد", 404)
    ext_mime = {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
    }
    mime = ext_mime.get(p.suffix.lower()) or mimetypes.guess_type(str(p))[0] or "audio/mpeg"
    return FileResponse(p, media_type=mime, headers={"Cache-Control": "no-cache"})


@app.post("/api/episodes/{eid}/audio")
async def upload_episode_audio(
    eid: int,
    file: UploadFile = File(...),
    duration_sec: Optional[float] = Form(None),
    auto_retime: bool = Form(True),
):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    raw = await file.read()
    if not raw:
        err("فایل صوتی خالی است")
    ext = Path(file.filename or "narration.mp3").suffix.lower()
    if ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"):
        err("فرمت صوتی پشتیبانی نمی‌شود (mp3, wav, m4a, aac, ogg, flac مجاز است)")
    folder = Path(ep["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    # Remove any previous narration audio with different extension
    for old_f in folder.glob("narration.*"):
        if old_f.suffix.lower() in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac") and old_f.suffix.lower() != ext:
            old_f.unlink(missing_ok=True)
    out = folder / f"narration{ext}"
    out.write_bytes(raw)

    measured = storage.measure_audio_duration(out)
    final_sec = measured if (measured and measured > 0) else (float(duration_sec) if duration_sec and duration_sec > 0 else None)
    if final_sec is not None:
        final_sec = round(float(final_sec), 2)
        db.ex("UPDATE episodes SET audio_path=?, audio_sec=? WHERE id=?", (str(out), final_sec, eid))
    else:
        db.ex("UPDATE episodes SET audio_path=? WHERE id=?", (str(out), eid))

    # Automatically retime plans to match exact narration duration when requested
    if auto_retime and final_sec and final_sec > 0:
        plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
        if plans:
            proj = db.get_project(int(ep.get("project_id") or 1))
            wps = float((proj or {}).get("words_per_sec") or db.get_setting("words_per_sec") or 2.5)
            decoupage.retime(plans, total_sec=final_sec, wps=wps, force=True)
            for p in plans:
                db.ex("UPDATE plans SET start_sec=?, end_sec=? WHERE id=?", (p["start_sec"], p["end_sec"], p["id"]))
            ep_updated = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
            storage.write_decoupage_txt(ep_updated["folder"], ep_updated, plans)
            _sync_excel_files_for_episode(ep_updated, plans)
    if (
        db.get_setting("audio_align_auto")
        and not os.environ.get("DECOUPAGE_TEST_MODE")
        and db.one("SELECT id FROM plans WHERE episode_id=? LIMIT 1", (eid,))
    ):
        _schedule_audio_alignment(eid)
    return episode_full(eid)


@app.delete("/api/episodes/{eid}/audio")
def delete_episode_audio(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    old_path = (ep.get("audio_path") or "").strip()
    if old_path and ep.get("folder"):
        try:
            op = Path(old_path).resolve()
            fp = Path(ep["folder"]).resolve()
            if op.is_file() and op.parent == fp:
                op.unlink(missing_ok=True)
        except Exception:
            pass
    db.ex("UPDATE episodes SET audio_path=NULL, audio_align_status='', audio_align_error='' WHERE id=?", (eid,))
    return episode_full(eid)


_bg_align_tasks: dict[int, asyncio.Task] = {}


def _schedule_audio_alignment(eid: int) -> None:
    prev = _bg_align_tasks.get(eid)
    if prev and not prev.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    db.ex("UPDATE episodes SET audio_align_status='running', audio_align_error='' WHERE id=?", (eid,))

    async def _run():
        try:
            await asyncio.to_thread(audio_align.align_episode_audio_sync, eid)
        except Exception:
            return

    _bg_align_tasks[eid] = loop.create_task(_run())


@app.post("/api/episodes/{eid}/align_audio")
async def align_episode_audio_route(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    ap_str = (ep.get("audio_path") or "").strip()
    if not ap_str or not Path(ap_str).is_file():
        err("ابتدا فایل صوتی نریشن را آپلود کنید.")
    if not db.one("SELECT id FROM plans WHERE episode_id=? LIMIT 1", (eid,)):
        err("هیچ پلانی برای هم‌ترازی وجود ندارد.")
    _schedule_audio_alignment(eid)
    return episode_full(eid)


def _clean_premiere_fps(raw_fps) -> int | float:
    try:
        val = float(raw_fps or 25)
    except Exception:
        return 25
    if abs(val - 29.97) < 0.05:
        return 29.97
    iv = int(round(val))
    return iv if iv in (24, 25, 30, 50, 60) else 25


@app.get("/api/episodes/{eid}/premiere/xml")
def download_premiere_xml(eid: int, fps: float = 0.0, default_sec: float = 0.0, timing_mode: str = "", video_mode: str = "images_only"):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    s = db.get_settings()
    fps_val = _clean_premiere_fps(fps or s.get("premiere_fps") or 25)
    def_sec = float(default_sec or s.get("premiere_default_sec") or 4.0)
    default_t_mode = "decoupage" if ep.get("audio_align_status") == "done" else str(s.get("premiere_timing_mode") or "fixed")
    t_mode = (timing_mode or default_t_mode).strip().lower()
    if t_mode not in ("fixed", "decoupage"):
        t_mode = "fixed"
    v_mode = _clean_video_mode(video_mode)
    plans = _load_plans_with_images(eid)
    v_clips = _selected_video_clips_for_plans(plans) if v_mode != "images_only" else None
    proj = db.get_project(int(ep.get("project_id") or 1))
    seq_w = int((proj or {}).get("width") or 1920)
    seq_h = int((proj or {}).get("height") or 1080)
    try:
        xml_path, _ = premiere.build_premiere_xml(
            ep,
            plans,
            fps=fps_val,
            default_sec=def_sec,
            width=seq_w,
            height=seq_h,
            audio_path=ep.get("audio_path"),
            timing_mode=t_mode,
            video_clips=v_clips,
            video_mode=v_mode,
            audio_mode=str((proj or {}).get("premiere_audio_mode") or "full"),
        )
    except ValueError as e:
        err(str(e))
    dl_name = quote(f"{storage.safe_name(ep['name'])}_premiere.xml")
    return FileResponse(
        xml_path,
        media_type="application/xml",
        headers={
            "Content-Disposition": f"attachment; filename=\"premiere_timeline.xml\"; filename*=UTF-8''{dl_name}",
            "Cache-Control": "no-cache",
        },
    )


class PremiereOpenIn(BaseModel):
    version: Optional[str] = None
    fps: Optional[float] = None
    default_sec: Optional[float] = None
    timing_mode: Optional[str] = None
    video_mode: Optional[str] = None


@app.post("/api/episodes/{eid}/premiere/open")
def open_episode_in_premiere(eid: int, body: Optional[PremiereOpenIn] = None):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    s = db.get_settings()
    patch: dict[str, Any] = {}
    if body and body.version is not None:
        patch["premiere_version"] = body.version
    if body and body.fps is not None:
        cf = _clean_premiere_fps(body.fps)
        if cf in (24, 25, 29.97, 30, 50, 60):
            patch["premiere_fps"] = cf
    if body and body.default_sec is not None and float(body.default_sec) >= 0.5:
        patch["premiere_default_sec"] = float(body.default_sec)
    if body and body.timing_mode in ("fixed", "decoupage"):
        patch["premiere_timing_mode"] = body.timing_mode
    if patch:
        db.set_settings(patch)
        s.update(patch)

    fps_val = _clean_premiere_fps(s.get("premiere_fps") or 25)
    def_sec = float(s.get("premiere_default_sec") or 4.0)
    if body and body.timing_mode in ("fixed", "decoupage"):
        t_mode = body.timing_mode
    elif ep.get("audio_align_status") == "done":
        t_mode = "decoupage"
    else:
        t_mode = str(s.get("premiere_timing_mode") or "fixed")
    pref_ver = str(s.get("premiere_version") or "auto")
    v_mode = _clean_video_mode(body.video_mode if body else None)
    plans = _load_plans_with_images(eid)
    v_clips = _selected_video_clips_for_plans(plans) if v_mode != "images_only" else None
    proj = db.get_project(int(ep.get("project_id") or 1))
    seq_w = int((proj or {}).get("width") or 1920)
    seq_h = int((proj or {}).get("height") or 1080)
    try:
        xml_path, summary = premiere.build_premiere_xml(
            ep,
            plans,
            fps=fps_val,
            default_sec=def_sec,
            width=seq_w,
            height=seq_h,
            audio_path=ep.get("audio_path"),
            timing_mode=t_mode,
            video_clips=v_clips,
            video_mode=v_mode,
            audio_mode=str((proj or {}).get("premiere_audio_mode") or "full"),
        )
        res = premiere.launch_premiere(
            xml_path,
            preferred_version=pref_ver,
            episode_name=ep["name"],
            project_name=str((proj or {}).get("name") or ""),
        )
    except (ValueError, FileNotFoundError) as e:
        err(str(e))
    except Exception as e:
        err(f"باز کردن پریمیر ناموفق بود: {e}")
    return {**res, "summary": summary, "bridge": premiere.bridge_status()}


@app.post("/api/episodes/{eid}/premiere/reveal")
def reveal_episode_premiere_xml(eid: int, body: Optional[PremiereOpenIn] = None):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    s = db.get_settings()
    fps_val = _clean_premiere_fps((body.fps if body and body.fps else s.get("premiere_fps")) or 25)
    def_sec = float((body.default_sec if body and body.default_sec else s.get("premiere_default_sec")) or 4.0)
    if body and body.timing_mode in ("fixed", "decoupage"):
        t_mode = body.timing_mode
    elif ep.get("audio_align_status") == "done":
        t_mode = "decoupage"
    else:
        t_mode = str(s.get("premiere_timing_mode") or "fixed")
    v_mode = _clean_video_mode(body.video_mode if body else None)
    plans = _load_plans_with_images(eid)
    v_clips = _selected_video_clips_for_plans(plans) if v_mode != "images_only" else None
    proj = db.get_project(int(ep.get("project_id") or 1))
    seq_w = int((proj or {}).get("width") or 1920)
    seq_h = int((proj or {}).get("height") or 1080)
    try:
        xml_path, summary = premiere.build_premiere_xml(
            ep,
            plans,
            fps=fps_val,
            default_sec=def_sec,
            width=seq_w,
            height=seq_h,
            audio_path=ep.get("audio_path"),
            timing_mode=t_mode,
            video_clips=v_clips,
            video_mode=v_mode,
            audio_mode=str((proj or {}).get("premiere_audio_mode") or "full"),
        )
        res = premiere.reveal_xml_in_explorer(xml_path)
    except ValueError as e:
        err(str(e))
    return {**res, "summary": summary}


# ---- Stage 5: AI Video Generation & Guided Manual Web Workflow -------------
def _reveal_file_in_explorer(file_path: str | Path) -> dict:
    p = Path(file_path)
    if not p.is_file():
        err("فایل یافت نشد", 404)
    resolved = p.resolve()
    try:
        if sys.platform.startswith("win") or os.name == "nt":
            subprocess.Popen(["explorer", f"/select,{resolved}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(resolved)])
        else:
            subprocess.Popen(["xdg-open", str(resolved.parent)])
    except Exception as e:
        return {"ok": False, "path": str(resolved), "error": str(e)}
    return {"ok": True, "path": str(resolved)}


def _format_video_row(v: dict) -> dict:
    row = dict(v)
    vp = (row.get("path") or "").strip()
    row["url"] = (
        f"/api/videos/{row['id']}/file?v={row['id']}"
        if row.get("status") == "done" and vp and Path(vp).is_file()
        else None
    )
    return row


class VideoOpenSiteIn(BaseModel):
    site_id: Optional[str] = None
    url: Optional[str] = None
    account_id: Optional[int] = None
    video_account_id: Optional[int] = None


class VideoAccountIn(BaseModel):
    name: str
    email: Optional[str] = None
    site_id: Optional[str] = ""


class VideoAccountUpdateIn(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    site_id: Optional[str] = None


class VideoAccountLoginIn(BaseModel):
    site_id: Optional[str] = None
    url: Optional[str] = None


def _public_video_account(row: dict) -> dict:
    from .providers.web_provider import has_saved_profile

    d = dict(row)
    fake_acct = {
        "id": d["id"],
        "name": d["name"],
        "profile_dir": d.get("profile_dir") or str(PROFILES_DIR / f"video_acct_{d['id']}"),
    }
    d["has_saved_profile"] = has_saved_profile(fake_acct)
    return d


@app.get("/api/video_accounts")
def list_video_accounts():
    s = db.get_settings()
    rows = db.q("SELECT * FROM video_accounts ORDER BY id DESC")
    return {
        "accounts": [_public_video_account(r) for r in rows],
        "active_id": s.get("video_active_account_id"),
    }


@app.post("/api/video_accounts")
def create_video_account(body: VideoAccountIn):
    name = (body.name or "").strip()
    if not name:
        err("نام اکانت ویدیو را وارد کنید")
    email = (body.email or "").strip() or None
    site_id = (body.site_id or "").strip()
    vid = db.ex(
        "INSERT INTO video_accounts(name,email,site_id,created_at) VALUES(?,?,?,?)",
        (name, email, site_id, db.now()),
    )
    pdir = PROFILES_DIR / f"video_acct_{vid}"
    pdir.mkdir(parents=True, exist_ok=True)
    db.ex("UPDATE video_accounts SET profile_dir=? WHERE id=?", (str(pdir), vid))
    return _public_video_account(db.one("SELECT * FROM video_accounts WHERE id=?", (vid,)))


@app.put("/api/video_accounts/{vid}")
def update_video_account(vid: int, body: VideoAccountUpdateIn):
    row = db.one("SELECT * FROM video_accounts WHERE id=?", (vid,))
    if not row:
        err("اکانت ویدیو یافت نشد", 404)
    if body.name is not None:
        nm = body.name.strip()
        if not nm:
            err("نام اکانت نمی‌تواند خالی باشد")
        db.ex("UPDATE video_accounts SET name=? WHERE id=?", (nm, vid))
    if body.email is not None:
        db.ex("UPDATE video_accounts SET email=? WHERE id=?", (body.email.strip() or None, vid))
    if body.site_id is not None:
        db.ex("UPDATE video_accounts SET site_id=? WHERE id=?", (body.site_id.strip(), vid))
    return _public_video_account(db.one("SELECT * FROM video_accounts WHERE id=?", (vid,)))


@app.delete("/api/video_accounts/{vid}")
def delete_video_account(vid: int):
    row = db.one("SELECT * FROM video_accounts WHERE id=?", (vid,))
    if not row:
        err("اکانت ویدیو یافت نشد", 404)
    if db.get_setting("video_active_account_id") == vid:
        db.set_settings({"video_active_account_id": None})
    db.ex("DELETE FROM video_accounts WHERE id=?", (vid,))
    return {"ok": True}


@app.post("/api/video_accounts/{vid}/activate")
def activate_video_account(vid: int):
    if vid == 0:
        db.set_settings({"video_active_account_id": None})
        return {"ok": True, "active_id": None}
    row = db.one("SELECT * FROM video_accounts WHERE id=?", (vid,))
    if not row:
        err("اکانت ویدیو یافت نشد", 404)
    db.set_settings({"video_active_account_id": vid})
    return {"ok": True, "active_id": vid}


@app.post("/api/video_accounts/{vid}/login")
async def login_video_account(vid: int, body: Optional[VideoAccountLoginIn] = None):
    row = db.one("SELECT * FROM video_accounts WHERE id=?", (vid,))
    if not row:
        err("اکانت ویدیو یافت نشد", 404)
    site_id = (body.site_id if body and body.site_id else None) or (row.get("site_id") or None)
    custom_url = body.url if body else None
    try:
        res = await video_gen.open_video_site(
            site_id=site_id,
            custom_url=custom_url,
            video_account_id=vid,
        )
        db.ex("UPDATE video_accounts SET logged_in=1, last_used=? WHERE id=?", (db.now(), vid))
        return {
            **res,
            "account": _public_video_account(db.one("SELECT * FROM video_accounts WHERE id=?", (vid,))),
            "message": f"مرورگر با پروفایل اختصاصی ویدیو «{row['name']}» باز شد؛ وارد حساب خود در سایت شوید تا نشست ذخیره بماند.",
        }
    except ValueError as e:
        err(str(e))
    except Exception as e:
        err(video_gen._redact_secrets(str(e) or "باز کردن مرورگر اکانت ویدیو ناموفق بود"))


class VideoGenerateIn(BaseModel):
    prompt: Optional[str] = None
    source_image_id: Optional[int] = None
    duration_sec: Optional[int] = None
    resolution: Optional[str] = None
    aspect_ratio: Optional[str] = None


class VideoPremiereIn(BaseModel):
    action: Optional[str] = "replace"  # replace | add
    version: Optional[str] = None
    fps: Optional[float] = None
    default_sec: Optional[float] = None
    timing_mode: Optional[str] = None


@app.post("/api/system/video/open_site")
async def system_video_open_site(body: Optional[VideoOpenSiteIn] = None):
    try:
        return await video_gen.open_video_site(
            site_id=body.site_id if body else None,
            custom_url=body.url if body else None,
            account_id=body.account_id if body else None,
            video_account_id=body.video_account_id if body else None,
        )
    except ValueError as e:
        err(str(e))
    except Exception as e:
        err(video_gen._redact_secrets(str(e) or "باز کردن سایت ویدیو ناموفق بود"))


@app.post("/api/plans/{pid}/images/upload")
async def upload_plan_test_image(pid: int, file: UploadFile = File(...)):
    """Upload a still image directly into a plan (for direct Stage 4/5 testing or manual image import)."""
    plan = db.one("SELECT * FROM plans WHERE id=?", (pid,))
    if not plan:
        err("پلان یافت نشد", 404)
    ep = db.one("SELECT * FROM episodes WHERE id=?", (int(plan["episode_id"]),))
    if not ep:
        err("قسمت یافت نشد", 404)
    raw = await file.read()
    if not raw:
        err("فایل تصویر خالی است")
    ext = Path(file.filename or "img.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        err("فرمت تصویر باید png/jpg/webp باشد")
    folder = (ep.get("folder") or "").strip()
    if not folder:
        err("پوشه خروجی این قسمت مشخص نیست")
    pdir = storage.plan_dir(folder, int(plan["number"]))
    pdir.mkdir(parents=True, exist_ok=True)
    with db._lock:
        c = db.conn()
        row = c.execute("SELECT COALESCE(MAX(idx), 0) + 1 AS next_idx FROM images WHERE plan_id=?", (pid,)).fetchone()
        idx = int(row["next_idx"])
    out_path = pdir / f"{idx}.png"
    imaging.finalize_image(raw, out_path, crop_16_9=False)
    iid = db.ex(
        "INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,?,?,'done','approved',1,?)",
        (pid, idx, str(out_path), db.now()),
    )
    db.ex("UPDATE plans SET status='done' WHERE id=?", (pid,))
    return {
        "ok": True,
        "image_id": iid,
        "episode": episode_full(int(ep["id"])),
    }


@app.post("/api/plans/{pid}/videos/generate")
async def generate_plan_video_route(pid: int, body: Optional[VideoGenerateIn] = None):
    plan = db.one("SELECT * FROM plans WHERE id=?", (pid,))
    if not plan:
        err("پلان یافت نشد", 404)
    try:
        vid_row = await video_gen.generate_plan_video(
            plan_id=pid,
            prompt=body.prompt if body else None,
            source_image_id=body.source_image_id if body else None,
            duration_sec=body.duration_sec if body else None,
            resolution=body.resolution if body else None,
            aspect_ratio=body.aspect_ratio if body else None,
        )
    except LookupError as e:
        err(str(e), 404)
    except ValueError as e:
        err(str(e))
    except Exception as e:
        err(video_gen._redact_secrets(str(e) or "تولید ویدیو ناموفق بود"))
    return {
        "ok": True,
        "video": _format_video_row(vid_row),
        "episode": episode_full(int(plan["episode_id"])),
    }


@app.post("/api/plans/{pid}/videos/upload")
async def upload_plan_video_route(
    pid: int,
    file: UploadFile = File(...),
    source_image_id: Optional[int] = Form(None),
    provider_name: str = Form("manual"),
    prompt: str = Form(""),
):
    plan = db.one("SELECT * FROM plans WHERE id=?", (pid,))
    if not plan:
        err("پلان یافت نشد", 404)
    ep = db.one("SELECT * FROM episodes WHERE id=?", (int(plan["episode_id"]),))
    if not ep:
        err("قسمت یافت نشد", 404)
    raw = await file.read()
    try:
        vid_row = video_gen.save_uploaded_video(
            plan=plan,
            episode=ep,
            filename=file.filename or "video.mp4",
            raw_bytes=raw,
            source_image_id=source_image_id,
            provider_name=provider_name,
            prompt=prompt,
        )
    except ValueError as e:
        err(str(e))
    except Exception as e:
        err(video_gen._redact_secrets(str(e) or "ذخیره فایل ویدیو ناموفق بود"))
    return {
        "ok": True,
        "video": _format_video_row(vid_row),
        "episode": episode_full(int(ep["id"])),
    }


@app.get("/api/videos/{vid}/file")
def plan_video_file(vid: int):
    v = db.one("SELECT path FROM plan_videos WHERE id=?", (vid,))
    if not v or not v.get("path") or not Path(v["path"]).is_file():
        err("ویدیو یافت نشد", 404)
    vp = Path(v["path"])
    ext_mime = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
        ".avi": "video/x-msvideo",
    }
    mime = ext_mime.get(vp.suffix.lower()) or mimetypes.guess_type(str(vp))[0] or "video/mp4"
    return FileResponse(vp, media_type=mime, headers={"Cache-Control": "no-cache"})


@app.post("/api/videos/{vid}/select")
def select_plan_video(vid: int):
    v = db.one(
        "SELECT v.*, p.episode_id FROM plan_videos v JOIN plans p ON p.id=v.plan_id WHERE v.id=?",
        (vid,),
    )
    if not v:
        err("ویدیو یافت نشد", 404)
    with db._lock:
        c = db.conn()
        c.execute("UPDATE plan_videos SET selected=0 WHERE plan_id=?", (v["plan_id"],))
        c.execute("UPDATE plan_videos SET selected=1, updated_at=? WHERE id=?", (db.now(), vid))
        c.commit()
    return episode_full(int(v["episode_id"]))


@app.post("/api/videos/{vid}/reveal")
def reveal_plan_video(vid: int):
    v = db.one("SELECT path FROM plan_videos WHERE id=?", (vid,))
    if not v or not v.get("path") or not Path(v["path"]).is_file():
        err("فایل ویدیو یافت نشد", 404)
    return _reveal_file_in_explorer(v["path"])


@app.delete("/api/videos/{vid}")
def delete_plan_video(vid: int):
    v = db.one(
        "SELECT v.*, p.episode_id, p.number AS plan_number, e.folder "
        "FROM plan_videos v JOIN plans p ON p.id=v.plan_id JOIN episodes e ON e.id=p.episode_id WHERE v.id=?",
        (vid,),
    )
    if not v:
        err("ویدیو یافت نشد", 404)
    if v.get("path") and v.get("folder"):
        pdir = storage.plan_dir(v["folder"], int(v["plan_number"]))
        video_gen.move_to_old(Path(v["path"]), expected_parent=pdir)
    with db._lock:
        c = db.conn()
        c.execute("DELETE FROM plan_videos WHERE id=?", (vid,))
        has_sel = c.execute(
            "SELECT id FROM plan_videos WHERE plan_id=? AND selected=1 LIMIT 1",
            (v["plan_id"],),
        ).fetchone()
        if not has_sel:
            cand = c.execute(
                "SELECT id FROM plan_videos WHERE plan_id=? ORDER BY CASE WHEN status='done' THEN 0 ELSE 1 END, idx, id LIMIT 1",
                (v["plan_id"],),
            ).fetchone()
            if cand:
                c.execute("UPDATE plan_videos SET selected=1, updated_at=? WHERE id=?", (db.now(), cand["id"]))
        c.commit()
    return episode_full(int(v["episode_id"]))


@app.post("/api/videos/{vid}/premiere")
def send_video_to_premiere(vid: int, body: Optional[VideoPremiereIn] = None):
    v = db.one(
        "SELECT v.*, p.episode_id, p.number AS plan_number, p.start_sec, p.end_sec "
        "FROM plan_videos v JOIN plans p ON p.id=v.plan_id WHERE v.id=?",
        (vid,),
    )
    if not v:
        err("ویدیو یافت نشد", 404)
    v_path = Path(v["path"]) if v.get("path") else None
    if v.get("status") != "done" or not v_path or not v_path.is_file():
        err("این کلیپ ویدیو هنوز آماده نیست یا فایل آن روی دیسک پیدا نشد.")

    with db._lock:
        c = db.conn()
        c.execute("UPDATE plan_videos SET selected=0 WHERE plan_id=?", (v["plan_id"],))
        c.execute("UPDATE plan_videos SET selected=1, updated_at=? WHERE id=?", (db.now(), vid))
        c.commit()

    eid = int(v["episode_id"])
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)

    s = db.get_settings()
    fps_val = _clean_premiere_fps((body.fps if body and body.fps else s.get("premiere_fps")) or 25)
    def_sec = float((body.default_sec if body and body.default_sec else s.get("premiere_default_sec")) or 4.0)
    if body and body.timing_mode in ("fixed", "decoupage"):
        t_mode = body.timing_mode
    elif ep.get("audio_align_status") == "done":
        t_mode = "decoupage"
    else:
        t_mode = str(s.get("premiere_timing_mode") or "fixed")
    pref_ver = str((body.version if body and body.version is not None else s.get("premiere_version")) or "auto")
    action = "add" if (body and str(body.action or "").strip().lower() == "add") else "replace"
    xml_video_mode = "video_overlay" if action == "add" else "replace_with_videos"

    plans = _load_plans_with_images(eid)
    v_clips = _selected_video_clips_for_plans(plans)
    proj = db.get_project(int(ep.get("project_id") or 1))
    seq_w = int((proj or {}).get("width") or 1920)
    seq_h = int((proj or {}).get("height") or 1080)
    try:
        xml_path, summary = premiere.build_premiere_xml(
            ep,
            plans,
            fps=fps_val,
            default_sec=def_sec,
            width=seq_w,
            height=seq_h,
            audio_path=ep.get("audio_path"),
            timing_mode=t_mode,
            video_clips=v_clips,
            video_mode=xml_video_mode,
            audio_mode=str((proj or {}).get("premiere_audio_mode") or "full"),
        )
        if premiere.is_bridge_connected():
            job = premiere.enqueue_premiere_clip_job(
                v_path,
                int(v["plan_number"]),
                action=action,
                episode_name=ep["name"],
                start_sec=v.get("start_sec"),
                end_sec=v.get("end_sec"),
            )
            return {
                "ok": True,
                "launched": False,
                "mode": "cep_clip",
                "action": action,
                "job_id": job["id"],
                "xml_path": str(xml_path),
                "summary": summary,
                "bridge": premiere.bridge_status(),
                "episode": episode_full(eid),
                "message": "کلیپ ویدیو برای اجرا روی تایم‌لاین به پنل پریمیر ارسال شد.",
            }
        res = premiere.launch_premiere(
            xml_path,
            preferred_version=pref_ver,
            episode_name=ep["name"],
            project_name=str((proj or {}).get("name") or ""),
        )
    except (ValueError, FileNotFoundError) as e:
        err(str(e))
    except Exception as e:
        err(f"ارسال ویدیو به پریمیر ناموفق بود: {e}")
    return {
        **res,
        "action": action,
        "summary": summary,
        "bridge": premiere.bridge_status(),
        "episode": episode_full(eid),
    }


@app.post("/api/images/{iid}/reveal")
def reveal_image_file(iid: int):
    im = db.one("SELECT path FROM images WHERE id=?", (iid,))
    if not im or not im.get("path") or not Path(im["path"]).is_file():
        err("فایل تصویر یافت نشد", 404)
    return _reveal_file_in_explorer(im["path"])


# ---- series & shared recurring characters/objects -------------------------
class SeriesIn(BaseModel):
    project_id: Optional[int] = 1
    name: str
    description: Optional[str] = ""
    directing_style: Optional[str] = ""


class SeriesUpdateIn(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    directing_style: Optional[str] = None


@app.get("/api/series")
def list_series(project_id: int = 1):
    rows = db.q("SELECT id FROM series WHERE project_id=? ORDER BY id DESC", (project_id,))
    return [_series_full(int(r["id"])) for r in rows]


@app.post("/api/series")
def create_series(body: SeriesIn):
    clean_name = (body.name or "").strip()
    if not clean_name:
        err("نام مجموعه الزامی است")
    pid = int(body.project_id or 1)
    _require_project(pid)
    sid = db.ex(
        "INSERT INTO series(project_id,name,description,directing_style,created_at) VALUES(?,?,?,?,?)",
        (pid, clean_name, (body.description or "").strip(), _clean_optional_style(body.directing_style), db.now()),
    )
    return _series_full(sid)


@app.put("/api/series/{sid}")
def update_series(sid: int, body: SeriesUpdateIn):
    row = db.one("SELECT * FROM series WHERE id=?", (sid,))
    if not row:
        err("مجموعه یافت نشد", 404)
    new_name = (body.name if body.name is not None else row["name"]).strip() or row["name"]
    new_desc = (body.description if body.description is not None else (row.get("description") or "")).strip()
    new_style = (
        _clean_optional_style(body.directing_style)
        if body.directing_style is not None
        else (row.get("directing_style") or "")
    )
    db.ex("UPDATE series SET name=?, description=?, directing_style=? WHERE id=?", (new_name, new_desc, new_style, sid))
    return _series_full(sid)


@app.delete("/api/series/{sid}")
def delete_series(sid: int):
    row = db.one("SELECT * FROM series WHERE id=?", (sid,))
    if not row:
        err("مجموعه یافت نشد", 404)
    for sa in db.q("SELECT path FROM series_assets WHERE series_id=?", (sid,)):
        p = Path(sa.get("path") or "")
        if p.is_file():
            p.unlink(missing_ok=True)
    db.ex("UPDATE episodes SET series_id=NULL, episode_number=NULL WHERE series_id=?", (sid,))
    db.ex("DELETE FROM series WHERE id=?", (sid,))
    return {"ok": True}


@app.post("/api/series/{sid}/assets")
async def upload_series_asset(
    sid: int,
    file: UploadFile = File(...),
    name: str = Form(...),
    tag: str = Form(""),
    kind: str = Form("character"),
    aliases: str = Form(""),
    description: str = Form(""),
    auto_match: str = Form("true"),
):
    if not db.one("SELECT id FROM series WHERE id=?", (sid,)):
        err("مجموعه یافت نشد", 404)
    clean_name = (name or "").strip()
    if not clean_name:
        err("نام کاراکتر یا آبجکت الزامی است")
    clean_kind = "object" if str(kind or "").strip().lower() == "object" else "character"
    clean_tag = (tag or clean_name).strip().lstrip("@#")
    eng_tag = storage.slugify_english(clean_tag, fallback=f"{clean_kind}_{sid}")
    ext = Path(file.filename or "asset.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    adir = REFS_DIR / f"series_{sid}"
    adir.mkdir(parents=True, exist_ok=True)
    out = adir / f"{clean_kind}_{uuid.uuid4().hex[:8]}{ext}"
    data = await file.read()
    if not data:
        err("فایل تصویر خالی است")
    out.write_bytes(data)
    am_int = 1 if _parse_bool_form(auto_match, True) else 0
    db.ex(
        "INSERT INTO series_assets(series_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (sid, clean_kind, clean_name, clean_tag, eng_tag, (aliases or "").strip(), (description or "").strip(), am_int, str(out), db.now()),
    )
    return _series_full(sid)


class SeriesAssetUpdateIn(BaseModel):
    name: Optional[str] = None
    tag: Optional[str] = None
    kind: Optional[str] = None
    aliases: Optional[str] = None
    description: Optional[str] = None
    auto_match: Optional[bool] = None


@app.put("/api/series_assets/{aid}")
def update_series_asset(aid: int, body: SeriesAssetUpdateIn):
    row = db.one("SELECT * FROM series_assets WHERE id=?", (aid,))
    if not row:
        err("فایل مشترک مجموعه یافت نشد", 404)
    new_name = (body.name if body.name is not None else row["name"]).strip() or row["name"]
    new_tag = (body.tag if body.tag is not None else row["tag"]).strip().lstrip("@#") or new_name
    new_kind = (
        "object" if (body.kind is not None and body.kind.strip().lower() == "object")
        else "character" if (body.kind is not None)
        else (row.get("kind") or "character")
    )
    eng_tag = storage.slugify_english(new_tag, fallback=f"{new_kind}_{row['series_id']}")
    new_aliases = (body.aliases if body.aliases is not None else (row.get("aliases") or "")).strip()
    new_desc = (body.description if body.description is not None else (row.get("description") or "")).strip()
    new_am = int(row.get("auto_match", 1) if row.get("auto_match") is not None else 1)
    if body.auto_match is not None:
        new_am = 1 if body.auto_match else 0
    db.ex(
        "UPDATE series_assets SET kind=?, name=?, tag=?, english_tag=?, aliases=?, description=?, auto_match=? WHERE id=?",
        (new_kind, new_name, new_tag, eng_tag, new_aliases, new_desc, new_am, aid),
    )
    return _series_full(int(row["series_id"]))


@app.delete("/api/series_assets/{aid}")
def delete_series_asset(aid: int):
    row = db.one("SELECT * FROM series_assets WHERE id=?", (aid,))
    if not row:
        err("فایل مشترک مجموعه یافت نشد", 404)
    p = Path(row.get("path") or "")
    if p.is_file():
        p.unlink(missing_ok=True)
    sid = int(row["series_id"])
    db.ex("DELETE FROM series_assets WHERE id=?", (aid,))
    return _series_full(sid)


@app.get("/api/series_assets/{aid}/file")
def get_series_asset_file(aid: int):
    row = db.one("SELECT path FROM series_assets WHERE id=?", (aid,))
    if not row or not row.get("path") or not Path(row["path"]).is_file():
        err("فایل مشترک مجموعه یافت نشد", 404)
    return FileResponse(row["path"], headers={"Cache-Control": "no-cache"})


# ---- episode special characters (tagged refs) ----------------------------
@app.get("/api/episodes/{eid}/characters")
def list_episode_characters(eid: int):
    if not db.one("SELECT id FROM episodes WHERE id=?", (eid,)):
        err("قسمت یافت نشد", 404)
    return _load_episode_characters(eid)


@app.post("/api/episodes/{eid}/characters")
async def upload_episode_character(
    eid: int,
    file: UploadFile = File(...),
    name: str = Form(...),
    tag: str = Form(""),
    aliases: str = Form(""),
    description: str = Form(""),
    auto_match: str = Form("true"),
):
    if not db.one("SELECT id FROM episodes WHERE id=?", (eid,)):
        err("قسمت یافت نشد", 404)
    clean_name = (name or "").strip()
    if not clean_name:
        err("نام کاراکتر الزامی است")
    clean_tag = (tag or clean_name).strip().lstrip("@#")
    eng_tag = storage.slugify_english(clean_tag, fallback=f"char_{eid}")
    ext = Path(file.filename or "char.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    cdir = REFS_DIR / f"episode_{eid}"
    cdir.mkdir(parents=True, exist_ok=True)
    out = cdir / f"char_{uuid.uuid4().hex[:8]}{ext}"
    data = await file.read()
    if not data:
        err("فایل تصویر خالی است")
    out.write_bytes(data)
    am_int = 1 if _parse_bool_form(auto_match, True) else 0
    db.ex(
        "INSERT INTO episode_characters(episode_id,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (eid, clean_name, clean_tag, eng_tag, (aliases or "").strip(), (description or "").strip(), am_int, str(out), db.now()),
    )
    return episode_full(eid)


class EpisodeCharacterUpdateIn(BaseModel):
    name: Optional[str] = None
    tag: Optional[str] = None
    aliases: Optional[str] = None
    description: Optional[str] = None
    auto_match: Optional[bool] = None


@app.put("/api/episode_characters/{cid}")
def update_episode_character(cid: int, body: EpisodeCharacterUpdateIn):
    row = db.one("SELECT * FROM episode_characters WHERE id=?", (cid,))
    if not row:
        err("کاراکتر یافت نشد", 404)
    new_name = (body.name if body.name is not None else row["name"]).strip() or row["name"]
    new_tag = (body.tag if body.tag is not None else row["tag"]).strip().lstrip("@#") or new_name
    eng_tag = storage.slugify_english(new_tag, fallback=f"char_{row['episode_id']}")
    new_aliases = (body.aliases if body.aliases is not None else (row.get("aliases") or "")).strip()
    new_desc = (body.description if body.description is not None else (row.get("description") or "")).strip()
    new_am = int(row.get("auto_match", 1) if row.get("auto_match") is not None else 1)
    if body.auto_match is not None:
        new_am = 1 if body.auto_match else 0
    db.ex(
        "UPDATE episode_characters SET name=?, tag=?, english_tag=?, aliases=?, description=?, auto_match=? WHERE id=?",
        (new_name, new_tag, eng_tag, new_aliases, new_desc, new_am, cid),
    )
    return episode_full(int(row["episode_id"]))


@app.delete("/api/episode_characters/{cid}")
def delete_episode_character(cid: int):
    row = db.one("SELECT * FROM episode_characters WHERE id=?", (cid,))
    if not row:
        err("کاراکتر یافت نشد", 404)
    p = Path(row.get("path") or "")
    if p.is_file():
        p.unlink(missing_ok=True)
    eid = int(row["episode_id"])
    db.ex("DELETE FROM episode_characters WHERE id=?", (cid,))
    return episode_full(eid)


@app.get("/api/episode_characters/{cid}/file")
def get_episode_character_file(cid: int):
    row = db.one("SELECT path FROM episode_characters WHERE id=?", (cid,))
    if not row or not row.get("path") or not Path(row["path"]).is_file():
        err("فایل کاراکتر یافت نشد", 404)
    return FileResponse(row["path"], headers={"Cache-Control": "no-cache"})


# ---- project-level permanent character / object library --------------------
@app.get("/api/projects/{pid}/assets")
def list_project_assets(pid: int):
    _require_project(pid)
    return _load_project_assets(pid, include_path=False)


@app.post("/api/projects/{pid}/assets")
async def upload_project_asset(
    pid: int,
    file: UploadFile = File(...),
    name: str = Form(...),
    tag: str = Form(""),
    kind: str = Form("character"),
    aliases: str = Form(""),
    description: str = Form(""),
    auto_match: str = Form("true"),
):
    _require_project(pid)
    clean_name = (name or "").strip()
    if not clean_name:
        err("نام کاراکتر یا آبجکت الزامی است")
    clean_kind = "object" if str(kind or "").strip().lower() == "object" else "character"
    clean_tag = (tag or clean_name).strip().lstrip("@#")
    eng_tag = storage.slugify_english(clean_tag, fallback=f"{clean_kind}_p{pid}")
    ext = Path(file.filename or "asset.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    pdir = REFS_DIR / f"project_{pid}_chars"
    pdir.mkdir(parents=True, exist_ok=True)
    out = pdir / f"{clean_kind}_{uuid.uuid4().hex[:8]}{ext}"
    data = await file.read()
    if not data:
        err("فایل تصویر خالی است")
    out.write_bytes(data)
    am_int = 1 if _parse_bool_form(auto_match, True) else 0
    db.ex(
        "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (pid, clean_kind, clean_name, clean_tag, eng_tag, (aliases or "").strip(), (description or "").strip(), am_int, str(out), db.now()),
    )
    return _load_project_assets(pid, include_path=False)


class ProjectAssetUpdateIn(BaseModel):
    name: Optional[str] = None
    tag: Optional[str] = None
    kind: Optional[str] = None
    aliases: Optional[str] = None
    description: Optional[str] = None
    auto_match: Optional[bool] = None


@app.put("/api/project_assets/{aid}")
def update_project_asset(aid: int, body: ProjectAssetUpdateIn):
    row = db.one("SELECT * FROM project_assets WHERE id=?", (aid,))
    if not row:
        err("فایل کاراکتر/آبجکت پروژه یافت نشد", 404)
    new_name = (body.name if body.name is not None else row["name"]).strip() or row["name"]
    new_tag = (body.tag if body.tag is not None else row["tag"]).strip().lstrip("@#") or new_name
    new_kind = (
        "object" if (body.kind is not None and body.kind.strip().lower() == "object")
        else "character" if (body.kind is not None)
        else (row.get("kind") or "character")
    )
    eng_tag = storage.slugify_english(new_tag, fallback=f"{new_kind}_p{row['project_id']}")
    new_aliases = (body.aliases if body.aliases is not None else (row.get("aliases") or "")).strip()
    new_desc = (body.description if body.description is not None else (row.get("description") or "")).strip()
    new_am = int(row.get("auto_match", 1) if row.get("auto_match") is not None else 1)
    if body.auto_match is not None:
        new_am = 1 if body.auto_match else 0
    db.ex(
        "UPDATE project_assets SET kind=?, name=?, tag=?, english_tag=?, aliases=?, description=?, auto_match=? WHERE id=?",
        (new_kind, new_name, new_tag, eng_tag, new_aliases, new_desc, new_am, aid),
    )
    return _load_project_assets(int(row["project_id"]), include_path=False)


@app.delete("/api/project_assets/{aid}")
def delete_project_asset(aid: int):
    row = db.one("SELECT * FROM project_assets WHERE id=?", (aid,))
    if not row:
        err("فایل کاراکتر/آبجکت پروژه یافت نشد", 404)
    p = Path(row.get("path") or "")
    if p.is_file():
        p.unlink(missing_ok=True)
    pid = int(row["project_id"])
    db.ex("DELETE FROM project_assets WHERE id=?", (aid,))
    return _load_project_assets(pid, include_path=False)


@app.get("/api/project_assets/{aid}/file")
def get_project_asset_file(aid: int):
    row = db.one("SELECT path FROM project_assets WHERE id=?", (aid,))
    if not row or not row.get("path") or not Path(row["path"]).is_file():
        err("فایل کاراکتر/آبجکت پروژه یافت نشد", 404)
    return FileResponse(row["path"], headers={"Cache-Control": "no-cache"})


@app.post("/api/projects/{pid}/assets/bulk")
async def bulk_upload_project_assets(pid: int, files: list[UploadFile] = File(...)):
    _require_project(pid)
    pdir = REFS_DIR / f"project_{pid}_chars"
    pdir.mkdir(parents=True, exist_ok=True)
    existing_norm = {
        _normalize_match_text(r.get("name") or "")
        for r in db.q("SELECT name FROM project_assets WHERE project_id=?", (pid,))
    }
    manual_norm = {_normalize_match_text(x) for x in _GENERIC_MANUAL_ONLY_NAMES}
    added = 0
    skipped = 0
    for f in files:
        fname = Path(f.filename or "").name
        ext = Path(fname).suffix.lower()
        if not fname or fname.lower() == "thumbs.db" or ext not in (".png", ".jpg", ".jpeg", ".webp"):
            skipped += 1
            continue
        clean_name = _clean_upload_stem(fname)
        norm_name = _normalize_match_text(clean_name)
        if not norm_name or norm_name in existing_norm:
            skipped += 1
            continue
        data = await f.read()
        if not data:
            skipped += 1
            continue
        out = pdir / f"character_{uuid.uuid4().hex[:8]}{ext}"
        out.write_bytes(data)
        eng_tag = storage.slugify_english(clean_name, fallback=f"char_p{pid}")
        am_int = 0 if norm_name in manual_norm else 1
        db.ex(
            "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pid, "character", clean_name, clean_name, eng_tag, "", "", am_int, str(out), db.now()),
        )
        existing_norm.add(norm_name)
        added += 1
    return {
        "assets": _load_project_assets(pid, include_path=False),
        "added": added,
        "skipped": skipped,
    }


@app.get("/api/projects/{pid}/assets/export_pack")
def export_project_assets_pack(pid: int):
    _require_project(pid)
    rows = _load_project_assets(pid, include_path=True)
    buf = io.BytesIO()
    manifest_items = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, r in enumerate(rows, 1):
            src = Path(r.get("path") or "")
            if not src.is_file():
                continue
            ext = src.suffix.lower() or ".png"
            arc_name = f"images/{idx:03d}_{storage.slugify_english(r.get('tag') or r['name'], fallback='char')}{ext}"
            zf.write(src, arc_name)
            manifest_items.append({
                "file": arc_name,
                "kind": r.get("kind") or "character",
                "name": r["name"],
                "tag": r.get("tag") or r["name"],
                "english_tag": r.get("english_tag") or "",
                "aliases": r.get("aliases") or "",
                "description": r.get("description") or "",
                "auto_match": bool(r.get("auto_match", True)),
            })
        zf.writestr(
            "manifest.json",
            json.dumps({"version": 1, "project_id": pid, "assets": manifest_items}, ensure_ascii=False, indent=2),
        )
    filename = f"project_{pid}_characters.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/projects/{pid}/assets/import_pack")
async def import_project_assets_pack(pid: int, file: UploadFile = File(...)):
    _require_project(pid)
    raw = await file.read()
    if not raw:
        err("فایل پک خالی است")
    pdir = REFS_DIR / f"project_{pid}_chars"
    pdir.mkdir(parents=True, exist_ok=True)
    existing_rows = db.q("SELECT * FROM project_assets WHERE project_id=?", (pid,))
    by_norm_name = {_normalize_match_text(r.get("name") or ""): r for r in existing_rows}
    manual_norm = {_normalize_match_text(x) for x in _GENERIC_MANUAL_ONLY_NAMES}

    added = 0
    updated = 0
    skipped = 0
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        err("فایل ZIP معتبر نیست")

    with zf:
        def _safe_member_bytes(member_name: str) -> bytes | None:
            if not member_name or member_name.startswith("/") or member_name.startswith("\\"):
                return None
            if ".." in Path(member_name).parts:
                return None
            try:
                return zf.read(member_name)
            except KeyError:
                return None

        manifest = None
        if "manifest.json" in zf.namelist():
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            except Exception:
                manifest = None

        if isinstance(manifest, dict) and isinstance(manifest.get("assets"), list):
            for entry in manifest["assets"]:
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                arc = str(entry.get("file") or "")
                ext = Path(arc).suffix.lower()
                if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                    skipped += 1
                    continue
                img_bytes = _safe_member_bytes(arc)
                if not img_bytes:
                    skipped += 1
                    continue
                clean_name = str(entry.get("name") or "").strip() or _clean_upload_stem(arc)
                norm_name = _normalize_match_text(clean_name)
                clean_kind = "object" if str(entry.get("kind") or "").strip().lower() == "object" else "character"
                clean_tag = str(entry.get("tag") or clean_name).strip().lstrip("@#") or clean_name
                eng_tag = str(entry.get("english_tag") or "").strip() or storage.slugify_english(clean_tag, fallback=f"{clean_kind}_p{pid}")
                aliases = str(entry.get("aliases") or "").strip()
                desc = str(entry.get("description") or "").strip()
                am_int = 1 if bool(entry.get("auto_match", True)) else 0
                prev = by_norm_name.get(norm_name)
                if prev:
                    old_p = Path(prev.get("path") or "")
                    out = pdir / (old_p.name if old_p.name else f"{clean_kind}_{uuid.uuid4().hex[:8]}{ext}")
                    if out.suffix.lower() != ext:
                        if old_p.is_file():
                            old_p.unlink(missing_ok=True)
                        out = pdir / f"{clean_kind}_{uuid.uuid4().hex[:8]}{ext}"
                    out.write_bytes(img_bytes)
                    db.ex(
                        "UPDATE project_assets SET kind=?, tag=?, english_tag=?, aliases=?, description=?, auto_match=?, path=? WHERE id=?",
                        (clean_kind, clean_tag, eng_tag, aliases, desc, am_int, str(out), prev["id"]),
                    )
                    updated += 1
                else:
                    out = pdir / f"{clean_kind}_{uuid.uuid4().hex[:8]}{ext}"
                    out.write_bytes(img_bytes)
                    db.ex(
                        "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (pid, clean_kind, clean_name, clean_tag, eng_tag, aliases, desc, am_int, str(out), db.now()),
                    )
                    by_norm_name[norm_name] = {"id": -1, "path": str(out)}
                    added += 1
        else:
            for member in zf.namelist():
                if member.endswith("/") or member.startswith("__MACOSX"):
                    continue
                fname = Path(member).name
                ext = Path(fname).suffix.lower()
                if fname.lower() == "thumbs.db" or ext not in (".png", ".jpg", ".jpeg", ".webp"):
                    continue
                img_bytes = _safe_member_bytes(member)
                if not img_bytes:
                    skipped += 1
                    continue
                clean_name = _clean_upload_stem(fname)
                norm_name = _normalize_match_text(clean_name)
                if not norm_name or norm_name in by_norm_name:
                    skipped += 1
                    continue
                out = pdir / f"character_{uuid.uuid4().hex[:8]}{ext}"
                out.write_bytes(img_bytes)
                eng_tag = storage.slugify_english(clean_name, fallback=f"char_p{pid}")
                am_int = 0 if norm_name in manual_norm else 1
                db.ex(
                    "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (pid, "character", clean_name, clean_name, eng_tag, "", "", am_int, str(out), db.now()),
                )
                by_norm_name[norm_name] = {"id": -1, "path": str(out)}
                added += 1

    return {
        "assets": _load_project_assets(pid, include_path=False),
        "added": added,
        "updated": updated,
        "skipped": skipped,
    }


# ---- single-plan in-place edit (safe for completed episodes) --------------
class PlanSingleUpdateIn(BaseModel):
    narration: Optional[str] = None
    decoupage_text: Optional[str] = None
    video_note: Optional[str] = None
    selected_decoupages: Optional[str] = None
    frame_text: Optional[str] = None
    prompt_en: Optional[str] = None
    mood: Optional[str] = None
    regenerate: bool = False


@app.put("/api/plans/{plan_id}")
async def update_single_plan(plan_id: int, body: PlanSingleUpdateIn):
    plan = db.one("SELECT * FROM plans WHERE id=?", (plan_id,))
    if not plan:
        err("پلان یافت نشد", 404)
    eid = int(plan["episode_id"])
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    running = db.one(
        "SELECT 1 FROM jobs j JOIN images i ON i.id=j.image_id WHERE i.plan_id=? AND j.state='running' LIMIT 1",
        (plan_id,),
    )
    if running:
        err("این پلان در حال ساخت تصویر است؛ ابتدا آن را متوقف کنید.")

    new_nar = (body.narration if body.narration is not None else (plan.get("narration") or "")).strip()
    new_dec = (body.decoupage_text if body.decoupage_text is not None else (plan.get("decoupage_text") or "")).strip()
    new_vn = (body.video_note if body.video_note is not None else (plan.get("video_note") or "")).strip()
    new_sel = (body.selected_decoupages if body.selected_decoupages is not None else (plan.get("selected_decoupages") or "")).strip()
    new_frm = (body.frame_text if body.frame_text is not None else (plan.get("frame_text") or "")).strip()
    new_en = (body.prompt_en if body.prompt_en is not None else (plan.get("prompt_en") or "")).strip()
    new_mood = (body.mood if body.mood is not None else (plan.get("mood") or "")).strip()
    db.ex(
        "UPDATE plans SET narration=?, decoupage_text=?, video_note=?, selected_decoupages=?, frame_text=?, prompt_en=?, mood=? WHERE id=?",
        (new_nar, new_dec, new_vn, new_sel, new_frm, new_en, new_mood, plan_id),
    )

    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if ep.get("folder") and Path(ep["folder"]).exists():
        storage.write_decoupage_txt(ep["folder"], ep, saved_plans)
    _, lock_warn = _sync_excel_files_for_episode(ep, saved_plans)
    if lock_warn:
        db.ex("UPDATE episodes SET warning=? WHERE id=?", (lock_warn, eid))

    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    if body.regenerate:
        existing_imgs = db.q("SELECT id FROM images WHERE plan_id=? ORDER BY idx", (plan_id,))
        if existing_imgs:
            for im in existing_imgs:
                enqueue_regenerate(int(im["id"]), priority=10)
        else:
            ipp = int((proj or {}).get("images_per_plan") or db.get_setting("images_per_plan") or 2)
            if ep.get("folder"):
                storage.plan_dir(ep["folder"], plan["number"]).mkdir(parents=True, exist_ok=True)
            for idx in range(1, max(1, ipp) + 1):
                iid = db.ex("INSERT INTO images(plan_id,idx,updated_at) VALUES(?,?,?)", (plan_id, idx, db.now()))
                db.ex("INSERT INTO jobs(image_id,priority,created_at) VALUES(?,10,?)", (iid, db.now()))
            db.ex("UPDATE plans SET status='pending' WHERE id=?", (plan_id,))
            db.ex("UPDATE episodes SET status='running' WHERE id=?", (eid,))
        runner.kick()

    if proj and proj.get("style_auto_grow", True):
        _schedule_background_playbook_grow(pid, eid, trigger="user_edit")
    return episode_full(eid)


# ---- images & review -------------------------------------------------------
@app.get("/api/images/{iid}/file")
def image_file(iid: int):
    im = db.one("SELECT path FROM images WHERE id=?", (iid,))
    if not im or not im["path"] or not Path(im["path"]).exists():
        err("یافت نشد", 404)
    return FileResponse(im["path"], headers={"Cache-Control": "no-cache"})


class ReviewIn(BaseModel):
    review: str  # approved | rejected | pending
    comment: Optional[str] = ""
    regenerate: bool = False
    save_as_rule: Optional[bool] = None
    edit_current_image: bool = True
    continuity_image_id: Optional[int] = None
    continuity_plan_id: Optional[int] = None


async def _build_user_revision_hint(iid: int, comment: str, pid: int) -> str:
    raw = (comment or "").strip()
    if not raw:
        return ""
    if os.environ.get("DECOUPAGE_TEST_MODE"):
        return raw
    try:
        proj = db.get_project(pid)
        s = db.get_settings()
        eff_text_prov = (proj.get("text_provider") if proj else None) or s.get("provider")
        # Only run LLM revision rewrite on fast API text providers (never open an extra ChatGPT Web tab)
        if eff_text_prov not in ("api", "gemini"):
            return raw
        row = db.one(
            "SELECT p.prompt_en, p.frame_text FROM images i JOIN plans p ON p.id=i.plan_id WHERE i.id=?",
            (iid,),
        )
        base_scene = ((row or {}).get("prompt_en") or (row or {}).get("frame_text") or "").strip()
        allowed = set(proj["allowed_accounts"]) if (proj and proj.get("allowed_accounts")) else None
        sys_msg = (
            "You convert a user's Persian or English image-correction note into a concise, direct, "
            "imperative English instruction (1-2 sentences) to fix that specific image while preserving "
            "visual continuity (raccord: character appearance, outfits, props, lighting, art style, and scene). "
            "Output ONLY the English fix instruction."
        )
        user_msg = f"Original scene prompt:\n{base_scene[:800]}\n\nUser feedback to apply:\n{raw}"
        revised, _ = await runner.run_with_failover(
            lambda p: p.generate_text(sys_msg, user_msg),
            lease=False,
            allowed=allowed,
            provider_override=eff_text_prov,
        )
        cleaned = (revised or "").strip().strip('"').strip()
        return cleaned[:550] if cleaned else raw
    except Exception:
        return raw


@app.post("/api/images/{iid}/review")
async def review_image(iid: int, body: ReviewIn):
    if body.review not in ("approved", "rejected", "pending"):
        err("وضعیت نامعتبر")
    comment_clean = (body.comment or "").strip()
    db.ex("UPDATE images SET review=?, comment=?, updated_at=? WHERE id=?", (body.review, comment_clean, db.now(), iid))
    row = db.one("SELECT e.project_id, e.id AS episode_id FROM images i JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id WHERE i.id=?", (iid,))
    pid = int(row["project_id"]) if row else 1
    eid = int(row["episode_id"]) if row else 0
    # Default: save rules on approved+comment, do NOT auto-add dislike notes to global Don'ts unless explicitly opted in.
    if body.save_as_rule is not None:
        should_save_rule = bool(body.save_as_rule) and bool(comment_clean) and body.review in ("approved", "rejected")
    else:
        should_save_rule = (body.review == "approved") and bool(comment_clean)
    rid = add_feedback_rule(body.review, comment_clean, iid, project_id=pid) if should_save_rule else None
    try:
        mcp_server.export_project_agent_memory(pid)
    except Exception:
        pass
    if eid and (body.review == "approved" or should_save_rule):
        _schedule_background_playbook_grow(pid, eid, trigger=f"image_{body.review}")
    regenerating = False
    fix_hint_used = ""
    continuity_ref_used = False
    if body.review == "rejected" and body.regenerate:
        if comment_clean:
            fix_hint_used = await _build_user_revision_hint(iid, comment_clean, pid)
        elif body.continuity_image_id or body.continuity_plan_id:
            fix_hint_used = (
                "Match visual continuity (raccord: character appearance, outfits, props, lighting, and palette) "
                "with the continuity reference shot."
            )
        cont_ref = enqueue_regenerate(
            iid,
            fix_hint=fix_hint_used,
            hint_source="user",
            priority=10,
            edit_current_image=bool(body.edit_current_image),
            continuity_image_id=body.continuity_image_id,
            continuity_plan_id=body.continuity_plan_id,
            raw_feedback=comment_clean,
        )
        continuity_ref_used = bool(cont_ref)
        runner.kick()
        regenerating = True
    return {
        "ok": True,
        "rule_id": rid,
        "learned": body.review == "approved" or should_save_rule,
        "mcp_synced": True,
        "regenerating": regenerating,
        "fix_hint": fix_hint_used,
        "continuity_ref_used": continuity_ref_used,
    }


class RegenerateIn(BaseModel):
    fix_hint: Optional[str] = None
    user_feedback: Optional[str] = None
    edit_current_image: bool = False
    continuity_image_id: Optional[int] = None
    continuity_plan_id: Optional[int] = None


@app.post("/api/images/{iid}/open_chat")
async def open_image_chat(iid: int):
    im = db.one("SELECT id, account_id, chat_url FROM images WHERE id=?", (iid,))
    if not im:
        err("تصویر یافت نشد", 404)
    raw_url = (im.get("chat_url") or "").strip()
    if raw_url and not raw_url.startswith("https://chatgpt.com/"):
        err("آدرس چت ثبت‌شده نامعتبر است.", 400)
    aid = im.get("account_id")
    acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,)) if aid else None
    if not acct or acct.get("kind") != "web":
        err("این تصویر با اکانت وب ساخته نشده یا اکانت آن حذف شده است.", 400)
    exact_chat = bool(raw_url and "/c/" in raw_url)
    target_url = raw_url if raw_url else "https://chatgpt.com/"
    from .providers.web_provider import open_chat_url

    try:
        res = await open_chat_url(acct, db.get_settings(), target_url)
    except ValueError as e:
        err(str(e), 400)
    except Exception as e:
        err(f"خطا در باز کردن صفحه چت: {e}", 500)
    return {
        "ok": True,
        "url": target_url,
        "exact_chat": exact_chat,
        "account_name": acct["name"],
        "port": res.get("port"),
    }


@app.post("/api/images/{iid}/regenerate")
async def regenerate(iid: int, body: Optional[RegenerateIn] = None):
    edit_curr = bool(body.edit_current_image) if body else False
    cont_img_id = body.continuity_image_id if body else None
    cont_plan_id = body.continuity_plan_id if body else None
    if body and (body.user_feedback or "").strip():
        fb = (body.user_feedback or "").strip()
        row = db.one(
            "SELECT e.project_id FROM images i JOIN plans p ON p.id=i.plan_id "
            "JOIN episodes e ON e.id=p.episode_id WHERE i.id=?",
            (iid,),
        )
        pid = int(row["project_id"]) if row else 1
        fix_hint_used = await _build_user_revision_hint(iid, fb, pid)
        cont_ref = enqueue_regenerate(
            iid,
            fix_hint=fix_hint_used,
            hint_source="user",
            priority=10,
            edit_current_image=edit_curr,
            continuity_image_id=cont_img_id,
            continuity_plan_id=cont_plan_id,
            raw_feedback=fb,
        )
    else:
        cont_ref = enqueue_regenerate(
            iid,
            fix_hint=(body.fix_hint or "") if body else "",
            hint_source="qa",
            priority=10,
            edit_current_image=edit_curr,
            continuity_image_id=cont_img_id,
            continuity_plan_id=cont_plan_id,
        )
    runner.kick()
    return {"ok": True, "continuity_ref_used": bool(cont_ref)}


@app.post("/api/images/{iid}/qa")
async def run_image_qa_route(iid: int):
    from .pipeline import visual_qa
    from .pipeline.queue import select_plan_characters

    row = db.one(
        "SELECT i.*, p.narration, p.decoupage_text, p.prompt_en, p.frame_text, p.episode_id, e.project_id "
        "FROM images i JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id "
        "WHERE i.id=?",
        (iid,),
    )
    if not row:
        err("تصویر یافت نشد", 404)
    img_path = Path(row.get("path") or "")
    if not img_path.is_file():
        err("فایل تصویر روی دیسک یافت نشد", 404)
    pid = int(row.get("project_id") or 1)
    eid = int(row.get("episode_id") or 0)
    proj = db.get_project(pid)
    prompt = (row.get("prompt_en") or row.get("frame_text") or "").strip()

    base_refs = list(skill_loader.get_refs(pid))
    extra_refs: list[str] = []
    if eid:
        combined_refs = _load_effective_episode_characters(eid)
        if combined_refs:
            all_plans = db.q(
                "SELECT narration, decoupage_text, frame_text, prompt_en FROM plans WHERE episode_id=?",
                (eid,),
            )
            chosen_chars = select_plan_characters(combined_refs, row, all_plans)
            char_notes = []
            for ch in chosen_chars:
                if ch["path"] not in base_refs and ch["path"] not in extra_refs:
                    extra_refs.append(ch["path"])
                c_name = (ch.get("name") or "").strip()
                c_tag = (ch.get("tag") or ch.get("english_tag") or "").strip().lstrip("@#")
                c_desc = (ch.get("description") or "").strip()
                ref_label = "Object ref" if ch.get("kind") == "object" else "Character ref"
                note = f"[{ref_label}: {c_name} (@{c_tag})"
                if c_desc:
                    note += f" - {c_desc}"
                note += "]"
                char_notes.append(note)
            if char_notes:
                prompt = f"{prompt}\n" + "\n".join(char_notes)

    qa = await visual_qa.evaluate_image(
        image_id=iid,
        image_path=img_path,
        prompt=prompt,
        target_width=int((proj or {}).get("width") or 1920),
        target_height=int((proj or {}).get("height") or 1080),
        allow_api_vision=True,
        project_id=pid,
        plan_id=int(row["plan_id"]),
        ref_paths=base_refs + extra_refs,
        base_ref_paths=base_refs,
        extra_ref_paths=extra_refs,
    )
    return {"ok": True, "qa": qa}


@app.post("/api/episodes/{eid}/visual_bible")
async def build_episode_visual_bible_route(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if not plans:
        err("هنوز پلانی برای استخراج شناسنامه بصری وجود ندارد.")
    pid = int(ep.get("project_id") or 1)
    proj = _require_project(pid)
    s = db.get_settings()
    allowed = set(proj["allowed_accounts"]) if proj.get("allowed_accounts") else None
    eff_text_prov = proj.get("text_provider") or s.get("provider", "web")
    chars = _load_effective_episode_characters(eid)
    s_ctx = _series_context_for_episode(ep)
    try:
        vb, _ = await runner.run_with_failover(
            lambda p: decoupage.extract_episode_visual_bible(p, plans, characters=chars, project_id=pid, series_context=s_ctx),
            allowed=allowed,
            provider_override=eff_text_prov,
        )
        db.ex("UPDATE episodes SET visual_bible=? WHERE id=?", ((vb or "").strip(), eid))
    except (QueuePaused, NoAccount) as e:
        err(str(e) or runner.message or "اکانت فعالی برای ساخت شناسنامه بصری یافت نشد.")
    except Exception as e:
        err(f"ساخت شناسنامه بصری ناموفق بود: {e}")
    return episode_full(eid)


# ---- health & debug --------------------------------------------------------
@app.get("/api/health")
def get_health():
    from . import diag_log
    from .providers.web_provider import find_browser_executable
    from datetime import datetime

    s = db.get_settings()
    accts = pool.list_accounts()
    dbg_dir = DATA_DIR / "debug"
    dbg_count = len(list(dbg_dir.glob("*.png"))) if dbg_dir.exists() else 0
    channel = str(s.get("web_browser_channel", "chrome") or "chrome")
    exe = find_browser_executable(channel)
    db_file = Path(DB_PATH)
    db_ok = db_file.is_file()
    db_size = db_file.stat().st_size if db_ok else 0
    disk = diag_log.storage_stats(DATA_DIR)
    lstats = diag_log.log_stats()

    failed_images = int((db.one("SELECT COUNT(*) AS n FROM images WHERE status='failed'") or {}).get("n") or 0)
    failed_jobs = int((db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='failed'") or {}).get("n") or 0)
    stuck_jobs = (
        int((db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='running'") or {}).get("n") or 0)
        if len(runner.workers) == 0
        else 0
    )
    ep_errors = int(
        (
            db.one(
                "SELECT COUNT(*) AS n FROM episodes "
                "WHERE (error IS NOT NULL AND error!='') "
                "OR (audio_align_error IS NOT NULL AND audio_align_error!='')"
            )
            or {}
        ).get("n")
        or 0
    )
    limited_cnt = sum(1 for a in accts if a["status"] == "limited")
    auth_cnt = sum(1 for a in accts if a["status"] == "auth_error")
    bot_cnt = sum(1 for a in accts if a["status"] == "bot_check")
    needs_browser = s.get("provider") == "web" or any(a["kind"] == "web" and a["enabled"] for a in accts)

    critical_cnt = (
        (0 if db_ok else 1)
        + (1 if disk.get("critical_space") else 0)
        + (1 if (needs_browser and not exe) else 0)
        + (1 if (runner.state == "paused" and runner.blocked_account_id) else 0)
        + bot_cnt
        + auth_cnt
        + (1 if stuck_jobs > 0 else 0)
    )
    warning_cnt = (
        (1 if (disk.get("low_space") and not disk.get("critical_space")) else 0)
        + (1 if (runner.state == "paused" and not runner.blocked_account_id) else 0)
        + (1 if limited_cnt > 0 else 0)
        + (1 if failed_images > 0 else 0)
        + (1 if failed_jobs > 0 else 0)
        + (1 if ep_errors > 0 else 0)
    )

    return {
        "ok": True,
        "status": "critical" if critical_cnt > 0 else ("warning" if warning_cnt > 0 else "ok"),
        "db": {
            "ok": db_ok,
            "path": str(DB_PATH),
            "size_bytes": db_size,
            "latest_backup": db.latest_backup_info(),
        },
        "browser": {
            "channel": channel,
            "executable": exe,
            "ok": bool(exe),
        },
        "accounts": {
            "total": len(accts),
            "enabled": sum(1 for a in accts if a["enabled"]),
            "web_logged_in": sum(1 for a in accts if a["kind"] == "web" and a.get("logged_in")),
            "limited": limited_cnt,
            "auth_error": auth_cnt,
            "bot_check": bot_cnt,
        },
        "queue": {
            "state": runner.state,
            "workers": len(runner.workers),
            "blocked_account_id": runner.blocked_account_id,
            "blocked_account_name": runner.blocked_account_name,
        },
        "issues": {
            "critical": critical_cnt,
            "warning": warning_cnt,
            "total": critical_cnt + warning_cnt,
            "failed_images": failed_images,
            "failed_jobs": failed_jobs,
            "stuck_jobs": stuck_jobs,
            "episode_errors": ep_errors,
        },
        "storage": disk,
        "log": lstats,
        "ffmpeg_ok": bool(shutil.which("ffmpeg")),
        "uptime_sec": max(0, int(time.time() - SERVER_STARTED_AT)),
        "debug_screenshots": dbg_count,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/debug/summary")
def get_debug_summary():
    from . import diag_log

    return diag_log.build_diagnostics_summary(runner, started_at=SERVER_STARTED_AT)


@app.get("/api/debug/logs")
def get_debug_logs(level: str = "all", q: str = "", source: str = "", limit: int = 200):
    from . import diag_log

    entries = diag_log.read_log_entries(limit=limit, level=level, q=q, source=source)
    return {
        "entries": entries,
        "stats": diag_log.log_stats(),
    }


@app.delete("/api/debug/logs")
def clear_debug_logs():
    from . import diag_log

    res = diag_log.clear_log()
    runner.clear_log()
    return res


@app.get("/api/debug/log")
def download_debug_log():
    from . import diag_log

    report = diag_log.build_diagnostic_report(include_log_tail=500)
    return PlainTextResponse(
        content=report,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="anim_studio_diag.log"'},
    )


@app.get("/api/debug/screenshots")
def list_debug_screenshots():
    from . import diag_log
    from datetime import datetime

    dbg_dir = DATA_DIR / "debug"
    if not dbg_dir.exists():
        return {"screenshots": []}
    files = sorted(dbg_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]
    out = []
    for p in files:
        meta = diag_log.parse_screenshot_meta(p.name)
        st = p.stat()
        out.append(
            {
                "name": p.name,
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "url": f"/api/debug/screenshots/{quote(p.name)}",
                **meta,
            }
        )
    return {"screenshots": out}


@app.get("/api/debug/screenshots/{name}")
def get_debug_screenshot(name: str):
    if Path(name).name != name or not name.lower().endswith(".png"):
        err("نام فایل نامعتبر است")
    p = DATA_DIR / "debug" / name
    if not p.is_file():
        err("یافت نشد", 404)
    return FileResponse(p)


@app.delete("/api/debug/screenshots/{name}")
def delete_debug_screenshot(name: str):
    if Path(name).name != name or not name.lower().endswith(".png"):
        err("نام فایل نامعتبر است")
    p = DATA_DIR / "debug" / name
    if not p.is_file():
        err("یافت نشد", 404)
    p.unlink(missing_ok=True)
    return {"ok": True, "name": name}


@app.delete("/api/debug/screenshots")
def clear_debug_screenshots():
    dbg_dir = DATA_DIR / "debug"
    removed = 0
    if dbg_dir.exists():
        for p in dbg_dir.glob("*.png"):
            p.unlink(missing_ok=True)
            removed += 1
    return {"ok": True, "removed": removed}


class RetryAllFailedIn(BaseModel):
    episode_id: Optional[int] = None


@app.post("/api/debug/retry_all_failed")
def debug_retry_all_failed(body: Optional[RetryAllFailedIn] = None):
    ep_id = body.episode_id if body else None
    if ep_id is not None:
        rows = db.q(
            "SELECT i.id FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=? AND i.status='failed'",
            (ep_id,),
        )
    else:
        rows = db.q("SELECT id FROM images WHERE status='failed'")
    retried = 0
    for r in rows:
        try:
            iid = int(r["id"])
            db.ex("DELETE FROM jobs WHERE image_id=? AND state='failed'", (iid,))
            enqueue_regenerate(iid, priority=5)
            retried += 1
        except Exception:
            pass
    if retried > 0:
        if runner.paused:
            runner.resume()
        else:
            runner.kick()
    return {"ok": True, "retried": retried}


@app.post("/api/debug/clear_failed_jobs")
def debug_clear_failed_jobs():
    deleted_failed = int((db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='failed'") or {}).get("n") or 0)
    if deleted_failed > 0:
        db.ex("DELETE FROM jobs WHERE state='failed'")
    recovered_stuck = 0
    if len(runner.workers) == 0:
        recovered_stuck = runner.recover_stale_jobs()
        if recovered_stuck > 0:
            runner.kick()
    return {"ok": True, "deleted_failed": deleted_failed, "recovered_stuck": recovered_stuck}


@app.post("/api/debug/reset_account/{aid}")
def debug_reset_account(aid: int):
    acct = db.one("SELECT id, name FROM accounts WHERE id=?", (aid,))
    if not acct:
        err("اکانت پیدا نشد", 404)
    db.ex(
        "UPDATE accounts SET status='ok', cooldown_until=NULL, fail_count=0, last_error=NULL WHERE id=?",
        (aid,),
    )
    if runner.blocked_account_id == aid:
        runner.blocked_account_id = None
        runner.blocked_account_name = None
        if runner.paused:
            runner.resume()
    else:
        runner.kick()
    return {"ok": True, "account_id": aid, "name": acct["name"]}


@app.post("/api/debug/backup_now")
def debug_backup_now():
    path = db.backup_db()
    if not path:
        err("گرفتن بکاپ ناموفق بود", 500)
    return {"ok": True, "path": path, "latest_backup": db.latest_backup_info()}


# ---- queue -----------------------------------------------------------------
@app.get("/api/queue")
def queue_status():
    return runner.status()


@app.post("/api/queue/pause")
def queue_pause():
    runner.pause()
    return runner.status()


@app.post("/api/queue/resume")
def queue_resume():
    runner.resume()
    return runner.status()


def _open_local_folder(folder_path: str) -> dict:
    p = Path(folder_path)
    p.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as e:
        return {"ok": False, "folder": str(p), "path": str(p), "error": str(e)}
    return {"ok": True, "folder": str(p), "path": str(p)}


class PickFolderIn(BaseModel):
    initial_dir: Optional[str] = None
    title: Optional[str] = None


class OpenPathIn(BaseModel):
    path: str


@app.post("/api/system/pick_folder")
async def pick_system_folder(body: Optional[PickFolderIn] = None):
    raw_init = ((body.initial_dir if body else None) or "").strip()
    cand = Path(raw_init) if raw_init else Path(str(db.get_setting("output_dir") or ROOT))
    if cand.is_dir():
        init_dir = str(cand)
    elif cand.parent.is_dir():
        init_dir = str(cand.parent)
    else:
        init_dir = str(ROOT)
    title = ((body.title if body else None) or "انتخاب پوشه ذخیره پروژه").strip()

    script = (
        "import json, os, sys, tkinter as tk; "
        "from tkinter import filedialog; "
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
        "chosen = filedialog.askdirectory(initialdir=sys.argv[1], title=sys.argv[2], mustexist=False); "
        "r.destroy(); "
        "print(json.dumps({'path': os.path.normpath(chosen) if chosen else None}, ensure_ascii=False))"
    )
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, init_dir, title,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
    except asyncio.TimeoutError:
        err("زمان انتخاب پوشه به پایان رسید.")
    except Exception as e:
        err(f"باز کردن پنجره انتخاب پوشه ناموفق بود: {e}")

    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        err(f"خطا در باز کردن پنجره انتخاب پوشه: {detail or proc.returncode}")

    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace").strip() or "{}")
    except Exception:
        payload = {}
    chosen = payload.get("path")
    if not chosen:
        return {"ok": True, "cancelled": True, "path": None}
    try:
        Path(chosen).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        err(f"امکان ساخت یا دسترسی به پوشه انتخاب‌شده نیست: {e}")
    return {"ok": True, "cancelled": False, "path": chosen}


@app.post("/api/system/open_folder")
def open_system_folder(body: OpenPathIn):
    target = (body.path or "").strip()
    if not target:
        err("مسیر پوشه خالی است")
    try:
        res = _open_local_folder(target)
    except OSError as e:
        err(f"امکان باز کردن پوشه نیست: {e}")
    if not res.get("ok"):
        err(res.get("error") or "باز کردن پوشه ناموفق بود")
    return res


@app.post("/api/open_folder/{eid}")
def open_folder(eid: int):
    ep = db.one("SELECT folder FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("یافت نشد", 404)
    return _open_local_folder(ep["folder"])


# ---- Word (.docx) extraction & smart text cleanup --------------------------

@app.post("/api/text/extract_docx")
async def extract_docx_route(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        extracted = decoupage.extract_docx_text(raw)
    except ValueError as e:
        err(str(e), 400)
    except Exception as e:
        err(f"خواندن فایل ورد ناموفق بود: {e}", 400)
    if not extracted:
        err("هیچ متنی در فایل ورد پیدا نشد.", 400)
    return {"text": extracted, "filename": file.filename or ""}


class TextCleanIn(BaseModel):
    text: str
    mode: Optional[str] = "direct"
    project_id: Optional[int] = 1


@app.post("/api/episodes/{eid}/split_narration_decoupage")
async def split_narration_decoupage_route(eid: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    if not ep:
        err("قسمت یافت نشد", 404)
    free_test = bool(db.get_setting("free_stage_testing"))
    if ep["status"] not in ("draft",):
        if not free_test:
            err("پس از شروع تولید تصاویر، تفکیک مجدد ممکن نیست؛ ابتدا حالت ویرایش را بزنید.")
        if _has_running_job(eid):
            err("هنگام ساخت تصویر امکان تفکیک پلان‌ها نیست؛ ابتدا متوقف کنید.")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if not plans:
        err("هیچ پلانی برای تفکیک وجود ندارد.")
    pid = int(ep.get("project_id") or 1)
    proj = db.get_project(pid)
    s = db.get_settings()
    eff_prov = (proj.get("text_provider") if proj else None) or s.get("provider")
    allowed = set(proj["allowed_accounts"]) if (proj and proj.get("allowed_accounts")) else None

    used_llm = False
    updated_plans: list[dict] = []
    if not os.environ.get("DECOUPAGE_TEST_MODE"):
        try:
            updated_plans, _ = await runner.run_with_failover(
                lambda p: decoupage.split_plans_narration_decoupage_with_llm(p, plans),
                lease=(eff_prov == "web"),
                allowed=allowed,
                provider_override=eff_prov,
            )
            used_llm = bool(updated_plans)
        except Exception:
            used_llm = False
    if not updated_plans:
        updated_plans = decoupage.split_plans_narration_decoupage_offline(plans)
        used_llm = False

    _save_plans(eid, updated_plans)
    saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
    if ep.get("folder") and Path(ep["folder"]).exists():
        storage.write_decoupage_txt(ep["folder"], ep, saved_plans)
    _, lock_warn = _sync_excel_files_for_episode(ep, saved_plans)
    if lock_warn:
        db.ex("UPDATE episodes SET warning=? WHERE id=?", (lock_warn, eid))
    return {"episode": episode_full(eid), "used_llm": used_llm}


@app.post("/api/text/clean")
async def clean_text_route(body: TextCleanIn):
    raw = (body.text or "").strip()
    if not raw:
        err("متنی برای پاک‌سازی وجود ندارد.")
    clean_mode = "narration" if str(body.mode or "").strip().lower() == "narration" else "direct"
    pid = int(body.project_id or 1)
    proj = db.get_project(pid)
    s = db.get_settings()
    eff_prov = (proj.get("text_provider") if proj else None) or s.get("provider")
    allowed = set(proj["allowed_accounts"]) if (proj and proj.get("allowed_accounts")) else None
    used_llm = False
    cleaned = ""
    if not os.environ.get("DECOUPAGE_TEST_MODE"):
        try:
            cleaned, _ = await runner.run_with_failover(
                lambda p: decoupage.clean_raw_text_with_llm(p, raw, mode=clean_mode),
                lease=(eff_prov == "web"),
                allowed=allowed,
                provider_override=eff_prov,
            )
            used_llm = bool((cleaned or "").strip())
        except Exception:
            used_llm = False
    if not cleaned or not cleaned.strip():
        cleaned = decoupage.clean_raw_text_offline(raw)
        used_llm = False
    return {"text": cleaned, "used_llm": used_llm}


@app.exception_handler(HTTPException)
async def http_exc(_, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


# ---- frontend --------------------------------------------------------------
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="static")

    @app.get("/{path:path}")
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        f = FRONTEND_DIST / path
        if path and f.is_file():
            return FileResponse(f)
        return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})


def main():
    import argparse
    import urllib.request
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    url = f"http://127.0.0.1:{a.port}"
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.5) as r:
            if r.status == 200 and json.loads(r.read().decode("utf-8", errors="replace")).get("ok") is True:
                print(f"Anim Studio is already running on {url}")
                if not a.no_browser:
                    webbrowser.open(url)
                return
    except Exception:
        pass

    if not a.no_browser:
        asyncio.get_event_loop_policy()
        import threading
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
