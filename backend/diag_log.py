"""Persistent rotating diagnostic log + retroactive DB error snapshot (no secrets)."""
from __future__ import annotations

import json
import platform
import sys
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
import logging
import os
from pathlib import Path

from .config import DATA_DIR

LOGS_DIR = DATA_DIR / "logs"
LOG_FILE = LOGS_DIR / "app.log"
_SECRET_SUBSTRS = ("key", "token", "secret", "password")

_lock = threading.Lock()
_logger: logging.Logger | None = None


def _get_logger() -> logging.Logger:
    global _logger
    with _lock:
        if _logger is not None:
            return _logger
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        lg = logging.getLogger("anim_studio.diag")
        lg.setLevel(logging.INFO)
        lg.propagate = False
        if not lg.handlers:
            h = RotatingFileHandler(
                LOG_FILE,
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
            lg.addHandler(h)
        _logger = lg
        return lg


def append_log(message: str, level: str = "INFO", source: str = "queue", *, force: bool = False) -> None:
    """Append one clean line to data/logs/app.log without ever raising."""
    if not force and (os.environ.get("DECOUPAGE_TEST_MODE") == "1" or "unittest" in sys.modules):
        return
    try:
        lg = _get_logger()
        clean = " ".join(str(message or "").splitlines()).strip()[:1200]
        if not clean:
            return
        line = f"[{source}] {clean}" if source else clean
        lvl = (level or "INFO").upper()
        if lvl == "ERROR":
            lg.error(line)
        elif lvl in ("WARN", "WARNING"):
            lg.warning(line)
        else:
            lg.info(line)
    except Exception:
        pass


def tail_lines(limit: int = 200) -> list[str]:
    """Return the last `limit` lines from data/logs/app.log."""
    try:
        if not LOG_FILE.is_file():
            return []
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-limit:]
    except Exception:
        return []


def _sanitize_settings(settings: dict) -> dict:
    out = {}
    for k, v in settings.items():
        lk = str(k).lower()
        if any(s in lk for s in _SECRET_SUBSTRS):
            out[k] = "***SET***" if v else ""
        else:
            out[k] = v
    return out


