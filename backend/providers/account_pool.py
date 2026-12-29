"""Multi-account pool: picks the active account, switches on rate limit / auth errors."""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import db
from .base import ChatGPTProvider


def kind_for(provider: str) -> str | None:
    return {"api": "api", "web": "web", "gemini": "gemini"}.get(provider)


def list_accounts(kind: str | None = None) -> list[dict]:
    if kind:
        return db.q("SELECT * FROM accounts WHERE kind=? ORDER BY priority, id", (kind,))
    return db.q("SELECT * FROM accounts ORDER BY kind, priority, id")


def _available(a: dict) -> bool:
    if not a["enabled"] or a["status"] in ("auth_error", "bot_check"):
        return False
    if a.get("kind") == "web":
        try:
            from .web_provider import is_watching_login

            if is_watching_login(a["id"]):
                return False
        except Exception:
            pass
    cu = a.get("cooldown_until")
    return not cu or datetime.fromisoformat(cu) <= datetime.now()


def account_health_score(a: dict) -> float:
    """Compute a 0..100 health score using Laplace smoothing, streak, and active cooldown."""
    done = int(a.get("images_done") or 0)
    fails = int(a.get("fail_count") or 0)
    streak = int(a.get("success_streak") or 0)
    # Laplace smoothing prevents brand-new accounts from dropping 100 -> 0 after one transient error
    base = ((done + 2.0) / (done + fails + 2.0)) * 100.0
    bonus = min(8.0, streak * 1.0) if fails > 0 else 0.0
    st = str(a.get("status") or "ok")
    cu = a.get("cooldown_until")
    active_limit = False
    if st == "limited":
        if cu:
            try:
                active_limit = datetime.fromisoformat(cu) > datetime.now()
            except Exception:
                active_limit = False
        else:
            active_limit = False
    penalty = 15.0 if active_limit else 50.0 if st in ("auth_error", "bot_check") else 0.0
    return round(max(0.0, min(100.0, base + bonus - penalty)), 1)


