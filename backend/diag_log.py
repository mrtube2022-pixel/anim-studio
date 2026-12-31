"""Persistent rotating diagnostic log, secret redaction, smart bug triage & DB snapshot."""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .config import DATA_DIR, DB_PATH

LOGS_DIR = DATA_DIR / "logs"
LOG_FILE = LOGS_DIR / "app.log"
_SECRET_SUBSTRS = ("key", "token", "secret", "password")

_lock = threading.Lock()
_logger: logging.Logger | None = None
_LOG_STATS_CACHE: tuple[tuple[Any, ...], dict[str, Any]] | None = None
_STORAGE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ENV_CACHE: dict[str, tuple[float, Any]] = {}

# Inline secret redaction patterns (OpenAI, Gemini/Google, Bearer tokens, URL/JSON/dict/header secrets)
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{20,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-+/=]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:api_?key|key|token|access_token|secret)=)[^&\s\"'<>]+"), r"\1[REDACTED]"),
    (
        re.compile(r'(?i)("(?:api_?key|authorization|token|secret|password)"\s*:\s*")[^"]+(")'),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(r"(?i)('(?:api_?key|authorization|token|secret|password)'\s*:\s*')[^']+(')"),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(r"(?i)\b(x-(?:goog-)?api-key\s*:\s*)[^\s,;\"'<>]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(__Secure-next-auth\.session-token=)[^\s;,\"'<>]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(Cookie\s*:\s*)[^\r\n]+"),
        r"\1[REDACTED]",
    ),
)

_HTTP_AUTH_CODE_RE = re.compile(r"(?<!\d)(?:401|403)(?!\d)")
_HTTP_RATE_CODE_RE = re.compile(r"(?<!\d)429(?!\d)")
_HTTP_NET_CODE_RE = re.compile(r"(?<!\d)(?:502|503|504)(?!\d)")
_LOG_ERROR_RE = re.compile(
    r"traceback|exception|ناموفق|رد محتوایی|خطا|(?<!\w)(?:error|failed|fatal|ref_clone_output|no_file_input|no_prompt_box|upload_stalled)(?!\w)|(?<!\d)(?:401|403|500|502|503|504)(?!\d)",
    re.I,
)
_LOG_WARN_RE = re.compile(
    r"محدودیت|متوقف|تایم‌اوت|ریستارت خودکار|نشت رنگ|تشخیص رنگ|تلاش مجدد|(?<!\w)(?:warn|warning|captcha|rate[_\s]?limit|cooldown|timeout|timed out|stalled)(?!\w)|(?<!\d)429(?!\d)",
    re.I,
)
_LOG_BENIGN_ERROR_RE = re.compile(r"(?i)\b(?:0\s+errors?|errors?\s*[:=]\s*0|no\s+errors?|error\s*[:=]\s*none)\b")

_LOG_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+\[(?P<lvl>[A-Z]+)\]\s+(?:\[(?P<src>[^\]]+)\]\s+)?(?P<msg>.*)$"
)

_SCREENSHOT_NAME_RE = re.compile(r"^web_(?P<tag>.+)_acct(?P<acct>\d+)_(?P<ts>\d+)\.png$", re.IGNORECASE)

_SCREENSHOT_TAG_META: dict[str, tuple[str, str]] = {
    "upload_stalled": ("گیرکردن آپلود مرجع", "آپلود فایل مرجع در ChatGPT متوقف شد یا طولانی شد."),
    "no_file_input": ("نبود فیلد آپلود فایل", "دکمه یا ورودی آپلود تصویر در صفحه وب پیدا نشد."),
    "upload_not_attached": ("عدم پیوست شدن فایل", "فایل ارسال شد اما در کادر پیام نمایش داده نشد."),
    "no_prompt_box": ("نبود کادر پرامپت", "صفحه ChatGPT کامل لود نشده یا نیاز به ورود مجدد دارد."),
    "text_timeout": ("تایم‌اوت پاسخ متنی", "پاسخ متنی مدل در مهلت تعیین‌شده کامل نشد."),
    "empty_reply": ("پاسخ خالی مدل", "مدل پاسخ بدون متن یا تصویر برگرداند."),
    "ref_clone_output": ("تکرار تصویر مرجع", "تصویر خروجی شبیه تصویر مرجع بود و رد شد."),
    "no_image": ("تولید نشدن تصویر", "مدل پاسخ داد اما خروجی تصویری در صفحه پیدا نشد."),
    "image_timeout": ("تایم‌اوت ساخت تصویر", "ساخت تصویر از زمان مجاز گذشت."),
}


def redact_secrets(text: str) -> str:
    """Scrub API keys, bearer tokens, and query-string secrets from arbitrary text."""
    s = str(text or "")
    if not s:
        return ""
    for pat, repl in _REDACT_PATTERNS:
        s = pat.sub(repl, s)
    return s


def parse_screenshot_meta(name: str) -> dict[str, Any]:
    """Extract structured tag, account_id, and Persian labels from a debug screenshot filename."""
    m = _SCREENSHOT_NAME_RE.match(name or "")
    if not m:
        return {
            "tag": "other",
            "tag_label": "اسکرین‌شات خطا",
            "tag_hint": "",
            "account_id": None,
        }
    tag = m.group("tag")
    label, hint = _SCREENSHOT_TAG_META.get(tag, (tag.replace("_", " "), ""))
    try:
        acct_id = int(m.group("acct"))
    except ValueError:
        acct_id = None
    return {
        "tag": tag,
        "tag_label": label,
        "tag_hint": hint,
        "account_id": acct_id,
    }


def infer_log_level(message: str) -> str:
    """Infer INFO / WARN / ERROR level for a freeform log line (Persian + English)."""
    clean = str(message or "")
    if not clean:
        return "INFO"
    if _LOG_ERROR_RE.search(clean) and not _LOG_BENIGN_ERROR_RE.search(clean):
        return "ERROR"
    if _LOG_WARN_RE.search(clean):
        return "WARN"
    return "INFO"


