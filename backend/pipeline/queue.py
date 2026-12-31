"""Generation queue: parallel workers (one per account), pause/resume, retries,
account leasing + failover and automatic resume after rate limits."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

from .. import db, skill_loader
from ..config import PLACEHOLDER
from ..providers import account_pool as pool
from ..providers.base import AuthError, BotCheckError, ChatGPTProvider, PolicyRefusalError, ProviderError, RateLimitError
from . import storage
from .prompt import build_image_prompt


_FA_NORM_MAP = str.maketrans({
    "ي": "ی",
    "ى": "ی",
    "ئ": "ی",
    "ك": "ک",
    "آ": "ا",
    "أ": "ا",
    "إ": "ا",
    "ة": "ه",
    "ۀ": "ه",
    "ؤ": "و",
    "\u200c": " ",
})
_FA_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")


def _normalize_match_text(text: str) -> str:
    from . import persian_nlp

    if not text:
        return ""
    cleaned = persian_nlp.normalize_persian(
        str(text),
        zwnj_mode="space",
        strip_diacritics=True,
        normalize_digits=True,
        fold_alef=True,
    ).lower()
    return re.sub(r"\s+", " ", cleaned).strip()


_FA_SUFFIX_OPT = r"(?:هایی|های|ها|ان|ین|ات|اش|ام|مان|تان|شان|مون|تون|شون|ی|ش|ا)?"
_KNOWN_FUSED_FA_PAIRS: tuple[tuple[str, str], ...] = (
    ("سیاهپوست", "سیاه پوست"),
    ("سرخپوست", "سرخ پوست"),
    ("عموسام", "عمو سام"),
    ("کاکاسیاه", "کاکا سیاه"),
    ("سفیدپوست", "سفید پوست"),
    ("امریکایی", "امریکای"),
)


def _norm_asset_key(item: dict) -> str:
    raw = (
        str(item.get("english_tag") or "").strip()
        or str(item.get("tag") or "").strip()
        or str(item.get("name") or "").strip()
    )
    norm = _normalize_match_text(raw.lstrip("@#"))
    return re.sub(r"[\s_\-]+", "", norm)


def _expand_fused_variants(norm_tok: str) -> list[str]:
    """Expand known bidirectional fused<->spaced Persian compounds (including inside multi-word tokens)."""
    variants = [norm_tok]
    for fused, spaced in _KNOWN_FUSED_FA_PAIRS:
        for cur in list(variants):
            if re.search(rf"(?<!\w){re.escape(fused)}(?!\w)", cur):
                cand = re.sub(rf"(?<!\w){re.escape(fused)}(?!\w)", spaced, cur)
                if cand not in variants:
                    variants.append(cand)
            if re.search(rf"(?<!\w){re.escape(spaced)}(?!\w)", cur):
                cand = re.sub(rf"(?<!\w){re.escape(spaced)}(?!\w)", fused, cur)
                if cand not in variants:
                    variants.append(cand)
    return variants


def _collect_asset_tokens(ch: dict) -> list[str]:
    """Collect deduplicated match tokens (tag, english_tag, name, digit-stripped name, aliases)."""
    raw_aliases = ch.get("aliases") or ""
    alias_list: list[str] = []
    if isinstance(raw_aliases, str) and raw_aliases.strip():
        alias_list = [a.strip().lstrip("@#") for a in re.split(r"[,،;؛|\n]+", raw_aliases) if a.strip()]
    elif isinstance(raw_aliases, list):
        alias_list = [str(a).strip().lstrip("@#") for a in raw_aliases if str(a).strip()]
    raw_name = (ch.get("name") or "").strip()
    stripped_name = re.sub(r"[\s_-]*[0-9۰-۹]+$", "", raw_name).strip()
    raw_tokens = [
        tok for tok in (
            (ch.get("tag") or "").strip().lstrip("@#"),
            (ch.get("english_tag") or "").strip().lstrip("@#"),
            raw_name,
            stripped_name if (stripped_name and stripped_name != raw_name) else "",
            *alias_list,
        )
        if tok
    ]
    tokens: list[str] = []
    seen_norm: set[str] = set()
    for tok in raw_tokens:
        nt = _normalize_match_text(tok)
        if nt and nt not in seen_norm:
            seen_norm.add(nt)
            tokens.append(tok)
    return tokens


def _resolve_explicit_mentions(
    tokens_per_item: list[list[str]],
    raw_text: str,
) -> tuple[dict[int, int], str]:
    """Resolve explicit `@mention` tags using word boundaries + longest-span-wins per `@` index.

    Returns `(explicit_hits_by_item_idx, masked_normalized_text)` where consumed `@mention` spans
    are replaced with spaces so multi-word tags like `@مردم سیاه‌پوست` or `@سیاهپوست بدون لباس`
    never leak shorter prefixes (`@مرد`, `@مردم`) or auto-trigger solo `سیاهپوست`.
    """
    norm_txt = _normalize_match_text(raw_text)
    if "@" not in norm_txt:
        return {}, norm_txt

    by_start: dict[int, list[tuple[int, int]]] = {}
    for idx, toks in enumerate(tokens_per_item):
        for tok in toks:
            nt = _normalize_match_text(tok)
            if not nt:
                continue
            for vt in _expand_fused_variants(nt):
                parts = [re.escape(p) for p in vt.split(" ") if p]
                if not parts:
                    continue
                core = r"[\s\u200c]*".join(parts)
                for m in re.finditer(rf"(?<!\w)@\s*{core}(?!\w)", norm_txt):
                    by_start.setdefault(m.start(), []).append((m.end(), idx))

    if not by_start:
        return {}, norm_txt

    hits: dict[int, int] = {}
    chars = list(norm_txt)
    for start, matches in by_start.items():
        max_end = max(end for end, _ in matches)
        winners = {idx for end, idx in matches if end == max_end}
        for idx in winners:
            hits[idx] = hits.get(idx, 0) + 1
        for pos in range(start, min(max_end, len(chars))):
            chars[pos] = " "
    masked = re.sub(r"\s+", " ", "".join(chars)).strip()
    return hits, masked


def _token_match_count(token: str, normalized_haystack: str) -> int:
    norm_tok = _normalize_match_text(token)
    if not norm_tok or not normalized_haystack:
        return 0
    variants = _expand_fused_variants(norm_tok)
    best = 0
    for vt in variants:
        parts = [re.escape(p) for p in vt.split(" ") if p]
        if not parts:
            continue
        core = r"[\s\u200c]*".join(parts)
        is_persian = any("\u0600" <= ch <= "\u06ff" for ch in vt)
        compact_len = len(vt.replace(" ", ""))
        # Bounded Persian plural/clitic/indefinite suffixes only on tokens >= 4 chars so 3-char
        # names (e.g. علی) never falsely match words like علیم or تعلیم.
        # For ASCII/English tokens >= 4 chars, allow simple plural (s/es).
        if is_persian and compact_len >= 4:
            suffix = _FA_SUFFIX_OPT
        elif not is_persian and compact_len >= 4:
            suffix = r"(?:es|s)?"
        else:
            suffix = ""
        cnt = len(re.findall(rf"(?<!\w){core}{suffix}(?!\w)", normalized_haystack))
        if cnt > best:
            best = cnt
    return best


def _token_matches_text(token: str, normalized_haystack: str) -> bool:
    return _token_match_count(token, normalized_haystack) > 0


class QueuePaused(Exception):
    pass


class NoAccount(Exception):
    pass


def _pool_name(prov_name: str) -> str:
    # Mock provider reuses API accounts (so failover can be tested offline).
    return "api" if prov_name == "mock" else prov_name


def _plan_match_text(pl: dict) -> str:
    """Visual-first text for character matching: use narration only when all visual fields are empty."""
    vis = " ".join(
        s for s in (
            str(pl.get("decoupage_text") or "").strip(),
            str(pl.get("frame_text") or "").strip(),
            str(pl.get("prompt_en") or "").strip(),
        )
        if s
    )
    return vis if vis else str(pl.get("narration") or "").strip()


def select_plan_characters(ep_chars: list[dict], plan: dict, all_plans: list[dict]) -> list[dict]:
    """Return episode/series/project characters that belong to `plan`.

    Uses canonical Persian normalization, bidirectional fused/spaced matching,
    bounded Persian plural/clitic/indefinite suffixes (on stems >= 4 chars), English
    plural matching, optional `aliases`, `auto_match` manual `@tag`-only mode with
    longest-span-wins `@mention` resolution, deduplicated tokens (preventing alias
    inflation), and visual-first matching (falling back to narration only when visual
    fields are empty). The `not mentioned_anywhere` fallback applies ONLY to
    episode-scoped assets so series/project libraries never flood unrelated shots.
    Caps extra refs to top 4.
    """
    valid = [ch for ch in ep_chars if (ch.get("path") or "").strip() and Path(ch["path"]).is_file()]
    if not valid:
        return []
    raw_vis = _plan_match_text(plan)
    raw_all_vis = " ".join(_plan_match_text(pl) for pl in (all_plans or [plan]))

    tokens_per_item = [_collect_asset_tokens(ch) for ch in valid]
    explicit_hits_map, masked_vis_norm = _resolve_explicit_mentions(tokens_per_item, raw_vis)
    all_explicit_map, all_masked_norm = _resolve_explicit_mentions(tokens_per_item, raw_all_vis)

    scored_chosen: list[tuple[int, int, int, dict]] = []
    for order_idx, (ch, tokens) in enumerate(zip(valid, tokens_per_item)):
        auto_match = bool(int(ch.get("auto_match", 1) if ch.get("auto_match") is not None else 1))
        scope = str(ch.get("scope") or "episode").strip().lower()
        is_ep_scope = scope in ("", "episode")
        scope_rank = 0 if is_ep_scope else (1 if scope == "series" else 2)
        exp_hits = explicit_hits_map.get(order_idx, 0)

        if not auto_match:
            # Manual @tag-only mode: match ONLY when explicitly @mentioned in visual text
            if exp_hits > 0:
                scored_chosen.append((scope_rank, -exp_hits, order_idx, ch))
            continue

        # Take max single-token match count (avoids alias inflation when کریستف کلمب matches 3 tokens)
        auto_hits = max((_token_match_count(tok, masked_vis_norm) for tok in tokens), default=0)
        plan_hits = exp_hits + auto_hits
        mentioned_anywhere = (
            plan_hits > 0
            or all_explicit_map.get(order_idx, 0) > 0
            or any(_token_matches_text(tok, all_masked_norm) for tok in tokens)
        )
        if plan_hits > 0 or (is_ep_scope and not mentioned_anywhere):
            scored_chosen.append((scope_rank, -plan_hits, order_idx, ch))
    scored_chosen.sort(key=lambda t: (t[0], t[1], t[2]))
    chosen = [item[3] for item in scored_chosen[:4]]
    # Preserve original input order for deterministic downstream prompt notes
    order_map = {id(c): idx for idx, c in enumerate(valid)}
    chosen.sort(key=lambda c: order_map.get(id(c), 0))
    return chosen


class QueueRunner:
    def __init__(self):
        self.state = "idle"          # idle | running | paused | waiting
        self.message = ""
        self.wake_at: str | None = None
        self.blocked_account_id: int | None = None
        self.blocked_account_name: str | None = None
        self.workers: dict[int, dict] = {}      # worker idx -> current job info
        self._busy: set[int] = set()            # leased account ids
        self._resume = asyncio.Event()
        self._resume.set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._worker_tasks: dict[int, asyncio.Task] = {}
        self._providers: dict[tuple, ChatGPTProvider] = {}
        self._worker_account_last_used: dict[int, float] = {}
        self._idle_reap_sec: float = 300.0
        self._inflight_qa: dict[int, set[asyncio.Task]] = {}
        self._consec_errors: dict[int, int] = {}
        self.log: list[str] = []

    def recover_stale_jobs(self) -> int:
        """Reset orphaned 'running' jobs/images and stuck episodes left behind by an unclean restart."""
        affected: list[tuple[int, int]] = []
        recovered_eps = 0
        with db._lock:
            rows = db.q(
                "SELECT DISTINCT p.id AS plan_id, p.episode_id "
                "FROM jobs j JOIN images i ON i.id=j.image_id JOIN plans p ON p.id=i.plan_id "
                "WHERE j.state='running' OR i.status='running'"
            )
            if not rows:
                n_img = db.q(
                    "SELECT DISTINCT p.id AS plan_id, p.episode_id "
                    "FROM images i JOIN plans p ON p.id=i.plan_id WHERE i.status='running'"
                )
                rows = n_img
            n_jobs = db.ex("UPDATE jobs SET state='queued', run_after=NULL WHERE state='running'")
            db.ex("UPDATE images SET status='pending' WHERE status='running'")
            affected = [(int(r["plan_id"]), int(r["episode_id"])) for r in rows]

            stuck_eps = db.q(
                "SELECT e.id, e.status, "
                "(SELECT COUNT(*) FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=e.id) AS img_count "
                "FROM episodes e "
                "WHERE e.status='decoupaging' "
                "   OR (e.status IN ('running', 'failed') AND NOT EXISTS ("
                "       SELECT 1 FROM images i JOIN plans p ON p.id=i.plan_id WHERE p.episode_id=e.id"
                "   ))"
            )
            for se in stuck_eps:
                img_count = int(se.get("img_count") or 0)
                new_status = "draft" if img_count == 0 else "stopped"
                db.ex("UPDATE episodes SET status=? WHERE id=?", (new_status, int(se["id"])))
                recovered_eps += 1
        for pid, eid in affected:
            try:
                refresh_status(pid, eid, runner_inst=self)
            except Exception:
                pass
        if affected or n_jobs or recovered_eps:
            self._log(
                f"بازیابی خودکار کارهای ناتمام پس از ریستارت ({len(affected)} پلان، {recovered_eps} قسمت)."
            )
        return len(affected) + recovered_eps

    def active_job_ids(self) -> set[int]:
        out: set[int] = set()
        for w in self.workers.values():
            if isinstance(w, dict) and w.get("job_id") is not None:
                try:
                    out.add(int(w["job_id"]))
                except Exception:
                    pass
        return out

    def recover_orphaned_running_jobs(self) -> int:
        """Recover state='running' jobs that are NOT owned by any currently active worker."""
        active_ids = sorted(self.active_job_ids())
        if not active_ids and len(self.workers) > 0:
            # Workers are active without job_id metadata (e.g. legacy mock); avoid touching running jobs.
            return 0
        affected_plans: set[tuple[int, int]] = set()
        recovered_count = 0
        with db._lock:
            if active_ids:
                ph = ",".join("?" for _ in active_ids)
                stuck_jobs = db.q(
                    f"SELECT j.id, j.image_id, i.plan_id, p.episode_id, i.status AS img_status "
                    f"FROM jobs j LEFT JOIN images i ON i.id=j.image_id LEFT JOIN plans p ON p.id=i.plan_id "
                    f"WHERE j.state='running' AND j.id NOT IN ({ph})",
                    tuple(active_ids),
                )
            else:
                stuck_jobs = db.q(
                    "SELECT j.id, j.image_id, i.plan_id, p.episode_id, i.status AS img_status "
                    "FROM jobs j LEFT JOIN images i ON i.id=j.image_id LEFT JOIN plans p ON p.id=i.plan_id "
                    "WHERE j.state='running'"
                )
            for sj in stuck_jobs:
                db.ex("UPDATE jobs SET state='queued', run_after=NULL WHERE id=?", (int(sj["id"]),))
                if sj.get("image_id") is not None and sj.get("img_status") in ("running", "failed"):
                    db.ex(
                        "UPDATE images SET status='pending', error=NULL, updated_at=? WHERE id=?",
                        (db.now(), int(sj["image_id"])),
                    )
                if sj.get("plan_id") is not None and sj.get("episode_id") is not None:
                    affected_plans.add((int(sj["plan_id"]), int(sj["episode_id"])))
                recovered_count += 1
        for pid, eid in affected_plans:
            try:
                refresh_status(pid, eid, runner_inst=self)
            except Exception:
                pass
        if recovered_count > 0:
            self._log(f"بازیابی {recovered_count} جاب گیرکرده در صف.")
        return recovered_count

    def has_inflight_qa(self, episode_id: int) -> bool:
        tasks = self._inflight_qa.get(int(episode_id))
        if not tasks:
            return False
        alive = {t for t in tasks if not t.done()}
        if alive:
            self._inflight_qa[int(episode_id)] = alive
            return True
        self._inflight_qa.pop(int(episode_id), None)
        return False

    # ---- control -----------------------------------------------------------
    def start(self):
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._supervisor())

    def kick(self):
        self._wake.set()

    def pause(self, msg: str = "متوقف شده توسط کاربر"):
        self._resume.clear()
        self.state, self.message, self.wake_at = "paused", msg, None
        self._log(msg)

    def resume(self):
        self.message = ""
        self.wake_at = None
        self.blocked_account_id = None
        self.blocked_account_name = None
        self.state = "running"
        self._resume.set()
        self.kick()

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def current(self) -> dict | None:
        return next(iter(self.workers.values()), None)

    def _log(self, m: str):
        clean_m = str(m or "")
        try:
            from .. import diag_log

            clean_m = diag_log.redact_secrets(clean_m)
            lvl = diag_log.infer_log_level(clean_m)
            diag_log.append_log(clean_m, level=lvl, source="queue")
        except Exception:
            pass
        ts_line = f"{datetime.now():%H:%M:%S} {clean_m}"
        self.log.append(ts_line)
        self.log = self.log[-200:]

    def is_account_busy(self, account_id: int) -> bool:
        return account_id in self._busy

    async def reset_provider(self, account_id: int):
        for key, p in list(self._providers.items()):
            if key[1] == account_id:
                try:
                    await p.close()
                except Exception:
                    pass
                self._providers.pop(key, None)

    async def reset_providers(self):
        for p in list(self._providers.values()):
            try:
                await p.close()
            except Exception:
                pass
        self._providers.clear()

    def desired_workers(self) -> int:
        s = db.get_settings()
        n = int(s.get("parallel_workers") or 0)
        if n <= 0:
            if not s.get("auto_switch_account", True):
                return 1
            active_providers = {_pool_name(s["provider"])}
            for p in db.list_projects():
                if p.get("image_provider"):
                    active_providers.add(_pool_name(p["image_provider"]))
            accts = [
                a for a in pool.list_accounts()
                if a["kind"] in active_providers
                and pool._available(a)
                and (a["kind"] != "web" or a.get("logged_in"))
            ]
            n = len(accts)
        return max(1, n)

    def clear_log(self):
        self.log.clear()

    def status(self) -> dict:
        counts = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM jobs GROUP BY state")}
        return {"state": self.state, "message": self.message, "wake_at": self.wake_at,
                "blocked_account_id": self.blocked_account_id, "blocked_account_name": self.blocked_account_name,
                "current": self.current, "workers": list(self.workers.values()),
                "parallel": self.desired_workers(), "busy_accounts": sorted(self._busy),
                "counts": counts, "log": self.log[-100:]}

    # ---- failover core -----------------------------------------------------
    async def _wait_for_cooldown(self, pname: str, kind: str, settings: dict, only: int | None = None,
                                 allowed: set[int] | None = None):
        wake = pool.next_wake(pname, only=only, allowed=allowed)
        if wake is None:
            raise NoAccount("هیچ اکانت فعالی برای این حالت یا پروژه وجود ندارد. از تنظیمات اکانت اضافه یا فعال کنید.")
        if not settings.get("auto_resume_after_limit", True):
            self.pause(f"همه اکانت‌ها به محدودیت خورده‌اند (رفع محدودیت: {wake:%H:%M}).")
            raise QueuePaused()
        self.state = "waiting"
        self.wake_at = wake.isoformat(timespec="seconds")
        msg = f"همه اکانت‌ها به محدودیت خورده‌اند؛ ادامه خودکار ساعت {wake:%H:%M}"
        if self.message != msg:
            self.message = msg
            self._log(msg)
        while datetime.now() < wake:
            if self.paused:
                self.wake_at = None
                raise QueuePaused()
            # User manually enabled/reset an account -> continue immediately.
            if pool.pick(pname, only=only, allowed=allowed):
                break
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=min(5, max(0.2, (wake - datetime.now()).total_seconds())))
                self._wake.clear()
            except asyncio.TimeoutError:
                pass
        if self.state == "waiting":
            self.state, self.message, self.wake_at = "running", "", None
            self._log("تایم محدودیت تمام شد؛ ادامه خودکار صف...")

    async def run_with_failover(self, op: Callable[[ChatGPTProvider], Awaitable], lease: bool = True,
                                on_account: Callable[[dict | None], None] | None = None,
                                allowed: set[int] | None = None,
                                settings_override: dict | None = None,
                                provider_override: str | None = None,
                                prefer_override: int | None = None):
        """Run op on an available account. With lease=True the account is reserved
        for this call so parallel workers never share one ChatGPT/Gemini account."""
        tried_failed_accounts: set[int] = set()
        while True:
            settings = db.get_settings()
            if settings_override:
                settings.update(settings_override)
            prov_name = (provider_override or settings["provider"])
            pname = _pool_name(prov_name)
            kind = pool.kind_for(pname) or "api"
            if self.paused:
                raise QueuePaused()
            prefer = settings.get(f"active_account_{kind}")
            if allowed and prefer not in allowed:
                prefer = None
            if prefer_override is not None and (not allowed or int(prefer_override) in allowed):
                prefer = int(prefer_override)
            only = None if settings.get("auto_switch_account", True) else prefer
            effective_lease = True if (lease or prov_name == "web") else False
            acct = None
            if prov_name == "mock" and not pool.list_accounts("api"):
                acct = None
            else:
                base_exclude = self._busy if effective_lease else set()
                exclude = base_exclude | tried_failed_accounts
                acct = pool.pick(pname, prefer, exclude=exclude, only=only, allowed=allowed)
                if acct is None:
                    if tried_failed_accounts and pool.pick(pname, prefer, exclude=base_exclude, only=only, allowed=allowed) is None:
                        raise ProviderError("همه اکانت‌های در دسترس پس از خطا بررسی شدند؛ تلاش بعدی در صف انجام می‌شود.")
                    if pool.pick(pname, prefer, only=only, allowed=allowed):   # free accounts exist but busy
                        await asyncio.sleep(1)
                        continue
                    await self._wait_for_cooldown(pname, kind, settings, only=only, allowed=allowed)
                    continue
            aid = acct["id"] if acct else None
            if effective_lease and aid is not None:
                self._busy.add(aid)
            if on_account:
                on_account(acct)
            key = (prov_name, aid)
            try:
                prov = self._providers.get(key)
                if prov is None:
                    prov = pool.make_provider(prov_name, acct, dict(settings))
                    self._providers[key] = prov
                else:
                    prov.settings = dict(settings)
                result = await op(prov)
                if acct:
                    pool.mark_ok(aid)
                    self._consec_errors[int(aid)] = 0
                return result, acct
            except RateLimitError as e:
                if not acct:
                    raise ProviderError(str(e))
                until = pool.mark_rate_limited(aid, int(settings.get("cooldown_minutes", 30)), str(e), e.retry_after_sec)
                sess_cnt = int(acct.get("session_images") or 0)
                self._log(f"محدودیت در اکانت «{acct['name']}» تا {until:%H:%M} (تصاویر ساخته‌شده در این دوره: {sess_cnt})")
                if not settings.get("auto_switch_account", True) and not settings.get("auto_resume_after_limit", True):
                    self.pause(f"اکانت «{acct['name']}» به محدودیت خورد. اکانت دیگری انتخاب کنید و ادامه دهید.")
                    raise QueuePaused()
                if settings.get("auto_switch_account", True) and settings.get(f"active_account_{kind}") == aid:
                    db.set_settings({f"active_account_{kind}": None})
                continue
            except AuthError as e:
                if not acct:
                    raise
                pool.mark_auth_error(aid, str(e))
                self._log(f"خطای ورود در اکانت «{acct['name']}»: {e}")
                p = self._providers.pop(key, None)
                if p:
                    try:
                        await p.close()
                    except Exception:
                        pass
                continue
            except BotCheckError as e:
                if acct:
                    pool.mark_bot_check(aid, str(e))
                    self._log(f"تأیید انسانی (CAPTCHA) در اکانت «{acct['name']}»")
                    p = self._providers.pop(key, None)
                    if p:
                        try:
                            await p.close()
                        except Exception:
                            pass
                    if settings.get("auto_switch_account", True) and pool.pick(pname, only=only, allowed=allowed) is not None:
                        self._log(f"سوییچ خودکار به اکانت دیگر پس از CAPTCHA در «{acct['name']}»...")
                        continue
                self.blocked_account_id = aid
                self.blocked_account_name = acct["name"] if acct else None
                self.pause(f"{e}" + (f" (اکانت «{acct['name']}»)" if acct else ""))
                raise QueuePaused()
            except PolicyRefusalError:
                # Account itself is healthy; do not penalize or disconnect its browser.
                raise
            except ProviderError as e:
                low_msg = str(e).lower()
                is_remote_upload_outage = (
                    "خطای موقت آپلود در chatgpt" in low_msg
                    or "trouble processing uploads" in low_msg
                    or "having trouble processing" in low_msg
                )
                if acct:
                    pool.mark_failure(aid, str(e))
                    if not is_remote_upload_outage:
                        self._consec_errors[int(aid)] = self._consec_errors.get(int(aid), 0) + 1
                if prov_name == "web" and acct and not is_remote_upload_outage:
                    p = self._providers.pop(key, None)
                    if p:
                        try:
                            await p.close()
                        except Exception:
                            pass
                    should_restart = self._consec_errors.get(int(aid), 0) >= 2 or any(
                        k in low_msg for k in ("زمان مقرر", "timeout", "پاسخ نداد", "قطع شد", "کادر پرامپت", "بدون قابلیت اتصال", "زمان کل")
                    )
                    if should_restart:
                        try:
                            from ..providers.web_provider import restart_browser

                            await restart_browser(acct)
                            self._consec_errors[int(aid)] = 0
                            self._log(f"ریستارت خودکار مرورگر اکانت «{acct['name']}» پس از خطا/توقف.")
                        except Exception:
                            pass
                if is_remote_upload_outage:
                    now_m = time.monotonic()
                    hist = getattr(self, "_recent_upload_outages", None)
                    if hist is None:
                        hist = []
                        self._recent_upload_outages = hist
                    hist[:] = [(ts, a_id) for ts, a_id in hist if (now_m - ts) < 60.0]
                    hist.append((now_m, int(aid) if aid is not None else -1))
                    distinct_accts = {a_id for _, a_id in hist if a_id >= 0}
                    if len(distinct_accts) >= 2:
                        # Multiple accounts hit ChatGPT's server-side upload outage — avoid thrashing every account.
                        raise
                if (
                    settings.get("auto_switch_account", True)
                    and aid is not None
                    and int(aid) not in tried_failed_accounts
                    and len(tried_failed_accounts) < 3
                ):
                    tried_failed_accounts.add(int(aid))
                    alt_exclude = (self._busy if effective_lease else set()) | tried_failed_accounts
                    alt = pool.pick(pname, exclude=alt_exclude, only=only, allowed=allowed)
                    if alt is not None:
                        self._log(f"سوییچ خودکار از اکانت «{acct['name']}» به «{alt['name']}» پس از خطای موقت.")
                        continue
                raise
            finally:
                if prov_name == "web" and aid is not None:
                    self._worker_account_last_used[int(aid)] = time.monotonic()
                if effective_lease and aid is not None:
                    self._busy.discard(aid)

    async def _reap_idle_browsers(self) -> list[int]:
        """Gracefully close idle worker-used Chrome profiles (~5 min idle) while preserving sessions."""
        if self.paused or not self._worker_account_last_used:
            return []
        from ..providers.web_provider import close_idle_browser, is_watching_login

        now_mono = time.monotonic()
        reaped: list[int] = []
        for aid, last_used in list(self._worker_account_last_used.items()):
            if (now_mono - last_used) < self._idle_reap_sec:
                continue
            if self.paused:
                break
            if aid == self.blocked_account_id:
                continue
            if self.is_account_busy(aid):
                continue
            if is_watching_login(aid):
                continue
            acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
            if not acct or acct.get("kind") != "web":
                self._worker_account_last_used.pop(aid, None)
                continue
            if acct.get("status") == "bot_check":
                continue
            self._busy.add(aid)
            try:
                await self.reset_provider(aid)
                try:
                    closed = await close_idle_browser(acct)
                    if closed:
                        reaped.append(aid)
                        self._log(f"مرورگر بیکار اکانت «{acct['name']}» پس از ذخیره نشست بسته شد.")
                except Exception:
                    pass
                self._worker_account_last_used.pop(aid, None)
            finally:
                self._busy.discard(aid)
        return reaped

    # ---- workers -----------------------------------------------------------
    async def _supervisor(self):
        while True:
            try:
                n = self.desired_workers()
                for i in range(n):
                    t = self._worker_tasks.get(i)
                    if t is None or t.done():
                        self._worker_tasks[i] = asyncio.create_task(self._worker(i))
                await self._reap_idle_browsers()
                if not self.workers and not self.paused and self.state != "waiting":
                    if not db.one("SELECT id FROM jobs WHERE state IN ('queued','running') LIMIT 1"):
                        self.state = "idle"
            except Exception:
                self._log("خطای داخلی: " + traceback.format_exc(limit=2))
            await asyncio.sleep(2)

    def _claim(self, idx: int = 0) -> dict | None:
        s = db.get_settings()
        now_ts = db.now()
        affinity = bool(s.get("episode_single_account_lock", False))
        with db._lock:
            active_eps = (
                {int(w["episode_id"]) for w in self.workers.values() if w.get("episode_id") is not None}
                if affinity else set()
            )
            # Select the highest-priority earliest ready queued job for EVERY active episode
            # so manual regens jump ahead without starving episodes, and multiple episodes
            # within the same project can run in parallel on separate accounts.
            candidates = db.q(
                "WITH ranked AS ("
                "  SELECT j2.id, e2.project_id, e2.id AS episode_id, "
                "         ROW_NUMBER() OVER (PARTITION BY e2.id ORDER BY j2.priority DESC, j2.id ASC) AS rn "
                "  FROM jobs j2 "
                "  JOIN images i2 ON i2.id=j2.image_id JOIN plans p2 ON p2.id=i2.plan_id "
                "  JOIN episodes e2 ON e2.id=p2.episode_id "
                "  WHERE j2.state='queued' AND e2.status NOT IN ('stopped','draft') "
                "    AND (j2.run_after IS NULL OR j2.run_after <= ?) "
                ") "
                "SELECT j.*, r.project_id, r.episode_id FROM jobs j "
                "JOIN ranked r ON r.id=j.id "
                "WHERE r.rn=1 "
                "ORDER BY j.priority DESC, j.id ASC",
                (now_ts,),
            )
            if not candidates:
                return None
            if s["provider"] == "mock" and not pool.list_accounts("api"):
                if idx != 0:
                    return None
                job = candidates[0]
                db.ex("UPDATE jobs SET state='running' WHERE id=?", (job["id"],))
                return job

            proj_cache: dict[int, tuple[set[int] | None, str]] = {}
            eligible_candidates = []
            chosen = None
            for job in candidates:
                if affinity and int(job["episode_id"]) in active_eps:
                    continue
                eligible_candidates.append(job)
                pid = int(job.get("project_id") or 1)
                if pid not in proj_cache:
                    proj = db.get_project(pid)
                    aa = proj.get("allowed_accounts") if proj else []
                    eff_prov = _pool_name((proj.get("image_provider") if proj else None) or s["provider"])
                    proj_cache[pid] = (set(aa) if aa else None, eff_prov)
                allowed, eff_prov = proj_cache[pid]
                if pool.pick(eff_prov, exclude=self._busy, allowed=allowed) is not None:
                    chosen = job
                    break
            if chosen is None and idx == 0 and eligible_candidates:
                chosen = eligible_candidates[0]
            if chosen:
                db.ex("UPDATE jobs SET state='running' WHERE id=?", (chosen["id"],))
            return chosen

    async def _worker(self, idx: int):
        while True:
            try:
                if idx >= self.desired_workers():
                    return
                await self._resume.wait()
                job = self._claim(idx)
                if not job:
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=2)
                    except asyncio.TimeoutError:
                        pass
                    if idx == 0:
                        self._wake.clear()
                    continue
                if self.state in ("idle",):
                    self.state = "running"
                await self._process(job, idx)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._log("خطای داخلی: " + traceback.format_exc(limit=2))
                await asyncio.sleep(1)

    async def _process(self, job: dict, idx: int = 0):
        img = db.one("SELECT * FROM images WHERE id=?", (job["image_id"],))
        if not img:
            db.ex("DELETE FROM jobs WHERE id=?", (job["id"],))
            return
        plan = db.one("SELECT * FROM plans WHERE id=?", (img["plan_id"],))
        ep = db.one("SELECT * FROM episodes WHERE id=?", (plan["episode_id"],))
        proj = db.get_project(int(ep.get("project_id") or 1))
        pid = proj["id"] if proj else 1
        allowed = set(proj["allowed_accounts"]) if (proj and proj.get("allowed_accounts")) else None
        settings = db.get_settings()
        if proj:
            settings["crop_16_9"] = bool(proj["crop_16_9"])
        db.ex("UPDATE images SET status='running', updated_at=? WHERE id=?", (db.now(), img["id"]))
        db.ex("UPDATE plans SET status='running' WHERE id=?", (plan["id"],))
        db.ex("UPDATE episodes SET status='running' WHERE id=? AND status!='running'", (ep["id"],))
        info = {"worker": idx + 1, "job_id": job["id"], "image_id": img["id"],
                "episode": ep["name"], "episode_id": ep["id"],
                "project_id": pid, "project_name": proj["name"] if proj else "",
                "plan": plan["number"], "image": img["idx"], "account": None}
        self.workers[idx] = info

        def on_acct(a):
            info["account"] = a["name"] if a else None

        out = storage.plan_dir(ep["folder"], plan["number"]) / f"{img['idx']}.png"
        try:
            # Never silently overwrite an older file that isn't tracked by this image.
            if out.exists() and img.get("path") != str(out):
                old = out.parent / "old"
                old.mkdir(exist_ok=True)
                shutil.move(str(out), old / f"{out.stem}_{datetime.now():%H%M%S}{out.suffix}")
            subject = (plan.get("prompt_en") or "").strip() or (plan.get("frame_text") or "").strip()
            if not subject and settings.get("free_stage_testing"):
                subject = (plan.get("decoupage_text") or "").strip() or (plan.get("narration") or "").strip() or f"Test scene for plan {plan['number']}"
            template = skill_loader.get_prompt(pid)
            if (not template or PLACEHOLDER not in template) and settings.get("free_stage_testing"):
                template = PLACEHOLDER
            base_refs = list(skill_loader.get_refs(pid))
            extra_refs: list[str] = []
            extra_ref_items: list[dict] = []
            combined_refs: list[dict] = []
            seen_tags: set[str] = set()
            ep_chars = db.q("SELECT * FROM episode_characters WHERE episode_id=? ORDER BY id", (ep["id"],))
            for ch in ep_chars:
                tg_k = _norm_asset_key(ch)
                if tg_k:
                    seen_tags.add(tg_k)
                combined_refs.append({**ch, "kind": "character", "scope": "episode"})
            if ep.get("series_id"):
                s_assets = db.q("SELECT * FROM series_assets WHERE series_id=? ORDER BY kind, id", (int(ep["series_id"]),))
                for sa in s_assets:
                    tg_k = _norm_asset_key(sa)
                    if tg_k and tg_k in seen_tags:
                        continue
                    if tg_k:
                        seen_tags.add(tg_k)
                    combined_refs.append({**sa, "scope": "series"})
            p_assets = db.q("SELECT * FROM project_assets WHERE project_id=? ORDER BY kind, id", (pid,))
            for pa in p_assets:
                tg_k = _norm_asset_key(pa)
                if tg_k and tg_k in seen_tags:
                    continue
                if tg_k:
                    seen_tags.add(tg_k)
                combined_refs.append({**pa, "scope": "project"})
            if combined_refs:
                all_plans = db.q(
                    "SELECT narration, decoupage_text, frame_text, prompt_en FROM plans WHERE episode_id=?",
                    (ep["id"],),
                )
                chosen_chars = select_plan_characters(combined_refs, plan, all_plans)
                char_notes = []
                for ch in chosen_chars:
                    if ch["path"] not in base_refs and ch["path"] not in extra_refs:
                        extra_refs.append(ch["path"])
                        extra_ref_items.append({
                            "path": ch["path"],
                            "tag": (ch.get("english_tag") or ch.get("tag") or ch.get("name") or "").strip().lstrip("@#"),
                        })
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
                    subject = f"{subject}\n" + "\n".join(char_notes)
            if extra_refs:
                subject = (
                    f"{subject}\n"
                    "[Ref roles: Base project refs = style/palette only; Extra character/object refs = identity only. "
                    "Use model/turnaround sheets strictly for face/outfit/proportions — draw ONE single instance in the requested pose, never a multi-view sheet or collage.]"
                )
            refs = base_refs + extra_refs
            regen_hint = (img.get("regen_hint") or "").strip()
            if int(img.get("idx") or 1) >= 2 and not regen_hint:
                subject = (
                    f"{subject}\n"
                    f"[Variant {img['idx']}: Use a subtly different camera angle, framing, or character pose "
                    "than variant 1 while preserving the exact scene and style.]"
                )
            edit_src_raw = (img.get("edit_source_path") or "").strip()
            edit_source = edit_src_raw if (edit_src_raw and Path(edit_src_raw).is_file()) else ""
            cont_ref_raw = (img.get("continuity_ref_path") or "").strip()
            continuity_ref = (
                cont_ref_raw
                if (cont_ref_raw and Path(cont_ref_raw).is_file() and cont_ref_raw != edit_source)
                else ""
            )
            # First-pass automatic continuity (raccord) when decoupage explicitly cites an earlier plan
            if not continuity_ref and not regen_hint:
                dec_hint = (plan.get("decoupage_text") or "").strip()
                if dec_hint and (_CONTINUITY_CUE_RE.search(dec_hint) or _CONTINUITY_PLAN_NUM_RE.search(dec_hint) or _CONTINUITY_ORDINAL_RE.search(dec_hint)):
                    auto_cont = _resolve_continuity_ref_path(
                        int(ep["id"]),
                        int(plan.get("number") or 1),
                        int(img["id"]),
                        hint_text=dec_hint,
                    )
                    if auto_cont and auto_cont != edit_source:
                        continuity_ref = auto_cont
            if regen_hint.startswith("USER_FIX:"):
                user_fix = regen_hint[len("USER_FIX:"):].strip()
                if user_fix:
                    if continuity_ref:
                        subject = (
                            f"{subject}\n"
                            f"[USER REVISION — MANDATORY FIXES FOR THIS REGENERATION: "
                            f"Apply ONLY these corrections: {user_fix}. "
                            f"Preserve visual continuity (raccord) with the attached continuity reference shot — "
                            f"match character appearance, outfits, props, lighting, and art style.]"
                        )
                    else:
                        subject = (
                            f"{subject}\n"
                            f"[USER REVISION — MANDATORY FIXES FOR THIS REGENERATION: "
                            f"Keep visual continuity (raccord: character appearance, outfits, props, lighting, scene identity, and art style), "
                            f"and apply ONLY these corrections: {user_fix}]"
                        )
            elif regen_hint:
                subject = f"{subject}\n[QA Fix required: {regen_hint}]"
            if base_refs:
                try:
                    from . import visual_qa as _vqa

                    style_prof = _vqa.ref_style_profile(base_refs)
                    if style_prof.get("is_white_bg_lineart"):
                        subject = (
                            f"{subject}\n"
                            "[STYLE LOCK: Pure black ink line art on flat solid white background, "
                            "sparse irregular hand-inked lines matching attached style refs — zero color, zero flat gray fills, zero pencil/graphite shading, no wood/sepia/skin tint, no 3D rendering.]"
                        )
                        raw_scene_txt = " ".join([
                            str(plan.get("decoupage_text") or ""),
                            str(plan.get("frame_text") or ""),
                            str(plan.get("prompt_en") or ""),
                        ])
                        has_text_cue = bool(re.search(
                            r"(?:ابر\s*(?:بالای\s*سر|دیالوگ|فکر)|دیالوگ|تابلو|تیتر|کاور|بنر|نوشته|روزنامه|کتاب|"
                            r"speech\s*bubble|thought\s*bubble|caption|banner|sign|headline|poster|label|title)",
                            raw_scene_txt,
                            re.I,
                        ))
                        has_quoted_fa = bool(re.search(r"[\"«»'][^\"«»']*[\u0600-\u06ff][^\"«»']*[\"«»']", raw_scene_txt))
                        if has_quoted_fa:
                            subject = (
                                f"{subject}\n"
                                "[PERSIAN TEXT LOCK: Render the exact quoted Persian text cleanly in hand-drawn black ink with properly connected right-to-left Persian letters; do not translate it to English.]"
                            )
                        elif not has_text_cue:
                            subject = (
                                f"{subject}\n"
                                "[TEXT LOCK: No speech bubbles, captions, signs, labels, or random text — ignore the speech bubbles in the base style references.]"
                            )
                    elif style_prof.get("is_monochrome"):
                        subject = (
                            f"{subject}\n"
                            "[COLOR LOCK: Strictly black-and-white monochrome matching attached style refs — ZERO color.]"
                        )
                except Exception:
                    pass
            rule_query = " ".join(
                part for part in (
                    str(plan.get("narration") or "").strip(),
                    str(plan.get("decoupage_text") or "").strip(),
                    str(plan.get("frame_text") or "").strip(),
                    str(plan.get("prompt_en") or "").strip(),
                )
                if part
            )
            exemplar_ref = ""
            if (
                bool(settings.get("visual_exemplar_enabled", True))
                and not edit_source
                and not continuity_ref
                and len(extra_refs) <= 2
                and rule_query
            ):
                try:
                    from . import memory as _mem

                    ex_match = _mem.retrieve_visual_exemplar(
                        pid,
                        query_text=rule_query,
                        exclude_plan_id=int(plan["id"]),
                        exclude_episode_id=int(ep["id"]),
                        min_similarity=0.20,
                    )
                    if ex_match and ex_match.get("path"):
                        ex_p = str(ex_match["path"])
                        if ex_p not in base_refs and ex_p not in extra_refs and Path(ex_p).is_file():
                            exemplar_ref = ex_p
                            subject = (
                                f"{subject}\n"
                                "[STYLE EXEMPLAR ONLY: Use the attached optional exemplar frame strictly as a secondary cue "
                                "for ink line weight, sparse irregular hatching, and framing energy; NEVER copy its characters, poses, props, or layout.]"
                            )
                except Exception:
                    exemplar_ref = ""
            prompt = build_image_prompt(
                template,
                subject,
                int(settings.get("max_rules_injected", 15)),
                project_id=pid,
                query_text=rule_query,
            )
            override = {
                "crop_16_9": bool(proj["crop_16_9"]) if proj else bool(settings.get("crop_16_9", True)),
                "aspect_ratio": (proj.get("aspect_ratio") if proj else None) or "16:9",
                "target_width": int((proj.get("width") if proj else None) or 1920),
                "target_height": int((proj.get("height") if proj else None) or 1080),
                "project_id": pid,
                "project_name": (proj.get("name") if proj else None) or "",
                "english_slug": (proj.get("english_slug") if proj else None) or "",
                "base_ref_paths": base_refs,
                "extra_ref_paths": extra_refs,
                "extra_ref_items": extra_ref_items,
                "edit_source_path": edit_source,
                "continuity_ref_path": continuity_ref,
                "exemplar_ref_path": exemplar_ref,
                "_log_fn": self._log,
            }
            eff_prov = (proj.get("image_provider") if proj else None) or settings["provider"]
            ep_prefer_acct: int | None = None
            if settings.get("episode_single_account_lock", False):
                prev_im = db.one(
                    "SELECT i.account_id FROM images i "
                    "JOIN plans p ON p.id=i.plan_id "
                    "WHERE p.episode_id=? AND i.status='done' AND i.account_id IS NOT NULL "
                    "ORDER BY i.updated_at DESC, i.id DESC LIMIT 1",
                    (ep["id"],),
                )
                if prev_im and prev_im.get("account_id"):
                    ep_prefer_acct = int(prev_im["account_id"])
            gen_meta = {"chat_url": "", "prov_cls": ""}
            tmp_out = out.parent / ".staging" / out.name
            tmp_out.parent.mkdir(parents=True, exist_ok=True)
            if tmp_out.exists():
                tmp_out.unlink(missing_ok=True)

            async def _run_gen(p):
                gen_meta["prov_cls"] = p.__class__.__name__
                res = await p.generate_image(prompt, refs, tmp_out)
                gen_meta["chat_url"] = (getattr(p, "_last_chat_url", "") or "").strip()
                return res

            t0 = time.monotonic()
            try:
                _, acct = await self.run_with_failover(
                    _run_gen,
                    on_account=on_acct,
                    allowed=allowed,
                    settings_override=override,
                    provider_override=eff_prov,
                    prefer_override=ep_prefer_acct,
                )
                if eff_prov != "mock" and tmp_out.is_file():
                    from . import visual_qa as _vqa_chk

                    is_real_prov = gen_meta["prov_cls"] in ("WebProvider", "OpenAIAPIProvider", "GeminiAPIProvider")
                    check_blank = (not os.environ.get("DECOUPAGE_TEST_MODE")) or is_real_prov
                    if check_blank and _vqa_chk.is_blank_or_corrupt_image(tmp_out):
                        raise ProviderError("تصویر خروجی خالی یا خراب بود و ذخیره نشد؛ تلاش مجدد انجام می‌شود.")
                    non_edit_chk = [p for p in (list(base_refs) + list(extra_refs)) if p]
                    if continuity_ref and continuity_ref != edit_source:
                        non_edit_chk.append(continuity_ref)
                    if exemplar_ref and not edit_source and not continuity_ref:
                        non_edit_chk.append(exemplar_ref)
                    clone_hit = _vqa_chk.detect_reference_clone(tmp_out, non_edit_chk) if non_edit_chk else None
                    if clone_hit:
                        raise ProviderError(
                            f"تصویر دریافتی با رفرنس ورودی ({Path(clone_hit).name}) یکسان بود و ذخیره نشد؛ بازتولید انجام می‌شود."
                        )
                    if edit_source and _vqa_chk.detect_reference_clone(tmp_out, [edit_source], exact_only=True):
                        raise ProviderError(
                            "تصویر دریافتی دقیقاً همان نسخه قبلی بدون تغییر بود و ذخیره نشد؛ بازتولید انجام می‌شود."
                        )
                if tmp_out.is_file():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(tmp_out, out)
            finally:
                if tmp_out.exists():
                    try:
                        tmp_out.unlink(missing_ok=True)
                    except Exception:
                        pass
                try:
                    if tmp_out.parent.exists() and not any(tmp_out.parent.iterdir()):
                        tmp_out.parent.rmdir()
                except Exception:
                    pass
            gen_sec = max(0.1, time.monotonic() - t0)
            db.ex(
                "UPDATE images SET status='done', path=?, account_id=?, chat_url=?, error=NULL, regen_hint='', edit_source_path='', continuity_ref_path='', updated_at=? WHERE id=?",
                (str(out), acct["id"] if acct else None, gen_meta["chat_url"], db.now(), img["id"]),
            )
            if acct:
                db.ex("UPDATE accounts SET images_done=images_done+1, session_images=session_images+1, last_used=? WHERE id=?",
                      (db.now(), acct["id"]))
                pool.record_account_image_done(acct["id"])
                row_avg = db.one("SELECT avg_gen_sec FROM accounts WHERE id=?", (acct["id"],))
                prev_avg = float((row_avg or {}).get("avg_gen_sec") or 0.0)
                new_avg = gen_sec if prev_avg <= 0 else (prev_avg * 0.7) + (gen_sec * 0.3)
                db.ex("UPDATE accounts SET avg_gen_sec=? WHERE id=?", (round(new_avg, 2), acct["id"]))
            db.ex("DELETE FROM jobs WHERE id=?", (job["id"],))
            self._log(f"پلان {plan['number']} / تصویر {img['idx']} ساخته شد" + (f" ({acct['name']})" if acct else ""))
            if settings.get("qa_enabled", True):
                qa_task = asyncio.create_task(
                    self._run_post_gen_qa(
                        int(img["id"]),
                        out,
                        subject,
                        int(override["target_width"]),
                        int(override["target_height"]),
                        settings,
                        project_id=pid,
                        plan_id=int(plan["id"]),
                        episode_id=int(ep["id"]),
                        expected_version=int(img.get("version") or 1),
                        ref_paths=list(refs),
                        base_ref_paths=list(base_refs),
                        extra_ref_paths=list(extra_refs),
                    )
                )
                self._inflight_qa.setdefault(int(ep["id"]), set()).add(qa_task)
        except QueuePaused:
            db.ex("UPDATE jobs SET state='queued' WHERE id=?", (job["id"],))
            db.ex("UPDATE images SET status='pending' WHERE id=?", (img["id"],))
        except NoAccount as e:
            db.ex("UPDATE jobs SET state='queued' WHERE id=?", (job["id"],))
            db.ex("UPDATE images SET status='pending' WHERE id=?", (img["id"],))
            self.pause(str(e))
        except PolicyRefusalError as e:
            msg = str(e)[:500] or e.__class__.__name__
            db.ex("UPDATE jobs SET state='failed', attempts=attempts+1, error=? WHERE id=?", (msg, job["id"]))
            db.ex("UPDATE images SET status='failed', error=? WHERE id=?", (msg, img["id"]))
            self._log(f"رد محتوایی (بدون تلاش مجدد): پلان {plan['number']} تصویر {img['idx']}: {msg}")
        except Exception as e:
            attempts = job["attempts"] + 1
            retry = int(settings.get("retry_count", 2))
            msg = str(e)[:500] or e.__class__.__name__
            is_upload_outage = (
                "خطای موقت آپلود در chatgpt" in msg.lower()
                or "trouble processing uploads" in msg.lower()
            )
            if attempts <= retry:
                delay = min(60, 20 * attempts) if is_upload_outage else min(30, 3 * attempts)
                run_after = (datetime.now() + timedelta(seconds=delay)).isoformat(timespec="seconds")
                db.ex(
                    "UPDATE jobs SET state='queued', attempts=?, error=?, run_after=? WHERE id=?",
                    (attempts, msg, run_after, job["id"]),
                )
                db.ex("UPDATE images SET status='pending', error=? WHERE id=?", (msg, img["id"]))
                self._log(f"تلاش مجدد ({attempts}/{retry}) پلان {plan['number']} پس از {delay} ثانیه: {msg}")
            else:
                db.ex("UPDATE jobs SET state='failed', attempts=?, error=? WHERE id=?", (attempts, msg, job["id"]))
                db.ex("UPDATE images SET status='failed', error=? WHERE id=?", (msg, img["id"]))
                self._log(f"ناموفق: پلان {plan['number']} تصویر {img['idx']}: {msg}")
        finally:
            self.workers.pop(idx, None)
            refresh_status(plan["id"], ep["id"], runner_inst=self)

    async def _run_post_gen_qa(
        self,
        image_id: int,
        out_path: Path,
        subject: str,
        target_width: int,
        target_height: int,
        settings: dict,
        project_id: int | None = None,
        plan_id: int | None = None,
        episode_id: int | None = None,
        expected_version: int | None = None,
        ref_paths: list[str] | None = None,
        base_ref_paths: list[str] | None = None,
        extra_ref_paths: list[str] | None = None,
    ) -> None:
        cur_task = asyncio.current_task()
        try:
            from . import visual_qa

            qa = await visual_qa.evaluate_image(
                image_id=image_id,
                image_path=out_path,
                prompt=subject,
                target_width=target_width,
                target_height=target_height,
                allow_api_vision=True,
                project_id=project_id,
                plan_id=plan_id,
                ref_paths=ref_paths,
                base_ref_paths=base_ref_paths,
                extra_ref_paths=extra_ref_paths,
            )
            issues = list(qa.get("issues") or [])
            is_color_leak = "color_in_monochrome_project" in issues
            is_style_drift = "style_lineart_drift" in issues
            is_mild_tint_only = (
                ("mild_color_tint" in issues)
                and not is_color_leak
                and not is_style_drift
            )
            row = db.one("SELECT qa_retries, review, status, version FROM images WHERE id=?", (image_id,))
            version_ok = expected_version is None or (
                row is not None and int(row.get("version") or 0) == int(expected_version)
            )
            if is_mild_tint_only:
                is_wb = bool(visual_qa.ref_style_profile(base_ref_paths or ref_paths).get("is_white_bg_lineart"))
                if (
                    row
                    and row.get("review") == "pending"
                    and row.get("status") == "done"
                    and version_ok
                    and visual_qa.clean_monochrome_tint(out_path, white_bg=is_wb)
                ):
                    db.ex(
                        "UPDATE images SET version=version+1, updated_at=? WHERE id=?",
                        (db.now(), image_id),
                    )
                    await visual_qa.evaluate_image(
                        image_id=image_id,
                        image_path=out_path,
                        prompt=subject,
                        target_width=target_width,
                        target_height=target_height,
                        allow_api_vision=False,
                        project_id=project_id,
                        plan_id=plan_id,
                        ref_paths=ref_paths,
                        base_ref_paths=base_ref_paths,
                        extra_ref_paths=extra_ref_paths,
                    )
                    self._log(
                        f"ناظر بصری: ته‌رنگ خفیف روی طرح سیاه‌وسفید تصویر #{image_id} بدون مصرف سهمیه اصلاح شد."
                    )
                return

            min_score = float(settings.get("qa_min_score") or 6.0)
            should_auto_regen = is_color_leak or is_style_drift or (
                bool(settings.get("qa_auto_regen", False)) and float(qa.get("score") or 0.0) < min_score
            )
            if should_auto_regen:
                retries = int((row or {}).get("qa_retries") or 0)
                if (
                    row
                    and row.get("review") == "pending"
                    and row.get("status") == "done"
                    and version_ok
                    and retries < 1
                ):
                    db.ex("UPDATE images SET qa_retries=qa_retries+1 WHERE id=?", (image_id,))
                    enqueue_regenerate(
                        image_id,
                        fix_hint=str(qa.get("fix_hint") or ""),
                        hint_source="qa",
                        priority=0,
                        edit_current_image=False,
                    )
                    self.kick()
                    if is_color_leak:
                        self._log(
                            f"ناظر بصری: تشخیص رنگ در پروژه سیاه‌وسفید — بازتولید خودکار تصویر #{image_id}"
                        )
                    elif is_style_drift:
                        self._log(
                            f"ناظر بصری: خروج از سبک خطی سفید — بازتولید خودکار تصویر #{image_id}"
                        )
                    else:
                        self._log(
                            f"ناظر بصری: نمره پایین ({qa['score']}/10) — بازتولید خودکار تصویر #{image_id}"
                        )
        except Exception:
            return
        finally:
            if episode_id is not None:
                tasks = self._inflight_qa.get(int(episode_id))
                if tasks is not None and cur_task is not None:
                    tasks.discard(cur_task)
                    if not tasks:
                        self._inflight_qa.pop(int(episode_id), None)
                if settings.get("qa_auto_regen", False) and plan_id is not None:
                    refresh_status(int(plan_id), int(episode_id), runner_inst=self)


def refresh_status(plan_id: int, episode_id: int, runner_inst: QueueRunner | None = None):
    st = [r["status"] for r in db.q("SELECT status FROM images WHERE plan_id=?", (plan_id,))]
    ps = "done" if st and all(s == "done" for s in st) else "failed" if "failed" in st and not any(
        s in ("pending", "running") for s in st) else "running" if "running" in st else "pending"
    db.ex("UPDATE plans SET status=? WHERE id=?", (ps, plan_id))
    prev_ep = db.one("SELECT status FROM episodes WHERE id=?", (episode_id,))
    prev_status = prev_ep["status"] if prev_ep else None
    pst = [r["status"] for r in db.q("SELECT status FROM plans WHERE episode_id=?", (episode_id,))]
    es = "done" if pst and all(s == "done" for s in pst) else "running" if any(
        s in ("running", "pending") for s in pst) else "failed"
    active_runner = runner_inst if runner_inst is not None else runner
    if es == "done" and db.get_setting("qa_auto_regen") and active_runner.has_inflight_qa(episode_id):
        es = "running"
    db.ex("UPDATE episodes SET status=? WHERE id=? AND status NOT IN ('draft','decoupaging','stopped')", (es, episode_id))
    if prev_status != "done" and es == "done" and prev_status not in ("draft", "decoupaging", "stopped"):
        try:
            s = db.get_settings()
            if s.get("premiere_auto_open"):
                from . import premiere
                ep = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
                if ep:
                    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (episode_id,))
                    for p in plans:
                        p["images"] = db.q("SELECT * FROM images WHERE plan_id=? ORDER BY idx", (p["id"],))
                    proj = db.get_project(int(ep.get("project_id") or 1))
                    xml_path, summary = premiere.build_premiere_xml(
                        ep,
                        plans,
                        fps=float(s.get("premiere_fps") or 25),
                        default_sec=float(s.get("premiere_default_sec") or 4.0),
                        width=int((proj or {}).get("width") or 1920),
                        height=int((proj or {}).get("height") or 1080),
                        audio_path=ep.get("audio_path"),
                        timing_mode=str(s.get("premiere_timing_mode") or "fixed"),
                        audio_mode=str((proj or {}).get("premiere_audio_mode") or "full"),
                    )
                    res = premiere.launch_premiere(
                        xml_path,
                        preferred_version=str(s.get("premiere_version") or "auto"),
                        episode_name=ep["name"],
                        project_name=str((proj or {}).get("name") or ""),
                    )
                    runner._log(f"پریمیر ({res['name']}) به‌صورت خودکار با {summary['plans_included']} پلان ارسال شد.")
        except Exception as e:
            runner._log(f"خطا در باز کردن خودکار پریمیر: {e}")


def enqueue_episode(episode_id: int, images_per_plan: int):
    ep = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number", (episode_id,))
    storage.write_decoupage_txt(ep["folder"], ep, plans)
    db.ex("UPDATE episodes SET status='running', error=NULL WHERE id=?", (episode_id,))
    for p in plans:
        storage.plan_dir(ep["folder"], p["number"]).mkdir(parents=True, exist_ok=True)
        rows = db.q("SELECT * FROM images WHERE plan_id=?", (p["id"],))
        existing = {r["idx"] for r in rows}
        for i in range(1, images_per_plan + 1):
            if i in existing:
                continue
            iid = db.ex("INSERT INTO images(plan_id,idx,updated_at) VALUES(?,?,?)", (p["id"], i, db.now()))
            db.ex("INSERT INTO jobs(image_id,created_at) VALUES(?,?)", (iid, db.now()))
        # Resume stopped / edited episodes: re-queue unfinished images without a job.
        for r in rows:
            if r["status"] in ("pending", "failed", "running") and not db.one(
                    "SELECT id FROM jobs WHERE image_id=? AND state IN ('queued','running')", (r["id"],)):
                db.ex("DELETE FROM jobs WHERE image_id=?", (r["id"],))
                db.ex("UPDATE images SET status='pending', error=NULL WHERE id=?", (r["id"],))
                db.ex("INSERT INTO jobs(image_id,created_at) VALUES(?,?)", (r["id"], db.now()))
        refresh_status(p["id"], episode_id)


_CONTINUITY_CUE_RE = re.compile(
    r"(?:راکورد|رکورد|تداوم|پلان\s*قبل|شات\s*قبل|صحنه\s*قبل|تصویر\s*قبل|فریم\s*قبلی|ادامه\s*صحنه|"
    r"شبیه\s*قبلی|مثل\s*قبلی|همون\s*لباس|همون\s*لوکیشن|"
    r"مثل\s*قبل|مثل\s*پلان|همسان\s*با\s*پلان|مطابق\s*پلان|"
    r"continuity|raccord|previous\s+(?:shot|plan|frame|scene)|match\s+(?:plan|shot|previous))",
    re.IGNORECASE,
)
_CONTINUITY_PLAN_NUM_RE = re.compile(
    r"(?:پلان|شات|plan|shot|#)\s*([0-9۰-۹٠-٩]+)",
    re.IGNORECASE,
)
_CONTINUITY_ORDINAL_RE = re.compile(
    r"(?:پلان|شات)\s*(اولین|نخستین|دومین|سومین|چهارمین|پنجمین|ششمین|هفتمین|هشتمین|نهمین|دهمین|"
    r"یازدهم|دوازدهم|سیزدهم|چهاردهم|پانزدهم|شانزدهم|هفدهم|هجدهم|نوزدهم|بیستم|"
    r"اول|یکم|نخست|دوم|سوم|چهارم|پنجم|ششم|هفتم|هشتم|نهم|دهم)",
    re.IGNORECASE,
)
_PERSIAN_DIGITS_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _resolve_continuity_ref_path(
    episode_id: int,
    current_plan_number: int,
    current_image_id: int,
    hint_text: str = "",
    explicit_image_id: int | None = None,
    explicit_plan_id: int | None = None,
) -> str:
    """Resolve an optional one-off continuity (raccord) reference image from the same episode."""
    if explicit_image_id:
        row = db.one(
            "SELECT i.path FROM images i JOIN plans p ON p.id=i.plan_id "
            "WHERE i.id=? AND p.episode_id=? AND i.id!=? AND i.status='done'",
            (int(explicit_image_id), int(episode_id), int(current_image_id)),
        )
        p_str = str((row or {}).get("path") or "").strip()
        return p_str if (p_str and Path(p_str).is_file()) else ""

    if explicit_plan_id:
        row = db.one(
            "SELECT i.path FROM images i JOIN plans p ON p.id=i.plan_id "
            "WHERE p.id=? AND p.episode_id=? AND i.id!=? AND i.status='done' "
            "ORDER BY CASE WHEN i.review='approved' THEN 0 ELSE 1 END, i.idx ASC, i.id DESC LIMIT 1",
            (int(explicit_plan_id), int(episode_id), int(current_image_id)),
        )
        p_str = str((row or {}).get("path") or "").strip()
        return p_str if (p_str and Path(p_str).is_file()) else ""

    clean = (hint_text or "").translate(_FA_NORM_MAP)
    if not clean:
        return ""

    # Check if user referenced a specific plan number (digits or Persian ordinals like "پلان اول", "پلان سوم")
    target_num: int | None = None
    m_num = _CONTINUITY_PLAN_NUM_RE.search(clean)
    if m_num:
        try:
            target_num = int(m_num.group(1).translate(_PERSIAN_DIGITS_MAP))
        except Exception:
            target_num = None
    if target_num is None:
        m_ord = _CONTINUITY_ORDINAL_RE.search(clean)
        if m_ord:
            from . import persian_nlp

            target_num = persian_nlp.PERSIAN_ORDINALS.get(m_ord.group(1))
    if target_num is not None and target_num != int(current_plan_number):
        row = db.one(
            "SELECT i.path FROM images i JOIN plans p ON p.id=i.plan_id "
            "WHERE p.episode_id=? AND p.number=? AND i.id!=? AND i.status='done' "
            "ORDER BY CASE WHEN i.review='approved' THEN 0 ELSE 1 END, i.idx ASC, i.id DESC LIMIT 1",
            (int(episode_id), target_num, int(current_image_id)),
        )
        p_str = str((row or {}).get("path") or "").strip()
        if p_str and Path(p_str).is_file():
            return p_str

    if not _CONTINUITY_CUE_RE.search(clean):
        return ""

    # Fallback: nearest preceding plan with a completed image (preferring approved)
    row = db.one(
        "SELECT i.path FROM images i JOIN plans p ON p.id=i.plan_id "
        "WHERE p.episode_id=? AND p.number < ? AND i.id!=? AND i.status='done' "
        "ORDER BY p.number DESC, CASE WHEN i.review='approved' THEN 0 ELSE 1 END, i.idx ASC, i.id DESC LIMIT 1",
        (int(episode_id), int(current_plan_number), int(current_image_id)),
    )
    p_str = str((row or {}).get("path") or "").strip()
    return p_str if (p_str and Path(p_str).is_file()) else ""


def enqueue_regenerate(
    image_id: int,
    fix_hint: str = "",
    hint_source: str = "qa",
    priority: int = 10,
    edit_current_image: bool = False,
    continuity_image_id: int | None = None,
    continuity_plan_id: int | None = None,
    raw_feedback: str = "",
) -> str:
    img = db.one("SELECT * FROM images WHERE id=?", (image_id,))
    if not img:
        raise ValueError("تصویر پیدا نشد")
    existing_job = db.one("SELECT id, state FROM jobs WHERE image_id=? AND state IN ('queued','running')", (image_id,))
    if existing_job:
        if existing_job.get("state") == "running" and int(existing_job["id"]) not in runner.active_job_ids() and len(runner.workers) == 0:
            db.ex("UPDATE jobs SET state='queued', run_after=NULL WHERE id=?", (int(existing_job["id"]),))
        elif existing_job.get("state") == "running" and runner.active_job_ids() and int(existing_job["id"]) not in runner.active_job_ids():
            db.ex("UPDATE jobs SET state='queued', run_after=NULL WHERE id=?", (int(existing_job["id"]),))
        if img.get("status") == "failed":
            db.ex("UPDATE images SET status='pending', error=NULL, updated_at=? WHERE id=?", (db.now(), image_id))
            plan_sync = db.one("SELECT episode_id FROM plans WHERE id=?", (img["plan_id"],))
            if plan_sync:
                db.ex("UPDATE plans SET status='pending' WHERE id=? AND status='failed'", (img["plan_id"],))
                db.ex("UPDATE episodes SET status='running' WHERE id=? AND status IN ('failed','stopped')", (plan_sync["episode_id"],))
        return ""
    plan = db.one("SELECT episode_id, number FROM plans WHERE id=?", (img["plan_id"],))
    continuity_ref = ""
    if plan and (continuity_image_id or continuity_plan_id or hint_source == "user"):
        continuity_ref = _resolve_continuity_ref_path(
            int(plan["episode_id"]),
            int(plan.get("number") or 1),
            int(image_id),
            hint_text=f"{raw_feedback or ''} {fix_hint or ''}".strip(),
            explicit_image_id=continuity_image_id,
            explicit_plan_id=continuity_plan_id,
        )
    archived_path: Path | None = None
    if img["path"] and Path(img["path"]).exists():
        p = Path(img["path"])
        old = p.parent / "old"
        old.mkdir(exist_ok=True)
        archived_path = old / f"{p.stem}_v{img['version']}{p.suffix}"
        shutil.move(str(p), archived_path)
    edit_source = (
        str(archived_path)
        if (edit_current_image and archived_path is not None and archived_path.is_file())
        else ""
    )
    if continuity_ref and continuity_ref == edit_source:
        continuity_ref = ""
    clean_hint = (fix_hint or "").strip()[:600]
    if clean_hint and hint_source == "user" and not clean_hint.startswith("USER_FIX:"):
        clean_hint = f"USER_FIX:{clean_hint}"
    db.ex(
        "UPDATE images SET status='pending', review='pending', path=NULL, error=NULL, "
        "qa_score=NULL, qa_notes='', qa_provider='', qa_fix_hint='', regen_hint=?, edit_source_path=?, continuity_ref_path=?, chat_url='', "
        "version=version+1, updated_at=? WHERE id=?",
        (clean_hint, edit_source, continuity_ref, db.now(), image_id),
    )
    db.ex("DELETE FROM jobs WHERE image_id=?", (image_id,))
    db.ex("INSERT INTO jobs(image_id,priority,created_at) VALUES(?,?,?)", (image_id, int(priority), db.now()))
    db.ex("UPDATE plans SET status='pending' WHERE id=?", (img["plan_id"],))
    db.ex("UPDATE episodes SET status='running' WHERE id=?", (plan["episode_id"],))
    return continuity_ref


runner = QueueRunner()