def pick(provider: str, prefer_id: int | None = None, exclude: set[int] | None = None,
         only: int | None = None, allowed: set[int] | None = None) -> dict | None:
    """Active (prefer) account if available, else next available by logged-in, priority, health & LRU."""
    kind = kind_for(provider)
    if not kind:
        return None
    excl = exclude or set()
    accts = [
        a for a in list_accounts(kind)
        if _available(a)
        and a["id"] not in excl
        and (only is None or a["id"] == only)
        and (not allowed or a["id"] in allowed)
    ]
    if not accts:
        return None
    if prefer_id:
        has_logged_in = any(a.get("logged_in") for a in accts)
        for a in accts:
            if a["id"] == prefer_id and (kind != "web" or not has_logged_in or a.get("logged_in")):
                return a
    accts.sort(key=lambda a: (
        0 if (kind != "web" or a.get("logged_in")) else 1,
        a["priority"],
        -int(account_health_score(a) // 10),
        a.get("last_used") or "",
        a["id"],
    ))
    return accts[0]


def next_wake(provider: str, only: int | None = None, allowed: set[int] | None = None) -> datetime | None:
    """Earliest time an account comes back from cooldown (None = none will)."""
    times = [
        datetime.fromisoformat(a["cooldown_until"])
        for a in list_accounts(kind_for(provider) or "")
        if a["enabled"] and a["status"] not in ("auth_error", "bot_check") and a.get("cooldown_until")
        and (only is None or a["id"] == only)
        and (not allowed or a["id"] in allowed)
    ]
    return min(times) if times else None


import re

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _to_24h(hr: int, ap: str | None) -> int:
    if ap == "pm" and hr < 12:
        return hr + 12
    if ap == "am" and hr == 12:
        return 0
    return hr


def parse_retry_after_sec(text: str) -> int | None:
    """Extract wait duration in seconds from API/ChatGPT English or Persian rate-limit messages."""
    if not text:
        return None
    t = text.translate(_FA_DIGITS).lower()
    # Strip filename tokens (e.g. scene_10s.png, part_1h.jpg) so they never hijack cooldown parsing
    t_clean = re.sub(r"\b[\w.-]+\.(?:png|jpe?g|webp|gif)\b", " ", t)
    now_dt = datetime.now()
    # 1) Relative duration: e.g. "2 hours 15 minutes", "1h 30m", "45 minutes", "90 seconds", "۲ ساعت و ۱۵ دقیقه"
    h = re.search(r"(?<![a-z0-9_])(\d+)\s*(?:hours?|hrs?|h\b|ساعت)", t_clean)
    m = re.search(r"(?<![a-z0-9_])(\d+)\s*(?:minutes?|mins?|m\b|دقیقه)", t_clean)
    s = re.search(r"(?<![a-z0-9_])(\d+)\s*(?:seconds?|secs?|s\b|ثانیه)", t_clean)
    total = (int(h.group(1)) * 3600 if h else 0) + (int(m.group(1)) * 60 if m else 0) + (int(s.group(1)) if s else 0)
    if total > 0:
        return total
    # 2) Month + day + time: e.g. "try again dec 29, 1:49 pm", "try again dec 30, 9:06 am", "after dec 30 at 9:06 am"
    md = re.search(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*,?\s*(?:at\s+)?)(\d{1,2}):(\d{2})(?:\s*(am|pm))?",
        t_clean,
    )
    if md:
        mon = _MONTHS.get(md.group(1)[:4] if md.group(1).startswith("sept") else md.group(1)[:3])
        day = int(md.group(2))
        hr = _to_24h(int(md.group(3)), md.group(5))
        mn = int(md.group(4))
        if mon and 1 <= day <= 31 and 0 <= hr <= 23 and 0 <= mn <= 59:
            try:
                year = now_dt.year
                if now_dt.month == 12 and mon == 1:
                    year += 1
                target = datetime(year, mon, day, hr, mn, 0)
                if target > now_dt:
                    return max(60, min(7 * 86400, int((target - now_dt).total_seconds())))
            except ValueError:
                pass
    # 3) Tomorrow at HH:MM am/pm
    tmr = re.search(r"tomorrow(?:\s+at)?\s+(\d{1,2}):(\d{2})(?:\s*(am|pm))?", t_clean)
    if tmr:
        hr = _to_24h(int(tmr.group(1)), tmr.group(3))
        mn = int(tmr.group(2))
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            target = (now_dt + timedelta(days=1)).replace(hour=hr, minute=mn, second=0, microsecond=0)
            return max(60, min(7 * 86400, int((target - now_dt).total_seconds())))
    # 4) Time only: e.g. "after 3:45 PM", "at 14:30", "try again at 1:49 pm"
    tm = re.search(r"(?:after|at|until|try again(?:\s+at)?)\s+(\d{1,2}):(\d{2})(?:\s*(am|pm))?", t_clean)
    if tm:
        hr = _to_24h(int(tm.group(1)), tm.group(3))
        mn = int(tm.group(2))
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            target = now_dt.replace(hour=hr, minute=mn, second=0, microsecond=0)
            if target <= now_dt:
                target += timedelta(days=1)
            return max(60, int((target - now_dt).total_seconds()))
    return None



def record_account_image_done(acct_id: int) -> None:
    day = datetime.now().strftime("%Y-%m-%d")
    db.ex(
        "INSERT INTO account_daily_stats(account_id, day, images_count) VALUES(?,?,1) "
        "ON CONFLICT(account_id, day) DO UPDATE SET images_count=images_count+1",
        (acct_id, day),
    )


def account_usage_stats(a: dict) -> dict:
    aid = int(a["id"])
    today = datetime.now().strftime("%Y-%m-%d")
    daily_rows = db.q("SELECT day, images_count FROM account_daily_stats WHERE account_id=?", (aid,))
    today_map = {str(r["day"]): int(r["images_count"] or 0) for r in daily_rows}
    if today not in today_map:
        fb = db.one(
            "SELECT COUNT(*) AS n FROM images WHERE account_id=? AND status='done' AND substr(updated_at,1,10)=?",
            (aid, today),
        )
        fallback_today = int((fb or {}).get("n") or 0)
    else:
        fallback_today = 0
    today_images = today_map.get(today, fallback_today)
    active_counts = [int(r["images_count"] or 0) for r in daily_rows if int(r["images_count"] or 0) > 0]
    if today not in today_map and today_images > 0:
        active_counts.append(today_images)
    avg_daily = round(sum(active_counts) / len(active_counts), 1) if active_counts else 0.0
    avg_cycle = float(a.get("avg_cycle_images") or 0.0)
    cycle_samples = int(a.get("cycle_samples") or 0)
    if len(active_counts) >= 2:
        typical_capacity = max(1, round(avg_daily))
    elif cycle_samples > 0 and avg_cycle > 0:
        typical_capacity = max(1, round(avg_cycle))
    else:
        typical_capacity = max(15, today_images)
    fill_pct = 0 if today_images <= 0 else min(100, max(12, round((today_images / typical_capacity) * 100)))
    return {
        "today_images": today_images,
        "avg_daily_images": avg_daily,
        "avg_cycle_images": round(avg_cycle, 1),
        "typical_capacity": typical_capacity,
        "fill_pct": fill_pct,
    }