def classify_error(err_text: str) -> dict[str, str]:
    """Classify an error string into a stable category, Persian label, severity, and fix hint."""
    low = str(err_text or "").lower()
    if any(k in low for k in ("captcha", "cloudflare", "bot_check", "bot check", "verify you are human", "تایید انسانی")):
        return {
            "code": "bot_check",
            "label": "CAPTCHA / بررسی امنیتی",
            "severity": "critical",
            "hint": "مرورگر اکانت را باز کنید و تایید امنیتی را انجام دهید.",
        }
    if _HTTP_AUTH_CODE_RE.search(low) or any(
        k in low
        for k in (
            "auth_error",
            "unauthorized",
            "forbidden",
            "invalid api key",
            "incorrect api key",
            "api key not valid",
            "authentication",
            "not logged in",
            "login required",
            "session expired",
            "session_expired",
            "invalid session",
            "نیاز به ورود",
            "ورود مجدد",
            "احراز هویت",
            "کلید api نامعتبر",
        )
    ):
        return {
            "code": "auth",
            "label": "خطای ورود / کلید API",
            "severity": "critical",
            "hint": "ورود مجدد به اکانت یا بررسی کلید API در تنظیمات لازم است.",
        }
    if _HTTP_RATE_CODE_RE.search(low) or any(
        k in low for k in ("rate limit", "rate_limit", "quota", "محدودیت", "cooldown", "limit reached", "too many")
    ):
        return {
            "code": "rate_limit",
            "label": "محدودیت سهمیه / نرخ",
            "severity": "warning",
            "hint": "اکانت در استراحت موقت است؛ اکانت دیگر اضافه کنید یا منتظر پایان زمان بمانید.",
        }
    if any(k in low for k in ("policy", "content_policy", "safety", "violation", "رد محتوایی", "مغایر با قوانین")):
        return {
            "code": "policy",
            "label": "رد محتوایی",
            "severity": "warning",
            "hint": "متن پرامپت این پلان را نرم‌تر یا ساده‌تر کنید و دوباره بسازید.",
        }
    if any(k in low for k in ("ref_clone", "کپی مرجع", "تکرار مرجع", "شبیه تصویر مرجع")):
        return {
            "code": "ref_clone",
            "label": "تکرار تصویر مرجع",
            "severity": "warning",
            "hint": "مدل به‌جای صحنه جدید، مرجع را تکرار کرده است؛ تلاش مجدد معمولاً مشکل را حل می‌کند.",
        }
    if any(k in low for k in ("upload", "attach", "file_input", "آپلود", "پیوست")):
        return {
            "code": "upload",
            "label": "خطای آپلود مرجع",
            "severity": "warning",
            "hint": "اتصال اینترنت/VPN یا همگام‌سازی پروژه ChatGPT را بررسی کنید و دوباره تلاش کنید.",
        }
    if any(k in low for k in ("timeout", "timed out", "stalled", "تایم‌اوت", "زمان مجاز", "طول کشید")):
        return {
            "code": "timeout",
            "label": "تایم‌اوت",
            "severity": "warning",
            "hint": "سرعت پاسخ سرور یا اینترنت کند بوده؛ می‌توانید زمان مجاز را در تنظیمات افزایش دهید.",
        }
    if _HTTP_NET_CODE_RE.search(low) or any(
        k in low for k in ("connection", "network", "dns", "socket", "ssl", "proxy", "اتصال")
    ):
        return {
            "code": "network",
            "label": "خطای شبکه / اتصال",
            "severity": "warning",
            "hint": "اتصال اینترنت یا فیلترشکن را بررسی کرده و تلاش مجدد بزنید.",
        }
    return {
        "code": "general",
        "label": "خطای اجرا",
        "severity": "warning",
        "hint": "متن خطا و اسکرین‌شات‌های دیباگ را بررسی کنید و در صورت نیاز تلاش مجدد بزنید.",
    }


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
    """Append one clean, secret-redacted line to data/logs/app.log without ever raising."""
    if not force and (os.environ.get("DECOUPAGE_TEST_MODE") == "1" or "unittest" in sys.modules):
        return
    try:
        lg = _get_logger()
        clean = redact_secrets(" ".join(str(message or "").splitlines()).strip())[:1200]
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


def _tail_file_lines(path: Path, limit: int) -> list[str]:
    if limit <= 0 or not path.is_file():
        return []
    size = path.stat().st_size
    if size == 0:
        return []
    chunk_size = 65536
    data = b""
    with path.open("rb") as fh:
        pos = size
        while pos > 0 and data.count(b"\n") <= limit + 2:
            step = min(chunk_size, pos)
            pos -= step
            fh.seek(pos)
            data = fh.read(step) + data
    text = data.decode("utf-8", errors="replace")
    raw_lines = text.splitlines()
    if pos > 0 and raw_lines:
        raw_lines = raw_lines[1:]
    return raw_lines[-limit:]


def _log_rotation_files() -> list[Path]:
    """Return [app.log, app.log.1, app.log.2, app.log.3] for existing files (newest first)."""
    files: list[Path] = []
    if LOG_FILE.is_file():
        files.append(LOG_FILE)
    for idx in range(1, 4):
        rotated = LOG_FILE.with_name(f"{LOG_FILE.name}.{idx}")
        if rotated.is_file():
            files.append(rotated)
    return files


