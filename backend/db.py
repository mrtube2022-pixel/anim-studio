"""SQLite access layer (single file DB, thread-safe via a lock)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import DB_PATH, DEFAULT_SETTINGS

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  output_dir TEXT NOT NULL,
  images_per_plan INTEGER NOT NULL DEFAULT 2,
  crop_16_9 INTEGER NOT NULL DEFAULT 1,
  words_per_sec REAL NOT NULL DEFAULT 2.5,
  allowed_accounts TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK(kind IN ('web','api','gemini')),
  name TEXT NOT NULL,
  profile_dir TEXT, api_key TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'ok',
  cooldown_until TEXT,
  priority INTEGER NOT NULL DEFAULT 0,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS assets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK(kind IN ('prompt','ref','decoupage_sample')),
  slot INTEGER, title TEXT, path_or_text TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1, created_at TEXT
);
CREATE TABLE IF NOT EXISTS episodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, created_at TEXT NOT NULL, date_label TEXT,
  folder TEXT, mode TEXT NOT NULL, source_text TEXT,
  status TEXT NOT NULL DEFAULT 'draft', error TEXT
);
CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  number INTEGER NOT NULL, start_sec REAL, end_sec REAL,
  narration TEXT, mood TEXT, frame_text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS images (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL, path TEXT, account_id INTEGER, version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'pending',
  review TEXT NOT NULL DEFAULT 'pending', comment TEXT, error TEXT,
  edit_source_path TEXT NOT NULL DEFAULT '',
  continuity_ref_path TEXT NOT NULL DEFAULT '',
  chat_url TEXT NOT NULL DEFAULT '',
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL CHECK(type IN ('do','dont')),
  scope TEXT NOT NULL DEFAULT 'both' CHECK(scope IN ('decoupage','image','both')),
  text TEXT NOT NULL, weight INTEGER NOT NULL DEFAULT 1,
  source_image_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  attempts INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'queued',
  error TEXT, created_at TEXT,
  run_after TEXT,
  priority INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS episode_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL DEFAULT 1,
  title TEXT NOT NULL DEFAULT '',
  narration_text TEXT NOT NULL DEFAULT '',
  decoupage_text TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  source_episode_id INTEGER,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample_images (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sample_id INTEGER NOT NULL REFERENCES episode_samples(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  caption TEXT NOT NULL DEFAULT '',
  plan_number INTEGER,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plan_videos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL DEFAULT 1,
  source_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL,
  source_type TEXT NOT NULL DEFAULT 'manual',
  provider_name TEXT NOT NULL DEFAULT '',
  prompt TEXT NOT NULL DEFAULT '',
  path TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  selected INTEGER NOT NULL DEFAULT 1,
  duration_sec REAL,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS video_accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  email TEXT,
  site_id TEXT NOT NULL DEFAULT '',
  profile_dir TEXT,
  logged_in INTEGER NOT NULL DEFAULT 0,
  last_used TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chatgpt_project_sync (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  chatgpt_project_url TEXT,
  chatgpt_project_name TEXT,
  refs_hash TEXT NOT NULL DEFAULT '',
  ref_filenames TEXT NOT NULL DEFAULT '[]',
  supported INTEGER NOT NULL DEFAULT 1,
  last_synced_at TEXT,
  last_error TEXT,
  uploaded_extra_refs TEXT NOT NULL DEFAULT '{}',
  UNIQUE(account_id, project_id)
);
CREATE TABLE IF NOT EXISTS episode_characters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '',
  english_tag TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_daily_stats (
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  day TEXT NOT NULL,
  images_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (account_id, day)
);
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL DEFAULT 1,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS series_assets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
  kind TEXT NOT NULL DEFAULT 'character' CHECK(kind IN ('character','object')),
  name TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '',
  english_tag TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_assets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL DEFAULT 1,
  kind TEXT NOT NULL DEFAULT 'character' CHECK(kind IN ('character','object')),
  name TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '',
  english_tag TEXT NOT NULL DEFAULT '',
  aliases TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  auto_match INTEGER NOT NULL DEFAULT 1,
  path TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

MIGRATIONS = [
    ("episodes", "audio_sec", "REAL"),
    ("episodes", "warning", "TEXT"),
    ("accounts", "images_done", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "last_used", "TEXT"),
    ("accounts", "logged_in", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "limited_at", "TEXT"),
    ("accounts", "session_images", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "email", "TEXT"),
    ("assets", "project_id", "INTEGER NOT NULL DEFAULT 1"),
    ("episodes", "project_id", "INTEGER NOT NULL DEFAULT 1"),
    ("episodes", "directing_style", "TEXT"),
    ("rules", "project_id", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "directing_style", "TEXT NOT NULL DEFAULT 'balanced'"),
    ("projects", "cover_path", "TEXT"),
    ("projects", "style_playbook", "TEXT NOT NULL DEFAULT ''"),
    ("episode_characters", "aliases", "TEXT NOT NULL DEFAULT ''"),
    ("series_assets", "aliases", "TEXT NOT NULL DEFAULT ''"),
    ("episode_characters", "auto_match", "INTEGER NOT NULL DEFAULT 1"),
    ("series_assets", "auto_match", "INTEGER NOT NULL DEFAULT 1"),
    ("project_assets", "aliases", "TEXT NOT NULL DEFAULT ''"),
    ("project_assets", "auto_match", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "style_playbook_enabled", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "style_playbook_updated_at", "TEXT"),
    ("projects", "text_provider", "TEXT"),
    ("projects", "image_provider", "TEXT"),
    ("plans", "director_note", "TEXT NOT NULL DEFAULT ''"),
    ("plans", "is_contrast", "INTEGER NOT NULL DEFAULT 0"),
    ("plans", "prompt_en", "TEXT NOT NULL DEFAULT ''"),
    ("episodes", "workflow_stage", "TEXT NOT NULL DEFAULT 'prompts'"),
    ("episodes", "audio_path", "TEXT"),
    ("episodes", "smart_analysis", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "source", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "english_slug", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "aspect_ratio", "TEXT NOT NULL DEFAULT '16:9'"),
    ("projects", "width", "INTEGER NOT NULL DEFAULT 1920"),
    ("projects", "height", "INTEGER NOT NULL DEFAULT 1080"),
    ("projects", "style_auto_grow", "INTEGER NOT NULL DEFAULT 1"),
    ("episodes", "visual_bible", "TEXT NOT NULL DEFAULT ''"),
    ("images", "qa_score", "REAL"),
    ("images", "qa_notes", "TEXT NOT NULL DEFAULT ''"),
    ("images", "qa_provider", "TEXT NOT NULL DEFAULT ''"),
    ("images", "qa_retries", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "fail_count", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "success_streak", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "avg_gen_sec", "REAL NOT NULL DEFAULT 0"),
    ("episodes", "audio_align_status", "TEXT NOT NULL DEFAULT ''"),
    ("episodes", "audio_align_error", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "premiere_audio_mode", "TEXT NOT NULL DEFAULT 'full'"),
    ("accounts", "avg_cycle_images", "REAL NOT NULL DEFAULT 0"),
    ("accounts", "cycle_samples", "INTEGER NOT NULL DEFAULT 0"),
    ("images", "qa_fix_hint", "TEXT NOT NULL DEFAULT ''"),
    ("images", "regen_hint", "TEXT NOT NULL DEFAULT ''"),
    ("plans", "decoupage_text", "TEXT NOT NULL DEFAULT ''"),
    ("plans", "video_note", "TEXT NOT NULL DEFAULT ''"),
    ("plans", "selected_decoupages", "TEXT NOT NULL DEFAULT ''"),
    ("episodes", "series_id", "INTEGER"),
    ("episodes", "episode_number", "INTEGER"),
    ("series", "directing_style", "TEXT NOT NULL DEFAULT ''"),
    ("chatgpt_project_sync", "uploaded_extra_refs", "TEXT NOT NULL DEFAULT '{}'"),
    ("jobs", "run_after", "TEXT"),
    ("jobs", "priority", "INTEGER NOT NULL DEFAULT 0"),
    ("images", "edit_source_path", "TEXT NOT NULL DEFAULT ''"),
    ("images", "continuity_ref_path", "TEXT NOT NULL DEFAULT ''"),
    ("images", "chat_url", "TEXT NOT NULL DEFAULT ''"),
]


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            db_path = Path(DB_PATH)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(db_path, timeout=30.0, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA foreign_keys=ON")
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _conn.execute("PRAGMA busy_timeout=15000")
            _conn.executescript(SCHEMA)
            for table, col, decl in MIGRATIONS:
                cols = {r[1] for r in _conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    _conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            # Upgrade legacy accounts table CHECK constraint to include 'gemini' without losing rows.
            acct_ddl = (_conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'").fetchone() or [""])[0] or ""
            if "'gemini'" not in acct_ddl and "accounts" in acct_ddl:
                acct_cols = [r[1] for r in _conn.execute("PRAGMA table_info(accounts)").fetchall()]
                col_list = ", ".join(acct_cols)
                _conn.execute("PRAGMA foreign_keys=OFF")
                _conn.executescript(
                    f"""
                    CREATE TABLE accounts_new (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      kind TEXT NOT NULL CHECK(kind IN ('web','api','gemini')),
                      name TEXT NOT NULL,
                      profile_dir TEXT, api_key TEXT,
                      enabled INTEGER NOT NULL DEFAULT 1,
                      status TEXT NOT NULL DEFAULT 'ok',
                      cooldown_until TEXT,
                      priority INTEGER NOT NULL DEFAULT 0,
                      last_error TEXT,
                      images_done INTEGER NOT NULL DEFAULT 0,
                      last_used TEXT,
                      logged_in INTEGER NOT NULL DEFAULT 0,
                      limited_at TEXT,
                      session_images INTEGER NOT NULL DEFAULT 0,
                      email TEXT,
                      source TEXT NOT NULL DEFAULT '',
                      fail_count INTEGER NOT NULL DEFAULT 0,
                      success_streak INTEGER NOT NULL DEFAULT 0,
                      avg_gen_sec REAL NOT NULL DEFAULT 0,
                      avg_cycle_images REAL NOT NULL DEFAULT 0,
                      cycle_samples INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO accounts_new({col_list}) SELECT {col_list} FROM accounts;
                    DROP TABLE accounts;
                    ALTER TABLE accounts_new RENAME TO accounts;
                    """
                )
                _conn.execute("PRAGMA foreign_keys=ON")
            for k, v in DEFAULT_SETTINGS.items():
                _conn.execute(
                    "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, json.dumps(v))
                )
            if _conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
                def _s(k: str):
                    row = _conn.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
                    return json.loads(row[0]) if row else DEFAULT_SETTINGS.get(k)

                _conn.execute(
                    "INSERT INTO projects(id,name,description,output_dir,images_per_plan,crop_16_9,words_per_sec,allowed_accounts,created_at) "
                    "VALUES(1,?,?,?,?,?,?,?,?)",
                    (
                        "پروژه اصلی",
                        "پروژه پیش‌فرض استودیو",
                        str(_s("output_dir") or DEFAULT_SETTINGS["output_dir"]),
                        int(_s("images_per_plan") or 2),
                        1 if _s("crop_16_9") else 0,
                        float(_s("words_per_sec") or 2.5),
                        "[]",
                        now(),
                    ),
                )
            # Migrate legacy decoupage_sample assets into rich episode_samples once if empty.
            if _conn.execute("SELECT COUNT(*) FROM episode_samples").fetchone()[0] == 0:
                legacy = _conn.execute(
                    "SELECT project_id, title, path_or_text, created_at FROM assets "
                    "WHERE kind='decoupage_sample' AND active=1 ORDER BY id"
                ).fetchall()
                for leg in legacy:
                    _conn.execute(
                        "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) "
                        "VALUES(?,?,?,?,1,?)",
                        (int(leg["project_id"] or 1), leg["title"] or "نمونه قبلی", "", leg["path_or_text"] or "", leg["created_at"] or now()),
                    )
            # Jobs, images, and plans left running after a crash go back to pending/queued.
            _conn.execute("UPDATE jobs SET state='queued' WHERE state='running'")
            _conn.execute("UPDATE images SET status='pending' WHERE status='running'")
            _conn.execute("UPDATE plans SET status='pending' WHERE status='running'")
            _conn.execute("UPDATE plan_videos SET status='failed', error='تولید ویدیو هنگام بستن برنامه متوقف شد' WHERE status='running'")
            _conn.commit()
        return _conn


def backup_dir() -> Path:
    return Path(DB_PATH).parent / "backups"


def backup_db(keep: int = 7) -> str | None:
    """Create a WAL-safe online SQLite backup once per day (or overwrite today's) and prune older ones."""
    with _lock:
        src = conn()
        bdir = backup_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        fname = f"app_{datetime.now():%Y-%m-%d}.db"
        dst_path = bdir / fname
        tmp_path = bdir / f".{fname}.tmp"
        try:
            dst = sqlite3.connect(tmp_path, timeout=15.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
            tmp_path.replace(dst_path)
            backups = sorted(bdir.glob("app_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in backups[max(1, keep):]:
                old.unlink(missing_ok=True)
            return str(dst_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            return None


def latest_backup_info() -> dict[str, Any] | None:
    bdir = backup_dir()
    if not bdir.exists():
        return None
    backups = sorted(bdir.glob("app_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not backups:
        return None
    p = backups[0]
    st = p.stat()
    return {
        "name": p.name,
        "size": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
    }


def q(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql: str, args: tuple | list = ()) -> int:
    with _lock:
        c = conn()
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid or 0


# ---- settings ---------------------------------------------------------------

def get_settings() -> dict[str, Any]:
    out = {r["key"]: json.loads(r["value"]) for r in q("SELECT key,value FROM settings")}
    # Ensure newly added builtin video web sites (e.g. Grok Imagine) appear in existing DBs
    default_sites = DEFAULT_SETTINGS.get("video_web_sites")
    if isinstance(default_sites, list):
        cur_sites = out.get("video_web_sites")
        if isinstance(cur_sites, list):
            seen_ids = {str((s or {}).get("id") or "") for s in cur_sites if isinstance(s, dict)}
            merged = list(cur_sites)
            for ds in default_sites:
                if str(ds.get("id") or "") not in seen_ids:
                    merged.append(dict(ds))
            out["video_web_sites"] = merged
        else:
            out["video_web_sites"] = [dict(ds) for ds in default_sites]
    return out


def get_setting(key: str) -> Any:
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(r["value"]) if r else DEFAULT_SETTINGS.get(key)


def set_settings(values: dict[str, Any]) -> None:
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            continue
        ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
           (k, json.dumps(v)))


# ---- projects ---------------------------------------------------------------

def _parse_project(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    p = dict(row)
    try:
        raw = json.loads(p.get("allowed_accounts") or "[]")
        p["allowed_accounts"] = [int(x) for x in raw] if isinstance(raw, list) else []
    except Exception:
        p["allowed_accounts"] = []
    p["crop_16_9"] = bool(p.get("crop_16_9", 1))
    p["directing_style"] = p.get("directing_style") or "balanced"
    p["style_playbook"] = p.get("style_playbook") or ""
    p["style_playbook_enabled"] = bool(p.get("style_playbook_enabled", 1))
    p["style_auto_grow"] = bool(p.get("style_auto_grow", 1))
    p["text_provider"] = (p.get("text_provider") or "").strip() or None
    p["image_provider"] = (p.get("image_provider") or "").strip() or None
    from .pipeline.storage import slugify_english
    raw_slug = (p.get("english_slug") or "").strip()
    p["english_slug"] = slugify_english(raw_slug or p.get("name") or f"project_{p.get('id', 1)}", fallback=f"project_{p.get('id', 1)}")
    from .imaging import resolve_dimensions
    ar, w, h = resolve_dimensions(p.get("aspect_ratio"), p.get("width"), p.get("height"))
    p["aspect_ratio"] = ar
    p["width"] = w
    p["height"] = h
    return p


def list_projects() -> list[dict[str, Any]]:
    return [_parse_project(r) for r in q("SELECT * FROM projects ORDER BY id")]


def get_project(project_id: int) -> dict[str, Any] | None:
    return _parse_project(one("SELECT * FROM projects WHERE id=?", (project_id,)))


def default_project_id() -> int:
    r = one("SELECT id FROM projects ORDER BY id LIMIT 1")
    return int(r["id"]) if r else 1