def mark_rate_limited(acct_id: int, minutes: int, err: str, retry_after_sec: int | None = None) -> datetime:
    row = db.one("SELECT session_images, avg_cycle_images, cycle_samples FROM accounts WHERE id=?", (acct_id,))
    if row:
        sess = int(row.get("session_images") or 0)
        if sess > 0:
            prev_avg = float(row.get("avg_cycle_images") or 0.0)
            prev_samples = int(row.get("cycle_samples") or 0)
            new_samples = prev_samples + 1
            new_avg = round(((prev_avg * prev_samples) + sess) / new_samples, 1)
            db.ex(
                "UPDATE accounts SET avg_cycle_images=?, cycle_samples=? WHERE id=?",
                (new_avg, new_samples, acct_id),
            )
    sec = retry_after_sec if (retry_after_sec and retry_after_sec > 0) else parse_retry_after_sec(err)
    delta = timedelta(seconds=sec) if sec else timedelta(minutes=minutes)
    until_dt = datetime.now() + delta
    db.ex("UPDATE accounts SET status='limited', limited_at=?, cooldown_until=?, last_error=? WHERE id=?",
          (db.now(), until_dt.isoformat(timespec="seconds"), err[:500], acct_id))
    return until_dt


def mark_auth_error(acct_id: int, err: str) -> None:
    db.ex("UPDATE accounts SET status='auth_error', logged_in=0, last_error=? WHERE id=?", (err[:500], acct_id))


def mark_bot_check(acct_id: int, err: str) -> None:
    db.ex("UPDATE accounts SET status='bot_check', last_error=? WHERE id=?", (err[:500], acct_id))


def mark_failure(acct_id: int, err: str = "") -> None:
    db.ex(
        "UPDATE accounts SET fail_count=COALESCE(fail_count,0)+1, success_streak=0, last_error=? WHERE id=?",
        ((err or "")[:500] or None, acct_id),
    )


def mark_test_ok(acct_id: int, email: str | None = None) -> None:
    """Record a healthy account connectivity check without clearing active rate-limit cooldowns
    or inflating success_streak."""
    db.ex(
        "UPDATE accounts SET logged_in=1, "
        "status=CASE WHEN status IN ('auth_error','bot_check') THEN 'ok' ELSE status END, "
        "last_error=CASE WHEN status IN ('auth_error','bot_check') THEN NULL ELSE last_error END "
        "WHERE id=?",
        (acct_id,),
    )
    clean_email = (email or "").strip()
    if clean_email:
        db.ex("UPDATE accounts SET email=? WHERE id=?", (clean_email, acct_id))


def mark_ok(acct_id: int, email: str | None = None, gen_sec: float | None = None) -> None:
    db.ex("UPDATE accounts SET session_images=0, limited_at=NULL WHERE id=? AND status='limited'", (acct_id,))
    db.ex(
        "UPDATE accounts SET status='ok', logged_in=1, cooldown_until=NULL, last_error=NULL, "
        "success_streak=COALESCE(success_streak,0)+1 WHERE id=?",
        (acct_id,),
    )
    if gen_sec is not None and gen_sec > 0:
        row = db.one("SELECT avg_gen_sec FROM accounts WHERE id=?", (acct_id,))
        prev = float((row or {}).get("avg_gen_sec") or 0.0)
        new_avg = gen_sec if prev <= 0 else (prev * 0.7) + (gen_sec * 0.3)
        db.ex("UPDATE accounts SET avg_gen_sec=? WHERE id=?", (round(new_avg, 2), acct_id))
    clean_email = (email or "").strip()
    if clean_email:
        db.ex("UPDATE accounts SET email=? WHERE id=?", (clean_email, acct_id))


def make_provider(provider: str, account: dict | None, settings: dict) -> ChatGPTProvider:
    if provider == "api":
        from .api_provider import OpenAIAPIProvider
        return OpenAIAPIProvider(account, settings)
    if provider == "gemini":
        from .gemini_provider import GeminiAPIProvider
        return GeminiAPIProvider(account, settings)
    if provider == "web":
        from .web_provider import WebProvider
        return WebProvider(account, settings)
    from .mock_provider import MockProvider
    return MockProvider(account, settings)