def tail_lines(limit: int = 200) -> list[str]:
    """Return the last `limit` secret-redacted lines from app.log (spanning rotated backups if needed)."""
    if limit <= 0:
        return []
    try:
        collected_chunks: list[list[str]] = []
        remaining = limit
        for path in _log_rotation_files():
            if remaining <= 0:
                break
            chunk = _tail_file_lines(path, remaining)
            if chunk:
                collected_chunks.append(chunk)
                remaining -= len(chunk)
        # Re-assemble in chronological order (oldest rotated -> current app.log)
        ordered: list[str] = []
        for chunk in reversed(collected_chunks):
            ordered.extend(chunk)
        return [redact_secrets(ln) for ln in ordered[-limit:]]
    except Exception:
        return []


def parse_log_line(raw: str) -> dict[str, str]:
    """Parse one app.log line into structured timestamp/level/source/message fields."""
    clean = redact_secrets(raw)
    m = _LOG_LINE_RE.match(clean)
    if m:
        lvl = m.group("lvl").upper()
        if lvl == "WARNING":
            lvl = "WARN"
        return {
            "timestamp": m.group("ts"),
            "level": lvl,
            "source": m.group("src") or "app",
            "message": m.group("msg"),
            "raw": clean,
        }
    return {
        "timestamp": "",
        "level": infer_log_level(clean),
        "source": "app",
        "message": clean,
        "raw": clean,
    }


def read_log_entries(
    limit: int = 200,
    level: str = "all",
    q: str = "",
    source: str = "",
) -> list[dict[str, str]]:
    """Read structured, filtered recent entries from data/logs/app.log."""
    safe_limit = max(1, min(1000, int(limit or 200)))
    scan = max(safe_limit * 4, 800) if (level not in ("", "all") or q or source) else safe_limit
    raw_lines = tail_lines(scan)
    lvl_filter = (level or "all").strip().lower()
    q_low = (q or "").strip().lower()
    src_low = (source or "").strip().lower()

    out: list[dict[str, str]] = []
    for raw in raw_lines:
        item = parse_log_line(raw)
        if lvl_filter == "error" and item["level"] != "ERROR":
            continue
        elif lvl_filter in ("warn", "warning") and item["level"] != "WARN":
            continue
        elif lvl_filter in ("errors_warnings", "issues") and item["level"] not in ("ERROR", "WARN"):
            continue
        elif lvl_filter == "info" and item["level"] != "INFO":
            continue
        if src_low and item["source"].lower() != src_low:
            continue
        if q_low and q_low not in item["raw"].lower():
            continue
        out.append(item)
    return out[-safe_limit:]


def clear_log() -> dict[str, Any]:
    """Safely truncate app.log and remove rotated backups (closing RotatingFileHandler on Windows first)."""
    global _logger, _LOG_STATS_CACHE
    with _lock:
        removed_bytes = 0
        try:
            if _logger is not None:
                for h in list(_logger.handlers):
                    try:
                        h.flush()
                        h.close()
                    except Exception:
                        pass
                    _logger.removeHandler(h)
                _logger = None
            if LOG_FILE.is_file():
                removed_bytes += LOG_FILE.stat().st_size
                LOG_FILE.write_text("", encoding="utf-8")
            for idx in range(1, 4):
                rotated = LOG_FILE.with_name(f"{LOG_FILE.name}.{idx}")
                if rotated.is_file():
                    removed_bytes += rotated.stat().st_size
                    rotated.unlink(missing_ok=True)
            _LOG_STATS_CACHE = None
            return {"ok": True, "cleared_bytes": removed_bytes}
        except Exception as e:
            _LOG_STATS_CACHE = None
            return {"ok": False, "cleared_bytes": removed_bytes, "error": str(e)}


def log_stats() -> dict[str, Any]:
    """Return compact stats about app.log using mtime/size caching for fast polling."""
    global _LOG_STATS_CACHE
    files = _log_rotation_files()
    sig: list[Any] = [str(LOG_FILE)]
    total_size = 0
    for p in files:
        try:
            st = p.stat()
            sig.append((p.name, st.st_mtime_ns, st.st_size))
            total_size += st.st_size
        except OSError:
            pass
    cache_key = tuple(sig)
    cached = _LOG_STATS_CACHE
    if cached is not None and cached[0] == cache_key:
        return dict(cached[1])

    exists = bool(files)
    recent = read_log_entries(limit=300)
    err_cnt = sum(1 for r in recent if r["level"] == "ERROR")
    warn_cnt = sum(1 for r in recent if r["level"] == "WARN")
    result = {
        "exists": exists,
        "size_bytes": total_size,
        "recent_total": len(recent),
        "recent_errors": err_cnt,
        "recent_warnings": warn_cnt,
    }
    _LOG_STATS_CACHE = (cache_key, result)
    return dict(result)


def storage_stats(target_path: Path | None = None) -> dict[str, Any]:
    """Return disk space info for DATA_DIR (or given path) with short TTL caching."""
    p = target_path or DATA_DIR
    try:
        probe = p if p.exists() else p.parent
        key = str(probe)
        now_ts = time.monotonic()
        cached = _STORAGE_CACHE.get(key)
        if cached is not None and (now_ts - cached[0]) < 15.0:
            return dict(cached[1])
        usage = shutil.disk_usage(probe)
        total_gb = round(usage.total / (1024 ** 3), 2)
        free_gb = round(usage.free / (1024 ** 3), 2)
        used_pct = round((usage.used / usage.total) * 100, 1) if usage.total else 0.0
        res = {
            "path": key,
            "total_gb": total_gb,
            "free_gb": free_gb,
            "used_pct": used_pct,
            "low_space": free_gb < 2.0,
            "critical_space": free_gb < 0.5,
        }
        _STORAGE_CACHE[key] = (now_ts, res)
        return dict(res)
    except Exception:
        return {
            "path": str(p),
            "total_gb": 0.0,
            "free_gb": 0.0,
            "used_pct": 0.0,
            "low_space": False,
            "critical_space": False,
        }