def build_diagnostic_report(include_log_tail: int = 500) -> str:
    """Build a secret-free diagnostic report covering past DB errors + recent file logs."""
    from . import db

    lines: list[str] = []
    lines.append(f"=== ANIM STUDIO DIAGNOSTIC REPORT ({datetime.now().isoformat(timespec='seconds')}) ===")
    lines.append(f"OS: {platform.platform()} | Python: {sys.version.split()[0]}")
    try:
        from .providers.web_provider import find_browser_executable

        lines.append(f"Browser: {find_browser_executable('chrome') or 'NOT_FOUND'}")
    except Exception:
        pass

    try:
        s = _sanitize_settings(db.get_settings())
        lines.append("\n--- SETTINGS (SANITIZED) ---")
        lines.append(json.dumps(s, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- SETTINGS ERROR: {e} ---")

    try:
        projects = db.q(
            "SELECT id, name, image_provider, text_provider, allowed_accounts FROM projects ORDER BY id"
        )
        lines.append(f"\n--- PROJECTS ({len(projects)}) ---")
        lines.append(json.dumps(projects, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- PROJECTS ERROR: {e} ---")

    try:
        accts = db.q(
            "SELECT id, kind, name, enabled, status, logged_in, priority, "
            "fail_count, success_streak, avg_gen_sec, images_done, session_images, "
            "cooldown_until, last_used, last_error FROM accounts ORDER BY id"
        )
        lines.append(f"\n--- ACCOUNTS ({len(accts)}) ---")
        lines.append(json.dumps(accts, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- ACCOUNTS ERROR: {e} ---")

    try:
        sync_rows = db.q(
            "SELECT account_id, project_id, refs_hash, ref_filenames, supported, "
            "last_synced_at, last_error, uploaded_extra_refs FROM chatgpt_project_sync ORDER BY account_id, project_id"
        )
        lines.append(f"\n--- CHATGPT_PROJECT_SYNC ({len(sync_rows)}) ---")
        lines.append(json.dumps(sync_rows, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- SYNC ERROR: {e} ---")

    try:
        ep_errs = db.q(
            "SELECT id, name, status, workflow_stage, audio_align_status, error, warning, audio_align_error "
            "FROM episodes WHERE (error IS NOT NULL AND error!='') "
            "OR (warning IS NOT NULL AND warning!='') "
            "OR (audio_align_error IS NOT NULL AND audio_align_error!='') "
            "ORDER BY id DESC LIMIT 30"
        )
        lines.append(f"\n--- EPISODES WITH ERRORS/WARNINGS ({len(ep_errs)}) ---")
        lines.append(json.dumps(ep_errs, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- EPISODE ERRORS READ FAIL: {e} ---")

    try:
        bad_imgs = db.q(
            "SELECT i.id, p.episode_id, p.number AS plan, i.idx, i.status, i.account_id, "
            "i.version, i.qa_score, i.qa_notes, i.error, i.updated_at "
            "FROM images i JOIN plans p ON p.id=i.plan_id "
            "WHERE i.status='failed' OR (i.error IS NOT NULL AND i.error!='') "
            "OR (i.qa_score IS NOT NULL AND i.qa_score < 7.0) "
            "ORDER BY i.id DESC LIMIT 60"
        )
        lines.append(f"\n--- FAILED / ERROR / LOW-QA IMAGES ({len(bad_imgs)}) ---")
        lines.append(json.dumps(bad_imgs, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- IMAGES ERROR READ FAIL: {e} ---")

    try:
        jobs = db.q(
            "SELECT id, image_id, state, attempts, priority, run_after, created_at, error "
            "FROM jobs ORDER BY id DESC LIMIT 60"
        )
        lines.append(f"\n--- ACTIVE/FAILED JOBS ({len(jobs)}) ---")
        lines.append(json.dumps(jobs, ensure_ascii=False, indent=2))
    except Exception as e:
        lines.append(f"\n--- JOBS ERROR READ FAIL: {e} ---")

    try:
        dbg_dir = DATA_DIR / "debug"
        shots = sorted(dbg_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True) if dbg_dir.exists() else []
        lines.append(f"\n--- DEBUG SCREENSHOTS ({len(shots)}) ---")
        for sp in shots[:30]:
            ts = datetime.fromtimestamp(sp.stat().st_mtime).isoformat(timespec="seconds")
            lines.append(f"  {sp.name} ({sp.stat().st_size} bytes, {ts})")
    except Exception as e:
        lines.append(f"\n--- DEBUG SCREENSHOTS ERROR: {e} ---")

    log_tail = tail_lines(include_log_tail)
    lines.append(f"\n--- APP.LOG TAIL ({len(log_tail)} lines) ---")
    lines.extend(log_tail if log_tail else ["(no entries yet)"])
    lines.append("\n=== END OF REPORT ===")
    return "\n".join(lines) + "\n"


def record_startup_snapshot() -> None:
    """Write a compact retroactive snapshot of existing DB errors into app.log on server boot."""
    try:
        from . import db

        append_log("Server started — capturing retroactive DB error snapshot.", source="startup")
        for a in db.q("SELECT id, name, status, fail_count, last_error FROM accounts WHERE last_error IS NOT NULL AND last_error!=''"):
            append_log(
                f"Existing account error acct#{a['id']} ({a['name']}, status={a['status']}, fails={a['fail_count']}): {a['last_error']}",
                level="WARN",
                source="startup-db",
            )
        for im in db.q(
            "SELECT i.id, p.episode_id, p.number, i.idx, i.status, i.error, i.updated_at "
            "FROM images i JOIN plans p ON p.id=i.plan_id "
            "WHERE i.status='failed' OR (i.error IS NOT NULL AND i.error!='') "
            "ORDER BY i.id DESC LIMIT 20"
        ):
            append_log(
                f"Existing image error img#{im['id']} (ep#{im['episode_id']} plan {im['number']}.{im['idx']}, {im['status']} @ {im['updated_at']}): {im['error']}",
                level="WARN",
                source="startup-db",
            )
    except Exception:
        pass