def _cached_ffmpeg_ok() -> bool:
    now_ts = time.monotonic()
    cached = _ENV_CACHE.get("ffmpeg_ok")
    if cached is not None and (now_ts - cached[0]) < 60.0:
        return bool(cached[1])
    ok = bool(shutil.which("ffmpeg"))
    _ENV_CACHE["ffmpeg_ok"] = (now_ts, ok)
    return ok


def _cached_browser_executable(channel: str) -> str | None:
    from .providers.web_provider import find_browser_executable

    key = f"browser:{channel}"
    now_ts = time.monotonic()
    cached = _ENV_CACHE.get(key)
    if cached is not None and (now_ts - cached[0]) < 60.0:
        return cached[1]
    exe = find_browser_executable(channel)
    _ENV_CACHE[key] = (now_ts, exe)
    return exe


def _is_actively_limited(acct: dict[str, Any]) -> bool:
    if str(acct.get("status") or "") != "limited":
        return False
    cu = acct.get("cooldown_until")
    if not cu:
        return True
    try:
        return datetime.fromisoformat(str(cu)) > datetime.now()
    except Exception:
        return True


def _active_job_ids(runner_obj: Any) -> set[int]:
    if runner_obj is None:
        return set()
    fn = getattr(runner_obj, "active_job_ids", None)
    if callable(fn):
        try:
            return {int(x) for x in fn()}
        except Exception:
            pass
    workers = getattr(runner_obj, "workers", {}) or {}
    out: set[int] = set()
    for w in workers.values():
        if isinstance(w, dict) and w.get("job_id") is not None:
            try:
                out.add(int(w["job_id"]))
            except Exception:
                pass
    return out


def _stuck_running_jobs_where(runner_obj: Any) -> tuple[str, tuple[Any, ...]]:
    """Return SQL predicate & params selecting orphaned state='running' jobs."""
    active_ids = sorted(_active_job_ids(runner_obj))
    if active_ids:
        ph = ",".join("?" for _ in active_ids)
        return f"(j.state='running' AND j.id NOT IN ({ph}))", tuple(active_ids)
    # Fallback if workers exist without job_id metadata (e.g. test mocks)
    workers = getattr(runner_obj, "workers", {}) or {} if runner_obj is not None else {}
    if len(workers) > 0:
        return "(0=1)", ()
    return "(j.state='running')", ()


def _sanitize_settings(settings: dict) -> dict:
    out = {}
    for k, v in settings.items():
        lk = str(k).lower()
        if any(s in lk for s in _SECRET_SUBSTRS):
            out[k] = "***SET***" if v else ""
        else:
            out[k] = v
    return out


def _collect_core_metrics(
    runner_obj: Any = None,
    started_at: float | None = None,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Single source of truth for system metrics and exact DB issue counts used by /api/health & /api/debug/summary."""
    from . import db
    from .providers import account_pool as pool

    settings = db.get_settings()
    channel = str(settings.get("web_browser_channel", "chrome") or "chrome")
    browser_exe = _cached_browser_executable(channel)
    browser_ok = bool(browser_exe)
    db_path = Path(db.DB_PATH)
    db_ok = db_path.is_file()
    db_size = db_path.stat().st_size if db_ok else 0
    latest_bkp = db.latest_backup_info()
    target_data_dir = Path(data_dir) if data_dir is not None else Path(DATA_DIR)
    disk = storage_stats(target_data_dir)
    lstats = log_stats()
    ffmpeg_ok = _cached_ffmpeg_ok()
    uptime_sec = max(0, int(time.time() - started_at)) if started_at else 0

    accounts = pool.list_accounts()
    enabled_accts = [a for a in accounts if int(a.get("enabled") or 0)]
    active_bot_accts = [a for a in enabled_accts if a.get("status") == "bot_check"]
    active_auth_accts = [a for a in enabled_accts if a.get("status") == "auth_error"]
    active_limited_accts = [a for a in enabled_accts if _is_actively_limited(a)]
    needs_browser = settings.get("provider") == "web" or any(a["kind"] == "web" for a in enabled_accts)

    total_failed_images = int((db.one("SELECT COUNT(*) AS n FROM images WHERE status='failed'") or {}).get("n") or 0)
    failed_jobs_count = int((db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='failed'") or {}).get("n") or 0)
    stuck_where, stuck_params = _stuck_running_jobs_where(runner_obj)
    stuck_jobs_count = int(
        (db.one(f"SELECT COUNT(*) AS n FROM jobs j WHERE {stuck_where}", stuck_params) or {}).get("n") or 0
    )
    episode_errors_count = int(
        (
            db.one(
                "SELECT COUNT(*) AS n FROM episodes "
                "WHERE (error IS NOT NULL AND error!='') "
                "OR (warning IS NOT NULL AND warning!='') "
                "OR (audio_align_error IS NOT NULL AND audio_align_error!='')"
            )
            or {}
        ).get("n")
        or 0
    )
    video_errors_count = int(
        (
            db.one(
                "SELECT COUNT(*) AS n FROM plan_videos "
                "WHERE status='failed' OR (error IS NOT NULL AND error!='')"
            )
            or {}
        ).get("n")
        or 0
    )

    q_state = getattr(runner_obj, "state", "idle") if runner_obj is not None else "idle"
    q_msg = redact_secrets(str(getattr(runner_obj, "message", "") or "")) if runner_obj is not None else ""
    blocked_id = getattr(runner_obj, "blocked_account_id", None) if runner_obj is not None else None
    blocked_name = getattr(runner_obj, "blocked_account_name", None) if runner_obj is not None else None
    workers_count = len(getattr(runner_obj, "workers", {}) or {}) if runner_obj is not None else 0

    critical_cnt = (
        (0 if db_ok else 1)
        + (1 if disk.get("critical_space") else 0)
        + (1 if (needs_browser and not browser_ok) else 0)
        + (1 if (q_state == "paused" and blocked_id) else 0)
        + len(active_bot_accts)
        + len(active_auth_accts)
        + (1 if stuck_jobs_count > 0 else 0)
    )
    warning_cnt = (
        (1 if (disk.get("low_space") and not disk.get("critical_space")) else 0)
        + (1 if (q_state == "paused" and not blocked_id) else 0)
        + (1 if len(active_limited_accts) > 0 else 0)
        + (1 if total_failed_images > 0 else 0)
        + (1 if (failed_jobs_count > 0 and stuck_jobs_count == 0) else 0)
        + (1 if episode_errors_count > 0 else 0)
        + (1 if video_errors_count > 0 else 0)
    )
    info_cnt = 1 if not latest_bkp else 0
    health_status = "critical" if critical_cnt > 0 else ("warning" if warning_cnt > 0 else "ok")

    return {
        "settings": settings,
        "channel": channel,
        "browser_exe": browser_exe,
        "browser_ok": browser_ok,
        "needs_browser": needs_browser,
        "db_ok": db_ok,
        "db_size": db_size,
        "latest_bkp": latest_bkp,
        "disk": disk,
        "lstats": lstats,
        "ffmpeg_ok": ffmpeg_ok,
        "uptime_sec": uptime_sec,
        "accounts": accounts,
        "enabled_accts": enabled_accts,
        "active_bot_accts": active_bot_accts,
        "active_auth_accts": active_auth_accts,
        "active_limited_accts": active_limited_accts,
        "total_failed_images": total_failed_images,
        "failed_jobs_count": failed_jobs_count,
        "stuck_jobs_count": stuck_jobs_count,
        "stuck_where": stuck_where,
        "stuck_params": stuck_params,
        "episode_errors_count": episode_errors_count,
        "video_errors_count": video_errors_count,
        "q_state": q_state,
        "q_msg": q_msg,
        "blocked_id": blocked_id,
        "blocked_name": blocked_name,
        "workers_count": workers_count,
        "critical_cnt": critical_cnt,
        "warning_cnt": warning_cnt,
        "info_cnt": info_cnt,
        "health_status": health_status,
    }


def build_health_payload(
    runner_obj: Any = None,
    started_at: float | None = None,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Build the /api/health payload using the exact same canonical counts as /api/debug/summary."""
    from . import db

    target_data_dir = Path(data_dir) if data_dir is not None else Path(DATA_DIR)
    core = _collect_core_metrics(runner_obj, started_at=started_at, data_dir=target_data_dir)
    dbg_dir = target_data_dir / "debug"
    dbg_count = sum(1 for _ in dbg_dir.glob("*.png")) if dbg_dir.exists() else 0
    accounts = core["accounts"]
    return {
        "ok": True,
        "status": core["health_status"],
        "db": {
            "ok": core["db_ok"],
            "path": str(db.DB_PATH),
            "size_bytes": core["db_size"],
            "latest_backup": core["latest_bkp"],
        },
        "browser": {
            "channel": core["channel"],
            "executable": core["browser_exe"],
            "ok": core["browser_ok"],
        },
        "accounts": {
            "total": len(accounts),
            "enabled": len(core["enabled_accts"]),
            "web_logged_in": sum(1 for a in accounts if a["kind"] == "web" and a.get("logged_in")),
            "limited": len(core["active_limited_accts"]),
            "auth_error": len(core["active_auth_accts"]),
            "bot_check": len(core["active_bot_accts"]),
        },
        "queue": {
            "state": core["q_state"],
            "workers": core["workers_count"],
            "blocked_account_id": core["blocked_id"],
            "blocked_account_name": core["blocked_name"],
        },
        "issues": {
            "critical": core["critical_cnt"],
            "warning": core["warning_cnt"],
            "total": core["critical_cnt"] + core["warning_cnt"],
            "failed_images": core["total_failed_images"],
            "failed_jobs": core["failed_jobs_count"],
            "stuck_jobs": core["stuck_jobs_count"],
            "episode_errors": core["episode_errors_count"],
            "video_errors": core["video_errors_count"],
        },
        "storage": core["disk"],
        "log": core["lstats"],
        "ffmpeg_ok": core["ffmpeg_ok"],
        "uptime_sec": core["uptime_sec"],
        "debug_screenshots": dbg_count,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def build_diagnostics_summary(runner_obj: Any = None, started_at: float | None = None) -> dict[str, Any]:
    """Build a structured, actionable diagnostic & bug-triage payload for the live UI."""
    from . import db
    from .providers import account_pool as pool

    core = _collect_core_metrics(runner_obj, started_at=started_at)
    channel = core["channel"]
    browser_exe = core["browser_exe"]
    browser_ok = core["browser_ok"]
    db_ok = core["db_ok"]
    db_size = core["db_size"]
    latest_bkp = core["latest_bkp"]
    disk = core["disk"]
    lstats = core["lstats"]
    ffmpeg_ok = core["ffmpeg_ok"]
    uptime_sec = core["uptime_sec"]
    accounts = core["accounts"]
    total_failed_images = core["total_failed_images"]
    failed_jobs_count = core["failed_jobs_count"]
    stuck_jobs_count = core["stuck_jobs_count"]
    episode_errors_count = core["episode_errors_count"]
    video_errors_count = core["video_errors_count"]
    q_state = core["q_state"]
    q_msg = core["q_msg"]
    blocked_id = core["blocked_id"]
    blocked_name = core["blocked_name"]

    problem_accounts: list[dict[str, Any]] = []
    for a in accounts:
        raw_status = str(a.get("status") or "ok")
        effective_status = "ok" if (raw_status == "limited" and not _is_actively_limited(a)) else raw_status
        last_err = redact_secrets(str(a.get("last_error") or "")).strip()
        fails = int(a.get("fail_count") or 0)
        if effective_status != "ok" or last_err or fails > 0:
            err_cat = classify_error(last_err or effective_status)
            problem_accounts.append(
                {
                    "id": a["id"],
                    "kind": a["kind"],
                    "name": a["name"],
                    "email": a.get("email") or "",
                    "enabled": int(a.get("enabled") or 0),
                    "logged_in": int(a.get("logged_in") or 0),
                    "status": effective_status,
                    "health_score": pool.account_health_score(a),
                    "fail_count": fails,
                    "cooldown_until": a.get("cooldown_until") if effective_status == "limited" else None,
                    "last_error": last_err,
                    "error_category": err_cat,
                }
            )

    failed_images_raw = db.q(
        "SELECT i.id, i.plan_id, i.idx, i.status, i.error, i.qa_score, i.qa_notes, i.version, "
        "i.updated_at, i.account_id, "
        "p.episode_id, p.number AS plan_number, "
        "e.name AS episode_name, e.project_id, "
        "pr.name AS project_name, "
        "a.name AS account_name "
        "FROM images i "
        "JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "LEFT JOIN projects pr ON pr.id=e.project_id "
        "LEFT JOIN accounts a ON a.id=i.account_id "
        "WHERE i.status='failed' OR (i.error IS NOT NULL AND i.error!='') "
        "ORDER BY CASE WHEN i.status='failed' THEN 0 ELSE 1 END, i.id DESC LIMIT 50"
    )
    failed_images: list[dict[str, Any]] = []
    for im in failed_images_raw:
        clean_err = redact_secrets(str(im.get("error") or "")).strip()
        failed_images.append(
            {
                "id": im["id"],
                "plan_id": im["plan_id"],
                "episode_id": im["episode_id"],
                "episode_name": im.get("episode_name") or f"اپیزود #{im['episode_id']}",
                "project_id": im.get("project_id") or 1,
                "project_name": im.get("project_name") or "",
                "plan_number": im["plan_number"],
                "idx": im["idx"],
                "status": im["status"],
                "version": im.get("version") or 1,
                "error": clean_err or "خطای نامشخص در تولید تصویر",
                "qa_score": im.get("qa_score"),
                "qa_notes": redact_secrets(str(im.get("qa_notes") or "")),
                "account_name": im.get("account_name") or "",
                "updated_at": im.get("updated_at") or "",
                "error_category": classify_error(clean_err),
            }
        )

    episode_issues_raw = db.q(
        "SELECT e.id, e.project_id, e.name, e.status, e.workflow_stage, "
        "e.error, e.warning, e.audio_align_status, e.audio_align_error, "
        "pr.name AS project_name "
        "FROM episodes e "
        "LEFT JOIN projects pr ON pr.id=e.project_id "
        "WHERE (e.error IS NOT NULL AND e.error!='') "
        "OR (e.warning IS NOT NULL AND e.warning!='') "
        "OR (e.audio_align_error IS NOT NULL AND e.audio_align_error!='') "
        "ORDER BY e.id DESC LIMIT 30"
    )
    episode_issues: list[dict[str, Any]] = []
    for ep in episode_issues_raw:
        episode_issues.append(
            {
                "id": ep["id"],
                "project_id": ep.get("project_id") or 1,
                "project_name": ep.get("project_name") or "",
                "name": ep["name"],
                "status": ep["status"],
                "workflow_stage": ep.get("workflow_stage") or "",
                "error": redact_secrets(str(ep.get("error") or "")),
                "warning": redact_secrets(str(ep.get("warning") or "")),
                "audio_align_status": ep.get("audio_align_status") or "",
                "audio_align_error": redact_secrets(str(ep.get("audio_align_error") or "")),
            }
        )

    stuck_where = core["stuck_where"]
    stuck_params = core["stuck_params"]
    failed_jobs_raw = db.q(
        "SELECT j.id, j.image_id, j.state, j.attempts, j.priority, j.run_after, j.created_at, j.error, "
        "p.number AS plan_number, p.episode_id, e.name AS episode_name "
        "FROM jobs j "
        "LEFT JOIN images i ON i.id=j.image_id "
        "LEFT JOIN plans p ON p.id=i.plan_id "
        "LEFT JOIN episodes e ON e.id=p.episode_id "
        f"WHERE j.state='failed' OR {stuck_where} "
        "ORDER BY CASE WHEN j.state='running' THEN 0 ELSE 1 END, j.id DESC LIMIT 30",
        stuck_params,
    )
    failed_jobs: list[dict[str, Any]] = []
    for jb in failed_jobs_raw:
        failed_jobs.append(
            {
                "id": jb["id"],
                "image_id": jb["image_id"],
                "state": jb["state"],
                "attempts": jb["attempts"],
                "episode_id": jb.get("episode_id"),
                "episode_name": jb.get("episode_name") or "",
                "plan_number": jb.get("plan_number"),
                "created_at": jb.get("created_at") or "",
                "error": redact_secrets(str(jb.get("error") or "")),
            }
        )

    video_errors_raw = db.q(
        "SELECT v.id, v.plan_id, v.provider_name, v.status, v.error, v.updated_at, "
        "p.number AS plan_number, p.episode_id, e.name AS episode_name "
        "FROM plan_videos v "
        "JOIN plans p ON p.id=v.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "WHERE v.status='failed' OR (v.error IS NOT NULL AND v.error!='') "
        "ORDER BY v.id DESC LIMIT 20"
    )
    video_errors = [
        {
            "id": v["id"],
            "plan_id": v["plan_id"],
            "episode_id": v["episode_id"],
            "episode_name": v.get("episode_name") or "",
            "plan_number": v["plan_number"],
            "provider_name": v.get("provider_name") or "",
            "status": v["status"],
            "error": redact_secrets(str(v.get("error") or "")),
            "updated_at": v.get("updated_at") or "",
        }
        for v in video_errors_raw
    ]

    # Build smart, prioritized diagnostic triage cards (1-to-1 with _collect_core_metrics counts)
    diagnostics: list[dict[str, Any]] = []

    if not db_ok:
        diagnostics.append(
            {
                "id": "db_missing",
                "severity": "critical",
                "category": "db",
                "title": "فایل دیتابیس یافت نشد",
                "detail": f"مسیر {DB_PATH} در دسترس نیست.",
                "action": "backup_now",
                "action_label": "بررسی / بکاپ",
            }
        )

    if disk.get("critical_space") or disk.get("low_space"):
        diagnostics.append(
            {
                "id": "disk_space",
                "severity": "critical" if disk.get("critical_space") else "warning",
                "category": "storage",
                "title": "فضای دیسک در حال پر شدن است",
                "detail": f"تنها {disk['free_gb']} گیگابایت فضای آزاد باقی مانده است ({disk['used_pct']}% پر).",
                "action": "clear_screenshots",
                "action_label": "پاکسازی اسکرین‌شات‌های دیباگ",
            }
        )

    if core["needs_browser"] and not browser_ok:
        diagnostics.append(
            {
                "id": "browser_missing",
                "severity": "critical",
                "category": "browser",
                "title": f"مرورگر وب ({channel}) پیدا نشد",
                "detail": "برای تولید تصویر با حالت وب، Chrome یا Edge باید روی سیستم نصب باشد.",
                "action": None,
                "action_label": "",
            }
        )

    if q_state == "paused":
        diagnostics.append(
            {
                "id": "queue_paused",
                "severity": "critical" if blocked_id else "warning",
                "category": "queue",
                "title": "صف تولید تصویر متوقف شده است",
                "detail": q_msg or "صف در وضعیت مکث قرار دارد.",
                "action": "login_account" if blocked_id else "resume_queue",
                "action_label": f"باز کردن مرورگر ({blocked_name or 'اکانت'})" if blocked_id else "ادامه صف",
                "target_id": blocked_id,
            }
        )

    # Only enabled accounts emit active critical/warning diagnostics
    bot_accts = [a for a in problem_accounts if a["enabled"] and a["status"] == "bot_check"]
    auth_accts = [a for a in problem_accounts if a["enabled"] and a["status"] == "auth_error"]
    limited_accts = [a for a in problem_accounts if a["enabled"] and a["status"] == "limited"]

    for a in bot_accts:
        diagnostics.append(
            {
                "id": f"acct_bot_{a['id']}",
                "severity": "critical",
                "category": "account",
                "title": f"تایید امنیتی (CAPTCHA) برای اکانت «{a['name']}»",
                "detail": a["last_error"] or "اکانت به بررسی انسانی نیاز دارد تا دوباره وارد صف شود.",
                "action": "login_account" if a["kind"] == "web" else "reset_account",
                "action_label": "باز کردن مرورگر" if a["kind"] == "web" else "ریست وضعیت",
                "target_id": a["id"],
            }
        )

    for a in auth_accts:
        diagnostics.append(
            {
                "id": f"acct_auth_{a['id']}",
                "severity": "critical",
                "category": "account",
                "title": f"خطای ورود / احراز هویت در «{a['name']}»",
                "detail": a["last_error"] or "نشست اکانت منقضی شده یا کلید API معتبر نیست.",
                "action": "login_account" if a["kind"] == "web" else "test_account",
                "action_label": "ورود مجدد" if a["kind"] == "web" else "تست اتصال",
                "target_id": a["id"],
            }
        )

    if limited_accts:
        names = "، ".join(a["name"] for a in limited_accts[:4])
        diagnostics.append(
            {
                "id": "accts_limited",
                "severity": "warning",
                "category": "account",
                "title": f"{len(limited_accts)} اکانت در محدودیت موقت است",
                "detail": f"اکانت‌ها: {names}. می‌توانید پس از پایان زمان یا به صورت دستی وضعیت را ریست کنید.",
                "action": "reset_account" if len(limited_accts) == 1 else None,
                "action_label": "رفع محدودیت" if len(limited_accts) == 1 else "",
                "target_id": limited_accts[0]["id"] if len(limited_accts) == 1 else None,
                "count": len(limited_accts),
            }
        )

    if total_failed_images > 0:
        reason_counts: dict[str, int] = {}
        for im in failed_images:
            if im["status"] == "failed":
                lbl = im["error_category"]["label"]
                reason_counts[lbl] = reason_counts.get(lbl, 0) + 1
        top_reason = max(reason_counts.items(), key=lambda kv: kv[1])[0] if reason_counts else "خطای اجرا"
        diagnostics.append(
            {
                "id": "failed_images",
                "severity": "warning",
                "category": "images",
                "title": f"{total_failed_images} تصویر با خطا مواجه شده است",
                "detail": f"شایع‌ترین علت: {top_reason}. می‌توانید همه را با یک کلیک دوباره در صف بگذارید.",
                "action": "retry_all_failed",
                "action_label": f"تلاش مجدد همه ({total_failed_images})",
                "count": total_failed_images,
            }
        )

    if failed_jobs_count > 0 or stuck_jobs_count > 0:
        parts = []
        if failed_jobs_count:
            parts.append(f"{failed_jobs_count} جاب ناموفق")
        if stuck_jobs_count:
            parts.append(f"{stuck_jobs_count} جاب گیرکرده")
        diagnostics.append(
            {
                "id": "dead_jobs",
                "severity": "warning" if stuck_jobs_count == 0 else "critical",
                "category": "jobs",
                "title": "جاب‌های ناموفق یا گیرکرده در صف",
                "detail": " و ".join(parts) + " شناسایی شد. با پاکسازی، صف تمیز و جاب‌های گیرکرده بازیابی می‌شوند.",
                "action": "clear_failed_jobs",
                "action_label": "پاکسازی و بازیابی صف",
                "count": failed_jobs_count + stuck_jobs_count,
            }
        )

    if episode_errors_count > 0:
        diagnostics.append(
            {
                "id": "episode_issues",
                "severity": "warning",
                "category": "episode",
                "title": f"{episode_errors_count} اپیزود دارای خطا یا هشدار ثبت‌شده است",
                "detail": "جزئیات خطای دکوپاژ، همگام‌سازی صدا یا هشدار اپیزودها در بخش پایین نمایش داده شده است.",
                "action": None,
                "action_label": "",
                "count": episode_errors_count,
            }
        )

    if video_errors_count > 0:
        diagnostics.append(
            {
                "id": "video_errors",
                "severity": "warning",
                "category": "video",
                "title": f"{video_errors_count} خطا در تولید ویدیو ثبت شده است",
                "detail": (video_errors[0]["error"] if video_errors else "") or "تولید برخی ویدیوهای مرحله ۵ ناموفق بوده است.",
                "action": None,
                "action_label": "",
                "count": video_errors_count,
            }
        )

    if not latest_bkp:
        diagnostics.append(
            {
                "id": "no_backup",
                "severity": "info",
                "category": "db",
                "title": "هنوز بکاپی از دیتابیس گرفته نشده است",
                "detail": "برای جلوگیری از از دست رفتن پروژه‌ها و پلان‌ها، یک بکاپ فوری بگیرید.",
                "action": "backup_now",
                "action_label": "بکاپ فوری دیتابیس",
            }
        )

    critical_cnt = core["critical_cnt"]
    warning_cnt = core["warning_cnt"]
    info_cnt = core["info_cnt"]
    health_status = core["health_status"]

    # Compact, secret-free bug report ready for clipboard copy
    compact_lines = [
        f"Anim Studio Bug Report ({datetime.now().isoformat(timespec='seconds')})",
        f"Status: {health_status.upper()} | Critical: {critical_cnt} | Warnings: {warning_cnt}",
        f"OS: {platform.system()} {platform.release()} | Python: {sys.version.split()[0]} | Browser({channel}): {'OK' if browser_ok else 'MISSING'} | FFmpeg: {'OK' if ffmpeg_ok else 'MISSING'}",
        f"Disk Free: {disk['free_gb']} GB / {disk['total_gb']} GB | DB: {round(db_size / 1024)} KB | Queue: {q_state}",
        f"Accounts: {len(accounts)} total | Problematic: {len(problem_accounts)} | Failed Images: {total_failed_images} | Dead/Stuck Jobs: {failed_jobs_count + stuck_jobs_count}",
    ]
    if diagnostics:
        compact_lines.append("\nActive Diagnostics:")
        for d in diagnostics[:10]:
            compact_lines.append(f"- [{d['severity'].upper()}] {d['title']}: {d['detail']}")
    if failed_images:
        compact_lines.append("\nRecent Failed Images:")
        for im in failed_images[:8]:
            compact_lines.append(
                f"- img#{im['id']} ({im['episode_name']} P{im['plan_number']}.{im['idx']}): {im['error'][:160]}"
            )
    recent_errs = read_log_entries(limit=10, level="errors_warnings")
    if recent_errs:
        compact_lines.append("\nRecent Log Errors/Warnings:")
        for le in recent_errs:
            compact_lines.append(f"- {le['raw'][:200]}")

    return {
        "health_status": health_status,
        "issue_counts": {
            "critical": critical_cnt,
            "warning": warning_cnt,
            "info": info_cnt,
            "total": critical_cnt + warning_cnt,
            "failed_images": total_failed_images,
            "failed_jobs": failed_jobs_count,
            "stuck_jobs": stuck_jobs_count,
            "problem_accounts": len(problem_accounts),
            "episode_errors": episode_errors_count,
            "video_errors": video_errors_count,
        },
        "diagnostics": diagnostics,
        "failed_images": failed_images,
        "problem_accounts": problem_accounts,
        "episode_issues": episode_issues,
        "failed_jobs": failed_jobs,
        "video_errors": video_errors,
        "system": {
            "db_ok": db_ok,
            "db_size_bytes": db_size,
            "latest_backup": latest_bkp,
            "log": lstats,
            "storage": disk,
            "ffmpeg_ok": ffmpeg_ok,
            "browser_ok": browser_ok,
            "browser_channel": channel,
            "browser_executable": browser_exe,
            "python_version": sys.version.split()[0],
            "os": f"{platform.system()} {platform.release()}",
            "uptime_sec": uptime_sec,
        },
        "compact_report": redact_secrets("\n".join(compact_lines)),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def build_diagnostic_report(include_log_tail: int = 500) -> str:
    """Build a secret-free diagnostic report covering past DB errors + recent file logs."""
    from . import db

    lines: list[str] = []
    lines.append(f"=== ANIM STUDIO DIAGNOSTIC REPORT ({datetime.now().isoformat(timespec='seconds')}) ===")
    lines.append(f"OS: {platform.platform()} | Python: {sys.version.split()[0]}")
    try:
        settings_raw = db.get_settings()
        channel = str(settings_raw.get("web_browser_channel", "chrome") or "chrome")
        lines.append(f"Browser({channel}): {_cached_browser_executable(channel) or 'NOT_FOUND'}")
    except Exception:
        pass
    disk = storage_stats(DATA_DIR)
    lines.append(f"Disk: {disk['free_gb']} GB free / {disk['total_gb']} GB total ({disk['used_pct']}% used) | FFmpeg: {'OK' if _cached_ffmpeg_ok() else 'MISSING'}")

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
    return redact_secrets("\n".join(lines) + "\n")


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
