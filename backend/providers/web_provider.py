"""ChatGPT web provider using a real browser profile (Chrome / Edge / Chromium)
attached over CDP (Chrome DevTools Protocol).

Why CDP + subprocess launch instead of launch_persistent_context?
1. Manual login ("Continue with Google" / email) works normally in standard
   Chrome/Edge without Playwright's default automation launch flags.
2. Leaving the login window open never causes a profile-lock crash
   ("Target page, context or browser has been closed"): WebProvider attaches
   directly to the already-open window on the same debugging port.
3. Closing a tab never kills the browser context, and if the user closes the
   entire browser window, WebProvider cleanly relaunches the saved profile.

Notes
- Nothing here enters credentials or solves CAPTCHAs: on any human-verification
  screen we raise BotCheckError and the queue pauses.
- Every image is generated in a NEW tab (temporary chat by default) so images
  do not influence each other.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import httpx

from .base import AuthError, BotCheckError, ChatGPTProvider, PolicyRefusalError, ProviderError, RateLimitError
from ..config import DATA_DIR, PROFILES_DIR, ROOT
from ..imaging import finalize_image

SELECTORS_FILE = ROOT / "backend" / "providers" / "web_selectors.json"
BASE_CDP_PORT = 9222
_last_session_save: dict[str, float] = {}


async def _wait_bound(coro, sec: float, err_msg: str):
    """Await a coroutine with a hard timeout, raising ProviderError on stall."""
    try:
        return await asyncio.wait_for(coro, timeout=sec)
    except asyncio.TimeoutError as e:
        raise ProviderError(err_msg) from e


class _ProjectMentionFallback(Exception):
    """Raised when ChatGPT Projects or @ file mentions are unavailable so we fall back to direct upload."""


def load_selectors() -> dict:
    return json.loads(SELECTORS_FILE.read_text(encoding="utf-8"))


def pick_mention_index(texts: list[str | None], fname: str) -> int:
    """Choose the @-menu entry for `fname`. `None` marks a hidden/unreadable item.
    Strict token/boundary matching only (no raw substring fallback) to avoid false hits
    against unrelated files or GPTs in ChatGPT's @ menu.
    Priority: exact filename token > exact stem token. Returns -1 if none."""
    fname_l = (fname or "").strip().lower()
    stem_l = Path(fname_l).stem.lower()
    if not fname_l or not stem_l:
        return -1
    fname_re = re.compile(rf"(?<![\w.-]){re.escape(fname_l)}(?![\w.-])")
    stem_re = re.compile(rf"(?<![\w.-]){re.escape(stem_l)}(?![\w.-])")
    exact_stem = -1
    for i, raw in enumerate(texts):
        if raw is None:
            continue
        t = raw.lower()
        if fname_re.search(t):
            return i
        if exact_stem < 0 and stem_re.search(t):
            exact_stem = i
    return exact_stem


def find_browser_executable(preferred: str = "chrome") -> str | None:
    """Locate Chrome, Edge, or Chromium on Windows/macOS/Linux."""
    candidates: list[str] = []
    if sys.platform.startswith("win"):
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        chrome_paths = [
            rf"{pf}\Google\Chrome\Application\chrome.exe",
            rf"{pf86}\Google\Chrome\Application\chrome.exe",
            rf"{local}\Google\Chrome\Application\chrome.exe",
        ]
        edge_paths = [
            rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
            rf"{pf}\Microsoft\Edge\Application\msedge.exe",
        ]
        candidates = (edge_paths + chrome_paths) if preferred == "msedge" else (chrome_paths + edge_paths)
        for p in candidates:
            if p and Path(p).is_file():
                return p
    elif sys.platform == "darwin":
        for p in [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]:
            if Path(p).is_file():
                return p
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                return found

    # Fallback: Playwright's installed Chromium binary
    try:
        from playwright.sync_api import sync_playwright
        # Avoid launching sync_playwright inside asyncio loop; check common cache paths instead
    except Exception:
        pass
    for root in [
        Path("/opt/ms-playwright"),
        Path.home() / ".cache" / "ms-playwright",
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright",
    ]:
        if root.exists():
            for exe_name in ("chrome.exe", "chrome", "headless_shell"):
                matches = sorted(root.glob(f"chromium*/**/{exe_name}"), reverse=True)
                if matches:
                    return str(matches[0])
    return None


def list_chrome_profiles() -> list[dict]:
    """Read Chrome/Edge profile metadata (dir, display name, email) from Local State."""
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            candidates = [
                Path(local) / "Google" / "Chrome" / "User Data" / "Local State",
                Path(local) / "Microsoft" / "Edge" / "User Data" / "Local State",
            ]
    elif sys.platform == "darwin":
        candidates = [
            Path.home() / "Library" / "Application Support" / "Google" / "Chrome" / "Local State",
        ]
    else:
        candidates = [
            Path.home() / ".config" / "google-chrome" / "Local State",
            Path.home() / ".config" / "chromium" / "Local State",
        ]
    for ls in candidates:
        if not ls.is_file():
            continue
        try:
            data = json.loads(ls.read_text(encoding="utf-8"))
            cache = data.get("profile", {}).get("info_cache", {})
            if not isinstance(cache, dict):
                continue
            out = []
            for d, v in cache.items():
                if not isinstance(v, dict):
                    continue
                out.append({
                    "dir": str(d),
                    "name": str(v.get("name") or d),
                    "email": str(v.get("user_name") or ""),
                })
            out.sort(key=lambda x: (0 if x["email"] else 1, (x["email"] or x["name"]).lower()))
            return out
        except Exception:
            continue
    return []


def cdp_port_for(account: dict) -> int:
    if account.get("cdp_port"):
        return int(account["cdp_port"])
    return BASE_CDP_PORT + (int(account["id"]) % 500)


def _resolve_profile_dir(account: dict) -> Path:
    raw = account.get("profile_dir")
    if raw:
        p = Path(raw)
        if p.exists() or p.parent.exists():
            return p
    return PROFILES_DIR / f"acct_{account['id']}"


def has_saved_profile(account: dict) -> bool:
    profile = _resolve_profile_dir(account)
    return any(
        (profile / rel).is_file()
        for rel in ("Default/Network/Cookies", "Default/Cookies", "Network/Cookies")
    )


def session_state_path(profile: Path) -> Path:
    return profile / "session_state.json"


def has_session_backup(account: dict) -> bool:
    return session_state_path(_resolve_profile_dir(account)).is_file()


async def _save_session_state(context, profile: Path) -> bool:
    """Persist Playwright cookies + origins to session_state.json atomically."""
    try:
        profile.mkdir(parents=True, exist_ok=True)
        state = await context.storage_state()
        out = session_state_path(profile)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(out)
        return True
    except Exception:
        return False


async def _restore_session_state(context, profile: Path) -> bool:
    """Restore saved ChatGPT session cookies from session_state.json into browser context."""
    state_file = session_state_path(profile)
    if not state_file.is_file():
        return False
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        cookies = data.get("cookies") if isinstance(data, dict) else None
        if not isinstance(cookies, list) or not cookies:
            return False
        valid = [
            c for c in cookies
            if isinstance(c, dict) and c.get("name") is not None and c.get("value") is not None and (c.get("domain") or c.get("url"))
        ]
        if not valid:
            return False
        await context.add_cookies(valid)
        return True
    except Exception:
        return False


async def _read_page_session(page) -> dict:
    """Query ChatGPT's in-page session endpoint with browser cookies."""
    try:
        url = (page.url or "").lower()
        if "chatgpt.com" not in url:
            return {"status": None, "signed_in": False, "email": None, "name": None}
        res = await asyncio.wait_for(
            page.evaluate(
                """async () => {
                    try {
                        const r = await fetch('/api/auth/session', { credentials: 'include' });
                        if (!r.ok) return { status: r.status, data: null };
                        const data = await r.json();
                        return { status: r.status, data };
                    } catch (e) {
                        return { status: null, error: String(e), data: null };
                    }
                }"""
            ),
            timeout=10.0,
        )
        data = res.get("data") or {}
        user = data.get("user") or {}
        email = (user.get("email") or "").strip() or None
        name = (user.get("name") or "").strip() or None
        signed_in = bool(data.get("accessToken") or email)
        return {"status": res.get("status"), "signed_in": signed_in, "email": email, "name": name}
    except Exception:
        return {"status": None, "signed_in": False, "email": None, "name": None}


def _read_devtools_port(profile: Path) -> int | None:
    dt_file = profile / "DevToolsActivePort"
    if not dt_file.is_file():
        return None
    try:
        first = dt_file.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
        p = int(first)
        return p if 1024 <= p <= 65535 else None
    except Exception:
        return None


async def _cdp_alive(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.5) as h:
            r = await h.get(f"http://127.0.0.1:{port}/json/version")
            return r.status_code == 200
    except Exception:
        return False


_launch_sems: dict[int, asyncio.Semaphore] = {}


def _get_launch_sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = id(loop)
    sem = _launch_sems.get(key)
    if sem is None:
        if len(_launch_sems) > 8:
            _launch_sems.clear()
        sem = asyncio.Semaphore(2)
        _launch_sems[key] = sem
    return sem


async def ensure_browser_running(
    account: dict,
    settings: dict,
    open_url: str | None = None,
    headless: bool | None = None,
    background: bool | None = None,
) -> int:
    """Ensure Chrome/Edge is running with remote debugging for this account profile."""
    profile = _resolve_profile_dir(account)
    profile.mkdir(parents=True, exist_ok=True)

    active_port = _read_devtools_port(profile)
    if active_port and await _cdp_alive(active_port):
        return active_port

    port = cdp_port_for(account)
    if await _cdp_alive(port):
        return port

    async with _get_launch_sem():
        active_port = _read_devtools_port(profile)
        if active_port and await _cdp_alive(active_port):
            return active_port
        if await _cdp_alive(port):
            return port

        exe = find_browser_executable(str(settings.get("web_browser_channel", "chrome")))
        if not exe:
            raise ProviderError("مرورگر Chrome یا Edge روی سیستم پیدا نشد. لطفاً Chrome نصب کنید یا setup.bat را اجرا نمایید.")

        use_headless = bool(settings.get("web_headless", False)) if headless is None else headless
        use_bg = bool(settings.get("web_background_window", True)) if background is None else background
        args = [
            exe,
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1280,900",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling",
            "--disable-ipc-flooding-protection",
        ]
        if use_headless:
            args.append("--headless=new")
        elif use_bg:
            args.append("--start-minimized")
        if open_url is None:
            try:
                open_url = load_selectors().get("new_chat_url", "https://chatgpt.com/")
            except Exception:
                open_url = "https://chatgpt.com/"
        if open_url:
            args.append(open_url)

        kw: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform.startswith("win"):
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            if not use_headless and use_bg:
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 7  # SW_SHOWMINNOACTIVE
                kw["startupinfo"] = si
        else:
            kw["start_new_session"] = True
        subprocess.Popen(args, **kw)

        deadline = time.time() + 20
        while time.time() < deadline:
            if await _cdp_alive(port):
                return port
            ap = _read_devtools_port(profile)
            if ap and ap != port and await _cdp_alive(ap):
                return ap
            await asyncio.sleep(0.4)
    has_lock = any((profile / n).exists() for n in ("SingletonLock", "lockfile"))
    is_managed_profile = False
    try:
        profile.resolve().relative_to(PROFILES_DIR.resolve())
        is_managed_profile = True
    except Exception:
        is_managed_profile = False
    if has_lock and is_managed_profile and not settings.get("_retried_restart"):
        try:
            await restart_browser(account)
            retry_settings = dict(settings)
            retry_settings["_retried_restart"] = True
            return await ensure_browser_running(
                account,
                retry_settings,
                open_url=open_url,
                headless=headless,
                background=background,
            )
        except Exception:
            pass
    if has_lock:
        raise ProviderError(
            f"پروفایل «{account['name']}» هم‌اکنون در یک پنجره کروم بدون قابلیت اتصال باز است. "
            "همه پنجره‌های کروم مرتبط با این پروفایل را ببندید و دوباره دکمه «ورود دستی» را بزنید."
        )
    raise ProviderError(
        f"مرورگر روی پورت {port} آماده نشد. اگر پنجره کروم دیگری با همین پروفایل باز است آن را ببندید و دوباره تلاش کنید."
    )


class WebProvider(ChatGPTProvider):
    name = "web"
    _locks: dict[str, asyncio.Lock] = {}

    def __init__(self, account, settings):
        super().__init__(account, settings)
        if not account:
            raise AuthError("هیچ پروفایل مرورگری تعریف نشده است")
        self.profile = _resolve_profile_dir(account)
        self.sel = load_selectors()
        self._pw = None
        self._browser = None
        self._port: int | None = None
        self._last_email: str | None = None
        self._last_chat_url: str = ""
        self._last_mention_popover_seen: bool = False
        self._mention_popover_skip_until: float = 0.0

    async def _connect(self):
        """Attach Playwright over CDP to the account's running browser (launching if needed)."""
        port = await ensure_browser_running(self.account, self.settings)
        self._port = port
        if self._browser is not None:
            try:
                if self._browser.is_connected() and self._browser.contexts:
                    return self._browser.contexts[0]
            except Exception:
                pass
            await self.close()

        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=30000)
        if self._browser.contexts:
            return self._browser.contexts[0]
        return await self._browser.new_context(viewport={"width": 1280, "height": 900})

    async def close(self):
        # Disconnect Playwright cleanly without killing the user's open Chrome window.
        try:
            if self._pw:
                await asyncio.wait_for(self._pw.stop(), timeout=5.0)
        except Exception:
            pass
        finally:
            self._browser = None
            self._pw = None

    def _lock(self) -> asyncio.Lock:
        return self._locks.setdefault(str(self.profile), asyncio.Lock())

    # ---- page helpers ------------------------------------------------------
    async def _minimize_page_window(self, page) -> None:
        if not bool(self.settings.get("web_background_window", True)) or bool(self.settings.get("web_headless", False)):
            return
        cdp = None
        try:
            cdp = await page.context.new_cdp_session(page)
            win = await cdp.send("Browser.getWindowForTarget")
            win_id = (win or {}).get("windowId")
            if win_id is not None:
                await cdp.send(
                    "Browser.setWindowBounds",
                    {"windowId": win_id, "bounds": {"windowState": "minimized"}},
                )
        except Exception:
            pass
        finally:
            if cdp is not None:
                try:
                    await cdp.detach()
                except Exception:
                    pass

    async def _new_chat(self, temporary: bool | None = None):
        ctx = await self._connect()
        try:
            page = await _wait_bound(ctx.new_page(), 15.0, "ساخت تب جدید در کروم متوقف شد.")
        except Exception:
            await self.close()
            ctx = await self._connect()
            page = await _wait_bound(ctx.new_page(), 15.0, "ساخت تب جدید در کروم متوقف شد.")
        # Prune leaked extra tabs so Chrome stays fast and low-memory
        try:
            extras = [p for p in ctx.pages if p != page and not p.is_closed()]
            while len(extras) > 2:
                old_p = extras.pop(0)
                try:
                    await old_p.close()
                except Exception:
                    pass
        except Exception:
            pass
        await self._minimize_page_window(page)
        use_temp = bool(self.settings.get("web_temporary_chat", False)) if temporary is None else bool(temporary)
        url = self.sel["temporary_chat_url"] if use_temp else self.sel["new_chat_url"]
        try:
            for _nav_try in range(2):
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    break
                except Exception as _nav_err:
                    _ne_low = str(_nav_err).lower()
                    _is_net_blip = any(
                        m in _ne_low
                        for m in ("err_connection_reset", "err_connection_closed", "err_timed_out", "err_network_changed")
                    )
                    if _nav_try == 0 and _is_net_blip:
                        await page.wait_for_timeout(2000)
                        continue
                    raise
            deadline = time.time() + 30
            box_found = False
            tried_restore = False
            while time.time() < deadline:
                try:
                    await self._check_blockers(page)
                except AuthError:
                    if not tried_restore and session_state_path(self.profile).is_file():
                        tried_restore = True
                        if await _restore_session_state(ctx, self.profile):
                            await page.goto(url, wait_until="domcontentloaded", timeout=35000)
                            await page.wait_for_timeout(1200)
                            deadline = max(deadline, time.time() + 15)
                            continue
                    raise
                if await page.locator(self.sel["prompt_box"]).count():
                    box_found = True
                    break
                await page.wait_for_timeout(300)
            if not box_found:
                await self._check_blockers(page)
                await self._save_debug_screenshot(page, "no_prompt_box")
                raise ProviderError(
                    "کادر پرامپت ChatGPT پیدا نشد. مطمئن شوید در پنجره مرورگر این پروفایل وارد اکانت ChatGPT شده‌اید."
                )
            # Double-check user is actually signed in; if cookies were lost, try restoring from session_state.json
            sess = await _read_page_session(page)
            has_login_btn = bool(await page.locator(self.sel["login_button"]).count())
            need_login = False if sess.get("signed_in") is True else (
                has_login_btn or (sess.get("status") == 200 and not sess.get("signed_in"))
            )
            if need_login and not tried_restore and session_state_path(self.profile).is_file():
                tried_restore = True
                restored = await _restore_session_state(ctx, self.profile)
                if restored:
                    await page.goto(url, wait_until="domcontentloaded", timeout=35000)
                    await page.wait_for_timeout(1500)
                    sess = await _read_page_session(page)
                    has_login_btn = bool(await page.locator(self.sel["login_button"]).count())
                    need_login = False if sess.get("signed_in") is True else (
                        has_login_btn or (sess.get("status") == 200 and not sess.get("signed_in"))
                    )
            if need_login:
                raise AuthError("این پروفایل وارد ChatGPT نشده است. از بخش اکانت‌ها وارد ChatGPT شوید.")
            if sess.get("email"):
                self._last_email = sess["email"]
            if sess.get("signed_in"):
                p_key = str(self.profile)
                if (time.monotonic() - _last_session_save.get(p_key, 0.0)) >= 300.0:
                    if await _save_session_state(ctx, self.profile):
                        _last_session_save[p_key] = time.monotonic()
            await page.wait_for_timeout(250)
            return page
        except Exception:
            await self._safe_close_page(page)
            raise

    async def _save_debug_screenshot(self, page, tag: str) -> str | None:
        try:
            if page.is_closed():
                return None
            dbg = DATA_DIR / "debug"
            dbg.mkdir(parents=True, exist_ok=True)
            fname = f"web_{tag}_acct{self.account['id']}_{int(time.time())}.png"
            out = dbg / fname
            await page.screenshot(path=str(out), timeout=5000)
            shots = sorted(dbg.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in shots[30:]:
                old.unlink(missing_ok=True)
            return fname
        except Exception:
            return None

    async def _safe_close_page(self, page):
        try:
            # Never close the very last tab of the window, otherwise Chrome exits.
            if not page.is_closed() and len(page.context.pages) > 1:
                await asyncio.wait_for(page.close(), timeout=5.0)
        except Exception:
            pass

    async def _body_text(self, page) -> str:
        try:
            return (await asyncio.wait_for(page.inner_text("body", timeout=5000), timeout=10.0)).lower()
        except Exception:
            return ""

    async def _extract_last_assistant_text(self, page) -> str:
        """Read the latest assistant reply across both 2026 and legacy ChatGPT DOM structures."""
        asst_sel = self.sel.get(
            "assistant_message",
            "[data-markdown-text-style='assistant-message'], [data-dil-response], [data-content-search-unit-key$=':assistant'], [data-message-author-role=assistant]",
        )
        try:
            txt = await asyncio.wait_for(
                page.evaluate(
                    """(asstSel) => {
                        const primary = document.querySelectorAll(
                            '[data-markdown-text-style="assistant-message"], [data-dil-response], [data-message-author-role="assistant"]'
                        );
                        if (primary.length) {
                            return (primary[primary.length - 1].innerText || '').trim();
                        }
                        const fallback = document.querySelectorAll(asstSel);
                        if (fallback.length) {
                            let t = (fallback[fallback.length - 1].innerText || '').trim();
                            t = t.replace(/^ChatGPT said:\\s*/i, '').trim();
                            return t;
                        }
                        return '';
                    }""",
                    asst_sel,
                ),
                timeout=10.0,
            )
            return txt or ""
        except Exception:
            return ""

    async def _maybe_click_retry(self, page) -> bool:
        """Recover from transient ChatGPT 'Your account changed / Send your message again' Retry prompts."""
        try:
            retry = page.locator("button:has-text('Retry'), button:has-text('Try again')").first
            if await retry.count() and await retry.is_visible():
                body = await self._body_text(page)
                if any(m in body for m in ("account changed", "send your message again", "something went wrong", "error generating")):
                    await retry.click()
                    await page.wait_for_timeout(1200)
                    return True
        except Exception:
            pass
        return False

    async def _alert_and_last_reply_text(self, page) -> str:
        alert_sel = self.sel.get(
            "alert_containers",
            "[role='alert'], [data-testid*='toast'], [class*='toast'], [role='status'], [role='dialog'], [data-testid*='banner'], [data-testid*='limit']",
        )
        try:
            alerts = await asyncio.wait_for(
                page.evaluate(
                    """(alertSel) => {
                        const parts = [];
                        for (const el of document.querySelectorAll(alertSel)) {
                            const r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                            const visible = r ? (r.width > 0 && r.height > 0) : (el.offsetParent !== null);
                            if (!visible) continue;
                            const t = (el.innerText || '').trim();
                            if (t) parts.push(t);
                        }
                        return parts.join('\\n');
                    }""",
                    alert_sel,
                ),
                timeout=10.0,
            )
            last_reply = await self._extract_last_assistant_text(page)
            return f"{alerts}\n{last_reply}".strip().lower()
        except Exception:
            return ""

    def _match_policy_refusal(self, text: str) -> str | None:
        from ..pipeline import persian_nlp

        raw = text or ""
        low = raw.lower()
        norm_low = persian_nlp.normalize_persian(raw, zwnj_mode="space", strip_diacritics=True).lower()
        if not low.strip():
            return None
        markers = self.sel.get("policy_refusal_markers") or [
            "content policy",
            "usage policies",
            "safety guidelines",
            "content guidelines",
            "violates our",
            "against our policies",
            "doesn't follow our content",
            "does not follow our content",
            "can't generate this image",
            "cannot generate this image",
            "unable to generate this image",
            "can't create this image",
            "cannot create this image",
            "unable to create this image",
            "i can't fulfill this request",
            "i cannot fulfill this request",
            "سیاست محتوا",
            "سیاست‌های محتوا",
            "قوانین محتوا",
            "خط‌مشی محتوا",
            "قوانین ایمنی ما",
            "سیاست‌های ایمنی",
            "خط‌مشی ایمنی",
            "مغایر با قوانین محتوا",
            "مغایر با قوانین ما",
            "مغایر با خط‌مشی",
            "قادر به ساخت این تصویر نیستم",
            "نمی‌توانم این تصویر را بسازم",
            "امکان ساخت این تصویر وجود ندارد",
        ]
        for s in markers:
            idx = low.find(s.lower())
            if idx != -1:
                return raw[max(0, idx - 40): idx + 180].replace("\n", " ").strip()
            s_norm = persian_nlp.normalize_persian(s, zwnj_mode="space", strip_diacritics=True).lower()
            n_idx = norm_low.find(s_norm)
            if n_idx != -1:
                return raw[max(0, n_idx - 40): n_idx + 180].replace("\n", " ").strip()
        return None

    def _match_transient_upload_error(self, text: str) -> str | None:
        raw = text or ""
        low = raw.lower()
        if not low.strip():
            return None
        markers = (
            "trouble processing uploads",
            "having trouble processing",
            "failed to upload",
            "error uploading",
            "unable to upload",
            "unable to process upload",
            "something went wrong while uploading",
            "upload failed",
            "could not upload",
            "couldn't upload",
        )
        for s in markers:
            idx = low.find(s)
            if idx != -1:
                start = idx
                end = min(len(raw), idx + 140)
                if start > 0:
                    ws = raw.rfind(" ", max(0, start - 35), start)
                    if ws != -1:
                        start = ws + 1
                snip = raw[start:end].replace("\n", " ").strip()
                # Collapse repeated whitespace and trim trailing partial repetition
                snip = re.sub(r"\s+", " ", snip)
                return snip[:160].strip()
        if "something went wrong" in low and "try again later" in low:
            idx = low.find("something went wrong")
            snip = re.sub(r"\s+", " ", raw[idx: min(len(raw), idx + 140)].replace("\n", " ")).strip()
            return snip[:160].strip()
        return None

    def _is_generating_image_status(self, reply_text: str) -> bool:
        low = (reply_text or "").strip().lower()
        if not low or len(low) >= 160:
            return False
        markers = (
            "creating image",
            "generating image",
            "getting started",
            "creating your image",
            "making image",
            "در حال ساخت تصویر",
            "در حال تولید تصویر",
        )
        return any(m in low for m in markers)

    async def _has_pending_image_preview(self, page) -> bool:
        try:
            res = await asyncio.wait_for(
                page.evaluate(
                    """() => {
                        const asstSel = '[data-message-author-role="assistant"], [data-content-search-unit-key$=":assistant"], [data-dil-response], [data-markdown-text-style="assistant-message"]';
                        const nodes = document.querySelectorAll(asstSel);
                        if (!nodes.length) return false;
                        const last = nodes[nodes.length - 1];
                        if (last.querySelector('[role="progressbar"], .animate-spin, [data-testid*="image-gen"]')) return true;
                        for (const im of last.querySelectorAll('img')) {
                            if (!im.complete) return true;
                            let cur = im;
                            for (let depth = 0; cur && depth < 4; depth++) {
                                const st = getComputedStyle(cur);
                                if (parseFloat(st.opacity || '1') < 0.9) return true;
                                const flt = (st.filter || '');
                                const m = flt.match(/blur\\((\\d+(?:\\.\\d+)?)px\\)/);
                                if (m && parseFloat(m[1]) > 1) return true;
                                cur = cur.parentElement;
                            }
                        }
                        return false;
                    }"""
                ),
                timeout=5.0,
            )
            return res is True
        except Exception:
            return False

    def _match_rate_limit(self, text: str) -> str | None:
        from ..pipeline import persian_nlp

        raw = text or ""
        low = raw.lower()
        norm_low = persian_nlp.normalize_persian(raw, zwnj_mode="space", strip_diacritics=True).lower()
        for s in self.sel["rate_limit_markers"]:
            idx = low.find(s.lower())
            if idx != -1:
                return raw[max(0, idx - 40): idx + 180].replace("\n", " ").strip()
            s_norm = persian_nlp.normalize_persian(s, zwnj_mode="space", strip_diacritics=True).lower()
            n_idx = norm_low.find(s_norm)
            if n_idx != -1:
                return raw[max(0, n_idx - 40): n_idx + 180].replace("\n", " ").strip()
        return None

    async def _check_blockers(self, page, *, check_policy_refusal: bool = True):
        if page.is_closed():
            raise ProviderError("پنجره یا تب مرورگر بسته شد. لطفاً هنگام اجرای صف پنجره کروم را نبندید.")
        cur_url = (page.url or "").lower()
        if "auth.openai.com" in cur_url or "/auth/login" in cur_url:
            raise AuthError("این پروفایل وارد ChatGPT نشده است. از تنظیمات ← اکانت‌ها دکمه «ورود دستی» را بزنید و یک‌بار وارد شوید.")
        try:
            title = (await page.title()).lower()
        except Exception as e:
            raise ProviderError("ارتباط با تب مرورگر قطع شد (ممکن است پنجره بسته شده باشد).") from e
        body = await self._body_text(page)
        for s in self.sel["bot_check_markers"]:
            if s.lower() in title or s.lower() in body:
                raise BotCheckError("ChatGPT تأیید انسانی (CAPTCHA) خواست. لطفاً در پنجره مرورگر دستی انجام دهید و ادامه دهید.")
        for frame_sel in self.sel["bot_check_frames"]:
            if await page.locator(frame_sel).count():
                raise BotCheckError("ChatGPT تأیید انسانی (CAPTCHA) خواست. لطفاً در پنجره مرورگر دستی انجام دهید.")
        if await page.locator(self.sel["login_button"]).count() and not await page.locator(self.sel["prompt_box"]).count():
            raise AuthError("این پروفایل وارد ChatGPT نشده است. از تنظیمات ← اکانت‌ها دکمه «ورود دستی» را بزنید و یک‌بار وارد شوید.")
        # Check policy refusal in latest assistant reply BEFORE rate-limit markers so Persian
        # policy refusals never trigger 30m rate-limit cooldowns across accounts.
        # Skip during text/decoupage generation where valid story JSON may discuss rules/policies.
        if check_policy_refusal:
            last_reply = await self._extract_last_assistant_text(page)
            refusal = self._match_policy_refusal(last_reply)
            if refusal:
                raise PolicyRefusalError(f"رد درخواست به دلیل قوانین محتوا: {refusal}")
        # Scan only alerts/toasts and the latest assistant message (never user prompt or old sidebar)
        scoped = await self._alert_and_last_reply_text(page)
        # Transient upload server hiccups often say "try again later" — classify as ProviderError,
        # NOT a 30-minute RateLimitError, so healthy accounts aren't falsely locked out.
        up_err = self._match_transient_upload_error(scoped)
        if up_err:
            raise ProviderError(f"خطای موقت آپلود در ChatGPT: {up_err}")
        snippet = self._match_rate_limit(scoped)
        if snippet:
            raise RateLimitError(f"محدودیت ChatGPT: {snippet}")

    async def _find_file_input(self, page, multi: bool = False):
        selectors: list[str] = []
        if multi:
            selectors.extend([
                "form input[type=file][multiple][accept*='image']",
                "input[type=file][multiple][accept*='image']",
                "form input[type=file][multiple]",
                "input[type=file][multiple]",
            ])
        selectors.extend([
            "form input[type=file][accept*='image']",
            self.sel.get("file_input_image", "input[type=file][accept*='image']"),
            "form input[type=file]",
            self.sel["file_input"],
        ])
        for sel in selectors:
            loc = page.locator(sel)
            if await loc.count() > 0:
                return loc.first
        return None

    async def _safe_set_files(self, inp, files, timeout_ms: int = 15000):
        try:
            await inp.set_input_files(files, timeout=timeout_ms)
        except TypeError:
            await inp.set_input_files(files)

    async def _safe_click(self, loc, timeout_ms: int = 10000):
        try:
            await loc.click(timeout=timeout_ms)
        except TypeError:
            await loc.click()

    async def _set_input_files(self, page, inp, valid: list[str]):
        is_multi = False
        try:
            is_multi = bool(await inp.evaluate("el => !!el.multiple"))
        except Exception:
            pass
        if is_multi and len(valid) > 2:
            # Upload in gentle chunks of 2 to avoid ChatGPT transient upload-processing errors
            for i in range(0, len(valid), 2):
                if i > 0:
                    await self._check_blockers(page, check_policy_refusal=False)
                    inp = await self._find_file_input(page, multi=True) or inp
                await self._safe_set_files(inp, valid[i: i + 2])
                if i + 2 < len(valid):
                    await page.wait_for_timeout(350)
        elif is_multi or len(valid) <= 1:
            await self._safe_set_files(inp, valid)
        else:
            for fpath in valid:
                await self._safe_set_files(inp, fpath)
                await page.wait_for_timeout(500)

    async def _count_composer_attachments(self, page) -> int:
        try:
            n = await asyncio.wait_for(
                page.evaluate(
                    """() => {
                        const form = document.querySelector('form');
                        if (!form) return 0;
                        const tiles = form.querySelectorAll(
                            '[data-testid*="attachment"], [data-testid*="file-tile"], [data-testid*="file-chip"], [data-testid*="upload"]'
                        );
                        if (tiles.length > 0) {
                            let cnt = 0;
                            for (const el of tiles) {
                                const r = el.getBoundingClientRect();
                                if (r.width >= 10 && r.height >= 10) cnt++;
                            }
                            if (cnt > 0) return cnt;
                        }
                        const rmBtns = form.querySelectorAll(
                            'button[aria-label*="Remove"], button[aria-label*="remove"], button[aria-label*="حذف"]'
                        );
                        if (rmBtns.length > 0) {
                            let cnt = 0;
                            for (const el of rmBtns) {
                                const r = el.getBoundingClientRect();
                                if (r.width >= 10 && r.height >= 10) cnt++;
                            }
                            if (cnt > 0) return cnt;
                        }
                        const imgs = form.querySelectorAll('img');
                        let cnt = 0;
                        for (const el of imgs) {
                            const s = el.currentSrc || el.src || '';
                            if (
                                s.startsWith('blob:') ||
                                s.startsWith('data:') ||
                                s.includes('oaiusercontent') ||
                                s.includes('estuary') ||
                                s.includes('backend-api/files')
                            ) {
                                const r = el.getBoundingClientRect();
                                if (r.width >= 20 && r.height >= 20) cnt++;
                            }
                        }
                        if (cnt > 0) return cnt;
                        const bgs = form.querySelectorAll('[style*="background-image"]');
                        for (const el of bgs) {
                            const bg = el.style && el.style.backgroundImage ? el.style.backgroundImage : '';
                            if (bg.includes('blob:') || bg.includes('oaiusercontent') || bg.includes('estuary')) {
                                const r = el.getBoundingClientRect();
                                if (r.width >= 24 && r.height >= 24) cnt++;
                            }
                        }
                        return cnt;
                    }"""
                ),
                timeout=5.0,
            )
            if isinstance(n, bool) or not isinstance(n, (int, float)):
                return -1
            return int(n)
        except Exception:
            return -1

    async def _wait_upload_idle(self, page, timeout_sec: float = 25.0):
        await page.wait_for_timeout(500)
        deadline = time.time() + timeout_sec
        still_uploading = False
        while time.time() < deadline:
            await self._check_blockers(page, check_policy_refusal=False)
            try:
                uploading = bool(
                    await asyncio.wait_for(
                        page.evaluate(
                            """() => {
                                const form = document.querySelector('form');
                                if (!form) return false;
                                const busyNodes = form.querySelectorAll('[role="progressbar"], [aria-busy="true"], .animate-spin');
                                for (const el of busyNodes) {
                                    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                                    if (!r || (r.width > 0 && r.height > 0)) return true;
                                }
                                return false;
                            }"""
                        ),
                        timeout=5.0,
                    )
                )
            except Exception:
                uploading = False
            still_uploading = uploading
            if not uploading:
                break
            await page.wait_for_timeout(400)
        if still_uploading:
            await self._save_debug_screenshot(page, "upload_stalled")
            raise ProviderError("آپلود تصاویر رفرنس در ChatGPT بیش از حد طول کشید و متوقف شد.")
        await page.wait_for_timeout(350)

    async def _attach_files_once(self, page, valid: list[str]):
        inp = await self._find_file_input(page, multi=len(valid) > 1)
        if inp is not None:
            await self._set_input_files(page, inp, valid)
            return
        attach_sel = self.sel.get("attach_button", "[data-testid=composer-plus-btn], button[aria-label*='Attach']")
        btn = page.locator(attach_sel).first
        if not await btn.count():
            await self._save_debug_screenshot(page, "no_file_input")
            raise ProviderError("دکمه یا ورودی آپلود تصویر در صفحه ChatGPT پیدا نشد.")
        try:
            async with page.expect_file_chooser(timeout=4000) as fc_info:
                await self._safe_click(btn, timeout_ms=8000)
            fc = await fc_info.value
            await fc.set_files(valid)
            return
        except Exception:
            pass
        menu_sel = (
            "[role='menuitem']:has-text('Add photos'), "
            "[role='menuitem']:has-text('Upload'), "
            "[role='menuitem']:has-text('افزودن عکس'), "
            "button:has-text('Add photos & files')"
        )
        menu_item = page.locator(menu_sel).first
        try:
            if await menu_item.count() and await menu_item.is_visible():
                async with page.expect_file_chooser(timeout=5000) as fc_info:
                    await self._safe_click(menu_item, timeout_ms=8000)
                fc = await fc_info.value
                await fc.set_files(valid)
                return
        except Exception:
            pass
        inp = await self._find_file_input(page, multi=len(valid) > 1)
        if inp is None:
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            await self._save_debug_screenshot(page, "no_file_input")
            raise ProviderError("ورودی آپلود تصاویر رفرنس پیدا نشد.")
        await self._set_input_files(page, inp, valid)

    async def _upload_files_inner(self, page, valid: list[str]):
        before_att = await self._count_composer_attachments(page)
        await self._attach_files_once(page, valid)
        await self._wait_upload_idle(page)

        if before_att >= 0:
            after_att = await self._count_composer_attachments(page)
            if 0 <= after_att <= before_att:
                await page.wait_for_timeout(700)
                after_att = await self._count_composer_attachments(page)
            if 0 <= after_att <= before_att:
                # One retry when composer silently dropped the attachment
                await self._attach_files_once(page, valid)
                await self._wait_upload_idle(page)
                after_att = await self._count_composer_attachments(page)
                if 0 <= after_att <= before_att:
                    await self._save_debug_screenshot(page, "upload_not_attached")
                    raise ProviderError("تصویر رفرنس در کادر ChatGPT پیوست نشد.")

    async def _upload_files(self, page, files: list[str]):
        valid = [str(f) for f in files if f and Path(f).is_file()]
        if not valid:
            return
        await _wait_bound(
            self._upload_files_inner(page, valid),
            75.0,
            "مرحله آپلود تصاویر رفرنس در ChatGPT قفل شد.",
        )

    async def _send(self, page, text: str, files: list[str] | None = None):
        if files:
            await self._upload_files(page, files)

        box = page.locator(self.sel["prompt_box"]).first
        await self._safe_click(box, timeout_ms=10000)
        await page.wait_for_timeout(200)
        # Clear any leftover text, then try fast clipboard paste (with insert_text fallback)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
        norm_text = text.replace("\r\n", "\n")
        pasted = False
        try:
            await box.evaluate(
                """(el, val) => {
                    el.focus();
                    const dt = new DataTransfer();
                    dt.setData('text/plain', val);
                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                }""",
                norm_text,
            )
            await page.wait_for_timeout(300)
            cur = (await box.inner_text()).strip()
            pasted = len(cur) >= max(1, int(len(norm_text.strip()) * 0.5))
        except Exception:
            pasted = False
        if not pasted:
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Backspace")
            lines = norm_text.split("\n")
            for idx, line in enumerate(lines):
                if line:
                    await page.keyboard.insert_text(line)
                if idx < len(lines) - 1:
                    await page.keyboard.press("Shift+Enter")
            await page.wait_for_timeout(400)
        try:
            cur = (await box.inner_text()).strip()
        except Exception:
            cur = ""
        if not cur:
            try:
                await box.fill(norm_text)
                await page.wait_for_timeout(400)
            except Exception:
                pass

        user_sel = self.sel.get(
            "user_message",
            "[data-user-message-bubble='true'], [data-content-search-unit-key$=':user'], [data-message-author-role=user]",
        )
        before_user = await page.locator(user_sel).count()
        send = page.locator(self.sel["send_button"]).first
        clicked = False
        deadline = time.time() + 35
        while time.time() < deadline:
            await self._check_blockers(page, check_policy_refusal=False)
            if await send.count() and await send.is_enabled():
                await self._safe_click(send, timeout_ms=10000)
                clicked = True
                break
            await page.wait_for_timeout(1000)
        if not clicked:
            await page.keyboard.press("Enter")

        # Confirm ChatGPT actually accepted the prompt (box cleared / stop button / user message added)
        confirm_deadline = time.time() + 15
        while time.time() < confirm_deadline:
            if await page.locator(self.sel["stop_button"]).count():
                return
            if await page.locator(user_sel).count() > before_user:
                return
            try:
                if not (await box.inner_text()).strip():
                    return
            except Exception:
                return
            await page.wait_for_timeout(500)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(2000)
        if await page.locator(self.sel["stop_button"]).count():
            return
        if await page.locator(user_sel).count() > before_user:
            return
        try:
            if not (await box.inner_text()).strip():
                return
        except Exception:
            return
        raise ProviderError("ارسال پرامپت در ChatGPT تأیید نشد.")

    async def _wait_done(self, page, timeout: float):
        """Wait until the assistant finishes streaming and text length stabilizes."""
        deadline = time.time() + timeout
        saw_stop = False
        stable_ticks = 0
        last_len = -1
        retries_clicked = 0
        start_t = time.time()
        await page.wait_for_timeout(1500)
        while time.time() < deadline:
            await self._check_blockers(page, check_policy_refusal=False)
            has_stop = await page.locator(self.sel["stop_button"]).count() > 0
            if has_stop:
                saw_stop = True
                stable_ticks = 0
            else:
                if retries_clicked < 2 and await self._maybe_click_retry(page):
                    retries_clicked += 1
                    stable_ticks = 0
                    last_len = -1
                    continue
                cur_text = await self._extract_last_assistant_text(page)
                cur_len = len(cur_text.strip())
                if cur_len > 0:
                    if cur_len == last_len:
                        stable_ticks += 1
                    else:
                        stable_ticks = 0
                    last_len = cur_len
                    if stable_ticks >= 2 or (saw_stop and stable_ticks >= 1):
                        return
                if saw_stop and (time.time() - start_t) > 15 and cur_len > 0:
                    return
            await page.wait_for_timeout(1500)
        dbg = await self._save_debug_screenshot(page, "text_timeout")
        raise ProviderError("پاسخ ChatGPT در زمان مقرر تمام نشد" + (f" (اسکرین‌شات: {dbg})" if dbg else ""))

    async def _find_generated_image(
        self,
        page,
        exclude_srcs: set[str] | None = None,
        min_asst_count: int = 0,
    ) -> dict | None:
        try:
            return await asyncio.wait_for(
                page.evaluate(
                    """(opts) => {
                        const excluded = new Set(opts.exclude || []);
                        const excludedIds = new Set();
                        for (const u of excluded) {
                            const m = String(u || '').match(/[?&]id=([^&]+)/);
                            if (m && m[1]) excludedIds.add(m[1]);
                        }
                        const minAsst = Number(opts.minAsst || 0);
                        const asstSel = '[data-message-author-role="assistant"], [data-content-search-unit-key$=":assistant"], [data-dil-response], [data-markdown-text-style="assistant-message"], [data-turn="assistant"], article[data-turn="assistant"]';
                        const userOrChromeSel = '[data-message-author-role="user"], [data-user-message-bubble="true"], [data-content-search-unit-key$=":user"], [data-turn="user"], article[data-turn="user"], [data-testid*="user-message"], [data-testid*="attachment"], [data-testid*="file-tile"], form, nav, aside, header';
                        const asstNodes = minAsst > 0 ? Array.from(document.querySelectorAll(asstSel)) : [];
                        const oldAsst = minAsst > 0 ? new Set(asstNodes.slice(0, minAsst)) : new Set();
                        const imgs = Array.from(document.querySelectorAll('img'));
                        let last = null;
                        for (const img of imgs) {
                            if (img.closest(userOrChromeSel)) continue;
                            const curSrc = img.currentSrc || img.src || '';
                            if (!curSrc || excluded.has(curSrc) || (img.src && excluded.has(img.src))) continue;
                            const idMatch = curSrc.match(/[?&]id=([^&]+)/);
                            if (idMatch && idMatch[1] && excludedIds.has(idMatch[1])) continue;
                            const owner = img.closest(asstSel);
                            // STRICT: never accept any image outside an assistant response container
                            if (!owner) continue;
                            if (oldAsst.size > 0 && oldAsst.has(owner)) continue;
                            if (!img.complete || img.naturalWidth < 256 || img.naturalHeight < 256) continue;
                            // Skip assistant turns that are still displaying an active upload/generation spinner
                            const spinners = owner.querySelectorAll('[role="progressbar"], .animate-spin');
                            let ownerBusy = false;
                            for (const sp of spinners) {
                                const sr = sp.getBoundingClientRect();
                                if (sr.width > 0 && sr.height > 0) {
                                    ownerBusy = true;
                                    break;
                                }
                            }
                            if (ownerBusy) continue;
                            const rect = img.getBoundingClientRect();
                            let obscured = false;
                            let cur = img;
                            for (let depth = 0; cur && depth < 7; depth++) {
                                const st = getComputedStyle(cur);
                                if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.9) {
                                    obscured = true;
                                    break;
                                }
                                const blurMatch = (st.filter || '').match(/blur\\((\\d+(?:\\.\\d+)?)px\\)/);
                                if (blurMatch && parseFloat(blurMatch[1]) > 1) {
                                    obscured = true;
                                    break;
                                }
                                cur = cur.parentElement;
                            }
                            if (obscured) continue;
                            const smallBoxOk = img.naturalWidth >= 384 && img.naturalHeight >= 256;
                            if ((rect.width < 100 || rect.height < 100) && !smallBoxOk) continue;
                            last = { src: curSrc, width: img.naturalWidth, height: img.naturalHeight };
                        }
                        return last;
                    }""",
                    {"exclude": list(exclude_srcs or []), "minAsst": int(min_asst_count or 0)},
                ),
                timeout=10.0,
            )
        except Exception:
            return None

    # ---- interface ---------------------------------------------------------
    def _is_disconnect_err(self, e: Exception) -> bool:
        msg = str(e).lower()
        return any(k in msg for k in ("target page, context or browser has been closed", "connection closed", "browser has been closed", "target closed"))

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        valid_imgs = [str(p) for p in (image_paths or []) if p and Path(p).is_file()]
        use_temp = False if valid_imgs else bool(self.settings.get("web_temporary_chat", False))
        async with self._lock():
            page = await self._new_chat(temporary=use_temp)
            try:
                await self._send(page, f"{system}\n\n---\n\n{user}", files=valid_imgs or None)
                await self._wait_done(page, 600)
                reply = await self._extract_last_assistant_text(page)
                if not reply.strip():
                    if await self._maybe_click_retry(page):
                        await self._wait_done(page, 600)
                        reply = await self._extract_last_assistant_text(page)
                    else:
                        await page.wait_for_timeout(2000)
                        reply = await self._extract_last_assistant_text(page)
                if not reply.strip():
                    await self._check_blockers(page)
                    await self._save_debug_screenshot(page, "empty_reply")
                    raise ProviderError("پاسخی از ChatGPT دریافت نشد")
                return reply
            except asyncio.CancelledError:
                raise
            except (AuthError, BotCheckError, RateLimitError, ProviderError):
                raise
            except Exception as e:
                if self._is_disconnect_err(e):
                    await self.close()
                    raise ProviderError("اتصال با پنجره کروم قطع شد؛ اتصال مجدد برقرار می‌شود.") from e
                raise ProviderError(f"خطای مرورگر ChatGPT: {str(e)[:280]}") from e
            finally:
                await self._safe_close_page(page)

    def _log_project_note(self, msg: str) -> None:
        fn = self.settings.get("_log_fn") if isinstance(self.settings, dict) else None
        if callable(fn):
            try:
                fn(msg)
            except Exception:
                pass

    async def _move_caret_to_end(self, box) -> None:
        try:
            await box.evaluate(
                """(el) => {
                    el.focus();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    range.collapse(false);
                    const sel = window.getSelection();
                    if (sel) {
                        sel.removeAllRanges();
                        sel.addRange(range);
                    }
                }"""
            )
        except Exception:
            try:
                await box.click()
            except Exception:
                pass

    async def _try_mention_file(self, page, box, fname: str, timeout_sec: float = 2.8) -> bool:
        """Type @<stem> into the prompt box, inspect ChatGPT's mention popover for `fname`,
        click the matching option if present, verify a chip was attached (or @<stem> replaced),
        or cleanly erase only the typed @<stem>."""
        self._last_mention_popover_seen = False
        stem = Path(fname).stem
        pop_sel = self.sel.get(
            "mention_popover_items",
            "[role='listbox'] [role='option'], [role='menu'] [role='menuitem'], "
            "[data-radix-popper-content-wrapper] [role='option'], [data-radix-popper-content-wrapper] button, "
            "[data-testid*='mention'] button, [data-testid*='typeahead'] [role='option'], [cmdk-item]",
        )
        chip_js = (
            "() => document.querySelectorAll("
            "\"form [data-testid*='attachment'], form [data-testid*='file'], "
            "[contenteditable] [contenteditable='false'], [contenteditable] span[data-mention], [contenteditable] img\""
            ").length"
        )
        try:
            before_chips = int(await page.evaluate(chip_js))
        except Exception:
            before_chips = 0
        await self._move_caret_to_end(box)
        await page.keyboard.type("@", delay=15)
        await page.wait_for_timeout(180)
        if stem:
            await page.keyboard.type(stem, delay=0)

        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            items = page.locator(pop_sel)
            cnt = 0
            try:
                cnt = await items.count()
            except Exception:
                cnt = 0
            if cnt > 0:
                self._last_mention_popover_seen = True
                texts: list[str | None] = []
                try:
                    raw_texts = await items.evaluate_all(
                        """els => els.slice(0, 20).map(el => {
                            const r = el.getBoundingClientRect();
                            const st = getComputedStyle(el);
                            if (r.width === 0 || r.height === 0 || st.visibility === 'hidden' || st.display === 'none') return null;
                            const img = el.querySelector('img');
                            return [
                                el.innerText || '',
                                el.getAttribute('title') || '',
                                el.getAttribute('aria-label') || '',
                                img ? (img.getAttribute('alt') || '') : ''
                            ].join(' ').trim();
                        })"""
                    )
                    if isinstance(raw_texts, list):
                        texts = raw_texts
                except Exception:
                    for i in range(min(cnt, 20)):
                        item = items.nth(i)
                        try:
                            if not await item.is_visible():
                                texts.append(None)
                                continue
                            texts.append(await item.inner_text())
                        except Exception:
                            texts.append(None)
                chosen_idx = pick_mention_index(texts, fname)
                if chosen_idx >= 0:
                    try:
                        await items.nth(chosen_idx).click()
                        # Verify chip attachment or replacement of trailing raw `@<stem>`
                        target_tok = f"@{stem}".lower()
                        verify_deadline = time.time() + 0.9
                        verified = False
                        while time.time() < verify_deadline:
                            await page.wait_for_timeout(120)
                            try:
                                after_chips = int(await page.evaluate(chip_js))
                            except Exception:
                                after_chips = before_chips
                            if after_chips > before_chips:
                                verified = True
                                break
                            try:
                                box_txt = (await box.inner_text()).strip().lower()
                            except Exception:
                                box_txt = target_tok
                            if stem and not box_txt.endswith(target_tok):
                                verified = True
                                break
                        if verified:
                            await page.keyboard.type(" ", delay=10)
                            return True
                    except Exception:
                        pass
            await page.wait_for_timeout(200)

        # Dismiss popover and cleanly remove ONLY the trailing `@<stem>` text range
        # in ProseMirror/DOM (handles split text nodes & preserves earlier mention chips),
        # using native execCommand('delete') so ProseMirror updates its internal EditorState,
        # and falling back to Backspaces if the trailing `@<stem>` remains.
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(100)
        except Exception:
            pass
        erased_dom = False
        try:
            erased_dom = bool(
                await box.evaluate(
                    """(el, target) => {
                        if (!target) return false;
                        el.focus();
                        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                        const nodes = [];
                        let n;
                        while ((n = walker.nextNode())) {
                            if (n.nodeValue) nodes.push(n);
                        }
                        if (!nodes.length) return false;
                        let acc = '';
                        let startNode = null;
                        let startOffset = 0;
                        let endNode = null;
                        let endOffset = 0;
                        for (let i = nodes.length - 1; i >= 0; i--) {
                            const node = nodes[i];
                            const val = node.nodeValue || '';
                            if (!endNode) {
                                const trimmed = val.replace(/\\s+$/, '');
                                if (!trimmed) continue;
                                endNode = node;
                                endOffset = trimmed.length;
                                acc = trimmed;
                            } else {
                                acc = val + acc;
                            }
                            if (acc.endsWith(target)) {
                                const extra = acc.length - target.length;
                                startNode = node;
                                startOffset = extra;
                                break;
                            }
                            if (acc.length >= target.length) break;
                        }
                        if (!startNode || !endNode) return false;
                        const range = document.createRange();
                        range.setStart(startNode, startOffset);
                        range.setEnd(endNode, endOffset);
                        const sel = window.getSelection();
                        if (sel) {
                            sel.removeAllRanges();
                            sel.addRange(range);
                        }
                        let deleted = false;
                        try {
                            deleted = Boolean(document.execCommand && document.execCommand('delete', false));
                        } catch (e) {
                            deleted = false;
                        }
                        const afterExec = (el.innerText || el.textContent || '').trimEnd();
                        if (deleted && !afterExec.endsWith(target)) {
                            return true;
                        }
                        range.deleteContents();
                        if (sel) {
                            sel.removeAllRanges();
                            range.collapse(true);
                            sel.addRange(range);
                        }
                        el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'deleteContentBackward' }));
                        const afterFallback = (el.innerText || el.textContent || '').trimEnd();
                        return !afterFallback.endsWith(target);
                    }""",
                    f"@{stem}",
                )
            )
            if erased_dom:
                await page.wait_for_timeout(80)
        except Exception:
            erased_dom = False
        if not erased_dom:
            try:
                await self._move_caret_to_end(box)
                for _ in range(len(stem) + 1):
                    await page.keyboard.press("Backspace")
                await page.wait_for_timeout(100)
            except Exception:
                pass
        return False

    async def _send_after_mentions(
        self,
        page,
        box,
        text: str,
        extra_files: list[str] | None = None,
    ) -> None:
        """Upload any missing files without clearing existing @ mention chips, append prompt, and send."""
        if extra_files:
            await self._upload_files(page, extra_files)

        await self._move_caret_to_end(box)
        await page.keyboard.press("Shift+Enter")
        norm_text = text.replace("\r\n", "\n")
        try:
            before_paste_len = len((await box.inner_text()).strip())
        except Exception:
            before_paste_len = 0
        pasted = False
        paste_delta = 0
        try:
            await box.evaluate(
                """(el, val) => {
                    el.focus();
                    const dt = new DataTransfer();
                    dt.setData('text/plain', val);
                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                }""",
                norm_text,
            )
            await page.wait_for_timeout(300)
            cur = (await box.inner_text()).strip()
            paste_delta = len(cur) - before_paste_len
            pasted = paste_delta >= max(1, int(len(norm_text.strip()) * 0.4))
        except Exception:
            pasted = False
        if not pasted and paste_delta <= 10:
            lines = norm_text.split("\n")
            for idx, line in enumerate(lines):
                if line:
                    await page.keyboard.insert_text(line)
                if idx < len(lines) - 1:
                    await page.keyboard.press("Shift+Enter")
            await page.wait_for_timeout(400)

        user_sel = self.sel.get(
            "user_message",
            "[data-user-message-bubble='true'], [data-content-search-unit-key$=':user'], [data-message-author-role=user]",
        )
        before_user = await page.locator(user_sel).count()
        send = page.locator(self.sel["send_button"]).first
        clicked = False
        deadline = time.time() + 35
        while time.time() < deadline:
            await self._check_blockers(page, check_policy_refusal=False)
            if await send.count() and await send.is_enabled():
                await self._safe_click(send, timeout_ms=10000)
                clicked = True
                break
            await page.wait_for_timeout(1000)
        if not clicked:
            await page.keyboard.press("Enter")

        confirm_deadline = time.time() + 15
        while time.time() < confirm_deadline:
            if await page.locator(self.sel["stop_button"]).count():
                return
            if await page.locator(user_sel).count() > before_user:
                return
            await page.wait_for_timeout(500)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(2000)
        if await page.locator(self.sel["stop_button"]).count():
            return
        if await page.locator(user_sel).count() > before_user:
            return
        raise ProviderError("ارسال پرامپت در ChatGPT تأیید نشد.")

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        from .. import db as _db, skill_loader

        self._last_chat_url = ""
        timeout = float(self.settings.get("web_image_timeout_sec", 300))
        tw = self.settings.get("target_width")
        th = self.settings.get("target_height")
        ar = (self.settings.get("aspect_ratio") or "").strip()
        full_prompt = prompt
        if ar and ar != "16:9":
            if ar == "custom" and tw and th:
                dim_hint = f"{tw}x{th}"
            else:
                dim_hint = f"{ar} ({tw}x{th})" if (tw and th) else ar
            full_prompt = f"{prompt}\n\n[Image Aspect Ratio: {dim_hint}]"

        project_id = self.settings.get("project_id")
        project_name = (self.settings.get("project_name") or "").strip()
        english_slug = (self.settings.get("english_slug") or "").strip()

        # One-off edit target & optional continuity (raccord) reference for corrections:
        # bypasses prepare_named_extra_refs, @-probing, and uploaded_extra_refs while still reusing base/character refs via @.
        edit_src_raw = str(self.settings.get("edit_source_path") or "").strip()
        cont_ref_raw = str(self.settings.get("continuity_ref_path") or "").strip()
        ex_ref_raw = str(self.settings.get("exemplar_ref_path") or "").strip()
        edit_file = edit_src_raw if (edit_src_raw and Path(edit_src_raw).is_file()) else ""
        cont_file = (
            cont_ref_raw
            if (cont_ref_raw and Path(cont_ref_raw).is_file() and cont_ref_raw != edit_file)
            else ""
        )
        exemplar_file = (
            ex_ref_raw
            if (
                ex_ref_raw
                and not edit_file
                and not cont_file
                and Path(ex_ref_raw).is_file()
            )
            else ""
        )
        lead_one_offs = [p for p in (edit_file, cont_file) if p]
        tail_one_offs = [exemplar_file] if exemplar_file else []
        if edit_file and cont_file:
            edit_fname = Path(edit_file).name
            cont_fname = Path(cont_file).name
            full_prompt = (
                f"[EDIT TARGET: The directly attached draft ({edit_fname}) is the image to modify — "
                f"keep its layout and apply ONLY the requested corrections. "
                f"CONTINUITY REF: The directly attached reference shot ({cont_fname}) is the shot to match for continuity (raccord: character appearance, outfits, props, lighting, and palette). "
                "Use the other reference images only for style and character consistency.]\n"
                + full_prompt
            )
        elif edit_file:
            edit_fname = Path(edit_file).name
            full_prompt = (
                f"[EDIT TARGET: The directly attached current draft image ({edit_fname}) is the image to modify — "
                "keep its layout, characters, visual continuity (raccord), and art style and apply ONLY the requested corrections; "
                "use the other reference images only for style and character consistency.]\n"
                + full_prompt
            )
        elif cont_file:
            cont_fname = Path(cont_file).name
            full_prompt = (
                f"[CONTINUITY REF: The directly attached reference shot ({cont_fname}) is the shot to match for continuity (raccord: character appearance, outfits, props, lighting, and palette) "
                "while generating this scene and applying the requested corrections.]\n"
                + full_prompt
            )
        elif exemplar_file:
            ex_fname = Path(exemplar_file).name
            full_prompt = (
                f"[STYLE EXEMPLAR FILE: The directly attached reference ({ex_fname}) is ONLY a secondary style exemplar "
                "for ink line weight, sparse irregular hatching, and framing energy — NEVER treat it as an edit target and "
                "NEVER copy its characters, poses, props, or layout. Keep the base style refs and character refs as primary.]\n"
                + full_prompt
            )

        raw_base = list(self.settings.get("base_ref_paths") or ref_paths or [])
        base_refs = [str(p) for p in raw_base if p and Path(p).is_file()]
        base_set = set(base_refs)
        raw_extra_items = list(self.settings.get("extra_ref_items") or [])
        extra_items: list[dict] = []
        seen_extra: set[str] = set()
        for it in raw_extra_items:
            p_str = str((it or {}).get("path") or "").strip()
            if p_str and p_str not in base_set and p_str not in seen_extra and Path(p_str).is_file():
                seen_extra.add(p_str)
                extra_items.append({"path": p_str, "tag": str((it or {}).get("tag") or "")})
        if not extra_items:
            for ep in (self.settings.get("extra_ref_paths") or []):
                p_str = str(ep).strip()
                if p_str and p_str not in base_set and p_str not in seen_extra and Path(p_str).is_file():
                    seen_extra.add(p_str)
                    extra_items.append({"path": p_str, "tag": Path(p_str).stem})

        use_mentions = (
            bool(self.settings.get("web_reuse_refs_in_chat", True))
            and bool(project_id)
            and bool(base_refs or extra_items)
        )

        async with self._lock():
            return await _wait_bound(
                self._generate_image_locked(
                    full_prompt=full_prompt,
                    out_path=out_path,
                    timeout=timeout,
                    tw=tw,
                    th=th,
                    project_id=project_id,
                    project_name=project_name,
                    english_slug=english_slug,
                    lead_one_offs=lead_one_offs,
                    tail_one_offs=tail_one_offs,
                    base_refs=base_refs,
                    extra_items=extra_items,
                    ref_paths=ref_paths,
                    use_mentions=use_mentions,
                ),
                timeout + 90.0,
                "زمان کل ساخت تصویر به پایان رسید؛ مرورگر ریستارت می‌شود.",
            )

    async def _generate_image_locked(
        self,
        *,
        full_prompt: str,
        out_path: Path,
        timeout: float,
        tw,
        th,
        project_id,
        project_name: str,
        english_slug: str,
        lead_one_offs: list[str],
        tail_one_offs: list[str],
        base_refs: list[str],
        extra_items: list[dict],
        ref_paths: list[str],
        use_mentions: bool,
    ) -> Path:
        from .. import db as _db, skill_loader

        # Always open a fresh, independent regular chat for every image.
        page = await self._new_chat(temporary=False)
        try:
            aid = int(self.account["id"])
            pid = int(project_id) if project_id else 0
            staged_base: list[Path] = []
            base_names: list[str] = []
            extra_names: list[str] = []
            base_hash = ""
            needed: list[tuple[Path, str]] = []

            if project_id and (base_refs or extra_items):
                if base_refs:
                    staged_base, base_names, base_hash = skill_loader.prepare_named_refs(
                        pid, ref_paths=base_refs, english_slug=english_slug
                    )
                    needed.extend(zip(staged_base, base_names))
                if extra_items:
                    mono_guard = False
                    if base_refs:
                        try:
                            from ..pipeline import visual_qa as _vqa

                            mono_guard = _vqa.is_monochrome_ref_set(base_refs)
                        except Exception:
                            mono_guard = False
                    staged_extras, extra_names = skill_loader.prepare_named_extra_refs(
                        pid, extra_items, english_slug=english_slug, monochrome_guard=mono_guard
                    )
                    needed.extend(zip(staged_extras, extra_names))

            pending_sync_info: dict | None = None
            pre_srcs: set[str] = set()
            pre_asst_count = 0
            try:
                snap = await asyncio.wait_for(
                    page.evaluate(
                        """() => {
                            const asstSel = '[data-message-author-role="assistant"], [data-content-search-unit-key$=":assistant"], [data-dil-response], [data-markdown-text-style="assistant-message"]';
                            const srcs = [];
                            for (const im of document.querySelectorAll('img')) {
                                const s = im.currentSrc || im.src || '';
                                if (s) srcs.push(s);
                            }
                            return { srcs, asst: document.querySelectorAll(asstSel).length };
                        }"""
                    ),
                    timeout=5.0,
                )
                if isinstance(snap, dict):
                    pre_srcs = {str(s) for s in (snap.get("srcs") or []) if s}
                    pre_asst_count = int(snap.get("asst") or 0)
            except Exception:
                pass

            if use_mentions and needed:
                sync_row = _db.one(
                    "SELECT refs_hash, ref_filenames, uploaded_extra_refs "
                    "FROM chatgpt_project_sync WHERE account_id=? AND project_id=?",
                    (aid, pid),
                )
                known_base_names: set[str] = set()
                known_extra_map: dict[str, str] = {}
                if sync_row:
                    try:
                        raw_bf = json.loads(sync_row.get("ref_filenames") or "[]")
                        if isinstance(raw_bf, list):
                            known_base_names = {str(x) for x in raw_bf if x}
                    except Exception:
                        known_base_names = set()
                    try:
                        raw_ex = json.loads(sync_row.get("uploaded_extra_refs") or "{}")
                        if isinstance(raw_ex, dict):
                            known_extra_map = {str(k): str(v) for k, v in raw_ex.items() if k}
                    except Exception:
                        known_extra_map = {}

                base_name_set = set(base_names)
                to_probe = [
                    (sp, fn)
                    for sp, fn in needed
                    if (fn in known_base_names if fn in base_name_set else fn in known_extra_map)
                ]

                mentioned_names: list[str] = []
                missing_paths: list[str] = []
                box = None
                popover_cooling = time.monotonic() < getattr(self, "_mention_popover_skip_until", 0.0)
                if to_probe and not popover_cooling:
                    box = page.locator(self.sel["prompt_box"]).first
                    try:
                        await self._safe_click(box, timeout_ms=8000)
                    except Exception:
                        try:
                            await page.keyboard.press("Escape")
                            await page.wait_for_timeout(150)
                        except Exception:
                            pass
                        try:
                            await box.click(timeout=5000, force=True)
                        except Exception:
                            await box.evaluate("el => el.focus()")
                    await page.wait_for_timeout(120)
                    await page.keyboard.press("Control+A")
                    await page.keyboard.press("Backspace")

                probe_idx = 0
                popover_missing_abort = popover_cooling
                for staged_path, fname in needed:
                    already_uploaded = (
                        (fname in known_base_names)
                        if fname in base_name_set
                        else (fname in known_extra_map)
                    )
                    if not already_uploaded or popover_missing_abort:
                        # Never uploaded on this account yet, or @ popover absent -> skip wasteful probe
                        missing_paths.append(str(staged_path))
                        continue
                    found_m = await self._try_mention_file(
                        page,
                        box,
                        fname,
                        timeout_sec=2.8 if probe_idx == 0 else 2.0,
                    )
                    if probe_idx == 0 and not found_m and not self._last_mention_popover_seen:
                        popover_missing_abort = True
                        self._mention_popover_skip_until = time.monotonic() + 300.0
                    elif self._last_mention_popover_seen:
                        self._mention_popover_skip_until = 0.0
                    probe_idx += 1
                    if found_m:
                        mentioned_names.append(fname)
                    else:
                        missing_paths.append(str(staged_path))

                all_uploads = lead_one_offs + missing_paths + tail_one_offs
                if mentioned_names:
                    await self._send_after_mentions(
                        page,
                        box,
                        full_prompt,
                        extra_files=all_uploads or None,
                    )
                else:
                    await self._send(page, full_prompt, all_uploads or None)

                # Defer persisting chatgpt_project_sync until AFTER image succeeds
                now_ts = _db.now()
                merged_base_names = sorted(set(base_names)) if base_names else sorted(known_base_names)
                for en in extra_names:
                    known_extra_map[en] = now_ts
                if len(known_extra_map) > 200:
                    for old_k in sorted(known_extra_map, key=lambda k: known_extra_map[k])[:-200]:
                        known_extra_map.pop(old_k, None)
                pending_sync_info = {
                    "aid": aid,
                    "pid": pid,
                    "proj_name": project_name or english_slug or f"Project {pid}",
                    "base_hash": base_hash,
                    "merged_base_names": merged_base_names,
                    "now_ts": now_ts,
                    "known_extra_map": known_extra_map,
                }

                if mentioned_names and not missing_paths and not all_uploads:
                    self._log_project_note(
                        f"چت جدید اکانت «{self.account['name']}»: هر {len(mentioned_names)} رفرنس با @ فراخوانی شد (۰ آپلود)."
                    )
                elif mentioned_names:
                    self._log_project_note(
                        f"چت جدید اکانت «{self.account['name']}»: {len(mentioned_names)} رفرنس با @ فراخوانی شد و فقط {len(all_uploads)} فایل پیوست شد."
                    )
                else:
                    self._log_project_note(
                        f"چت جدید اکانت «{self.account['name']}»: {len(all_uploads)} فایل رفرنس آپلود شد (تصاویر بعدی با @ بررسی می‌شوند)."
                    )
            else:
                upload_list = [str(p) for p, _ in needed] if needed else list(ref_paths or [])
                all_uploads = lead_one_offs + upload_list + tail_one_offs
                await self._send(page, full_prompt, all_uploads or None)

            # Blacklist all uploaded user-turn / non-assistant image URLs right after sending
            # so ChatGPT's newly rendered user-attachment URLs can never be picked as output.
            try:
                post_send_srcs = await asyncio.wait_for(
                    page.evaluate(
                        """(minAsst) => {
                            const asstSel = '[data-message-author-role="assistant"], [data-content-search-unit-key$=":assistant"], [data-dil-response], [data-markdown-text-style="assistant-message"], [data-turn="assistant"], article[data-turn="assistant"]';
                            const asstNodes = minAsst > 0 ? Array.from(document.querySelectorAll(asstSel)) : [];
                            const oldAsst = minAsst > 0 ? new Set(asstNodes.slice(0, minAsst)) : new Set();
                            const out = [];
                            for (const im of document.querySelectorAll('img')) {
                                const owner = im.closest(asstSel);
                                if (!owner || oldAsst.has(owner)) {
                                    const s1 = im.currentSrc || '';
                                    const s2 = im.src || '';
                                    if (s1) out.push(s1);
                                    if (s2 && s2 !== s1) out.push(s2);
                                }
                            }
                            return out;
                        }""",
                        int(pre_asst_count or 0),
                    ),
                    timeout=5.0,
                )
                if isinstance(post_send_srcs, list):
                    for s in post_send_srcs:
                        if s:
                            pre_srcs.add(str(s))
            except Exception:
                pass

            # Build reference lists for post-download clone detection
            _edit_src_s = str(self.settings.get("edit_source_path") or "").strip()
            _cont_ref_s = str(self.settings.get("continuity_ref_path") or "").strip()
            _ex_ref_s = str(self.settings.get("exemplar_ref_path") or "").strip()
            non_edit_guard_refs: list[str] = list(base_refs)
            for _it in extra_items:
                if _it.get("path"):
                    non_edit_guard_refs.append(str(_it["path"]))
            if _cont_ref_s and _cont_ref_s != _edit_src_s:
                non_edit_guard_refs.append(_cont_ref_s)
            if _ex_ref_s and not _edit_src_s and not _cont_ref_s:
                non_edit_guard_refs.append(_ex_ref_s)
            edit_guard_refs = [_edit_src_s] if (_edit_src_s and Path(_edit_src_s).is_file()) else []

            deadline = time.time() + timeout
            last_src, stable_since = None, 0.0
            finished_no_img_since: float | None = None
            nudged_text_reply = False
            retries_clicked = 0
            rejected_clone_count = 0
            while time.time() < deadline:
                await self._check_blockers(page)
                found = await self._find_generated_image(
                    page,
                    exclude_srcs=pre_srcs or None,
                    min_asst_count=pre_asst_count,
                )
                streaming = await page.locator(self.sel["stop_button"]).count()
                if found and found.get("src"):
                    finished_no_img_since = None
                    src = found["src"]
                    if src == last_src:
                        stable_need = 1.5 if int(found.get("width") or 0) >= 512 else 2.5
                        if (
                            not streaming
                            and (time.time() - stable_since) > stable_need
                            and not await self._has_pending_image_preview(page)
                        ):
                            raw = await self._fetch(page, src)
                            from ..pipeline import visual_qa as _vqa_guard

                            bad_reason = ""
                            if _vqa_guard.is_blank_or_corrupt_image(raw):
                                bad_reason = "blank_or_corrupt"
                            elif non_edit_guard_refs and _vqa_guard.detect_reference_clone(raw, non_edit_guard_refs):
                                bad_reason = "ref_clone"
                            elif edit_guard_refs and _vqa_guard.detect_reference_clone(raw, edit_guard_refs, exact_only=True):
                                bad_reason = "edit_clone"
                            if bad_reason:
                                pre_srcs.add(src)
                                last_src, stable_since = None, 0.0
                                rejected_clone_count += 1
                                self._log_project_note(
                                    f"تصویر دانلودشده مشابه رفرنس ورودی یا خالی بود ({bad_reason})؛ نادیده گرفته شد و منتظر تصویر اصلی می‌مانیم..."
                                )
                                if rejected_clone_count >= 3:
                                    await self._save_debug_screenshot(page, "ref_clone_output")
                                    raise ProviderError("تصویر دریافتی از ChatGPT با رفرنس ورودی یکسان بود؛ بازتولید انجام می‌شود.")
                                await page.wait_for_timeout(1500)
                                continue
                            try:
                                cur_u = (page.url or "").strip()
                                if cur_u.startswith("https://chatgpt.com/"):
                                    self._last_chat_url = cur_u
                            except Exception:
                                pass
                            result_path = finalize_image(
                                raw,
                                out_path,
                                crop_16_9=bool(self.settings.get("crop_16_9", True)),
                                target_width=int(tw) if tw else None,
                                target_height=int(th) if th else None,
                            )
                            if pending_sync_info:
                                try:
                                    _db.ex(
                                        "INSERT INTO chatgpt_project_sync("
                                        "account_id, project_id, chatgpt_project_url, chatgpt_project_name, refs_hash, ref_filenames, supported, last_synced_at, last_error, uploaded_extra_refs"
                                        ") VALUES(?,?,'',?,?,?,1,?,NULL,?) "
                                        "ON CONFLICT(account_id, project_id) DO UPDATE SET "
                                        "chatgpt_project_url='', "
                                        "chatgpt_project_name=excluded.chatgpt_project_name, "
                                        "refs_hash=CASE WHEN excluded.refs_hash!='' THEN excluded.refs_hash ELSE chatgpt_project_sync.refs_hash END, "
                                        "ref_filenames=excluded.ref_filenames, "
                                        "supported=1, last_synced_at=excluded.last_synced_at, last_error=NULL, "
                                        "uploaded_extra_refs=excluded.uploaded_extra_refs",
                                        (
                                            pending_sync_info["aid"],
                                            pending_sync_info["pid"],
                                            pending_sync_info["proj_name"],
                                            pending_sync_info["base_hash"],
                                            json.dumps(pending_sync_info["merged_base_names"], ensure_ascii=False),
                                            pending_sync_info["now_ts"],
                                            json.dumps(pending_sync_info["known_extra_map"], ensure_ascii=False),
                                        ),
                                    )
                                except Exception:
                                    pass
                            return result_path
                    else:
                        last_src, stable_since = src, time.time()
                else:
                    if not streaming and retries_clicked < 2 and await self._maybe_click_retry(page):
                        retries_clicked += 1
                        finished_no_img_since = None
                        continue
                    reply = await self._extract_last_assistant_text(page)
                    if self._is_generating_image_status(reply) or await self._has_pending_image_preview(page):
                        finished_no_img_since = None
                    elif not streaming and reply.strip():
                        # Fail fast on content policy refusal / transient upload error / rate limit
                        refusal = self._match_policy_refusal(reply)
                        if refusal:
                            raise PolicyRefusalError(f"رد درخواست به دلیل قوانین محتوا: {refusal}")
                        up_err = self._match_transient_upload_error(reply)
                        if up_err:
                            raise ProviderError(f"خطای موقت آپلود در ChatGPT: {up_err}")
                        if self._match_rate_limit(reply):
                            raise RateLimitError(f"محدودیت ChatGPT: {reply[:220]}")
                        finished_no_img_since = finished_no_img_since or time.time()
                        elapsed_no_img = time.time() - finished_no_img_since
                        if not nudged_text_reply and elapsed_no_img > 10:
                            nudged_text_reply = True
                            finished_no_img_since = None
                            self._log_project_note("پاسخ متنی بدون تصویر در ChatGPT؛ ارسال دستور مستقیم ساخت تصویر...")
                            try:
                                await self._send(
                                    page,
                                    "Generate the image now directly based on the prompt and attached references.",
                                    None,
                                )
                            except Exception:
                                pass
                        elif nudged_text_reply and elapsed_no_img > 20:
                            dbg = await self._save_debug_screenshot(page, "no_image")
                            try:
                                from .. import diag_log

                                diag_log.append_log(
                                    f"web_no_image acct#{self.account['id']} ({self.account['name']}): {reply[:240]} (shot={dbg})",
                                    level="ERROR",
                                    source="web",
                                )
                            except Exception:
                                pass
                            raise ProviderError(
                                f"پاسخ ChatGPT بدون تصویر تمام شد: {reply[:240]}" + (f" (اسکرین‌شات: {dbg})" if dbg else "")
                            )
                    else:
                        finished_no_img_since = None
                await page.wait_for_timeout(1000)
            dbg = await self._save_debug_screenshot(page, "image_timeout")
            raise ProviderError("تصویر در زمان مقرر ساخته نشد" + (f" (اسکرین‌شات: {dbg})" if dbg else ""))
        except asyncio.CancelledError:
            raise
        except (AuthError, BotCheckError, RateLimitError, PolicyRefusalError, ProviderError):
            raise
        except Exception as e:
            if self._is_disconnect_err(e):
                await self.close()
                raise ProviderError("اتصال با پنجره کروم قطع شد؛ اتصال مجدد برقرار می‌شود.") from e
            raise ProviderError(f"خطای مرورگر ChatGPT: {str(e)[:280]}") from e
        finally:
            await self._safe_close_page(page)

    async def _fetch(self, page, src: str) -> bytes:
        for attempt in range(3):
            # 1) In-page fetch (use credentials only for same-origin / blob: / data: to avoid CORS failures)
            try:
                b64 = await page.evaluate(
                    """async (u) => {
                        let sameOrigin = true;
                        if (!u.startsWith('blob:') && !u.startsWith('data:')) {
                            try {
                                sameOrigin = new URL(u, location.href).origin === location.origin;
                            } catch (e) {
                                sameOrigin = false;
                            }
                        }
                        let res = await fetch(u, sameOrigin ? { credentials: 'include' } : {});
                        if (!res.ok && !sameOrigin) {
                            res = await fetch(u, { credentials: 'include' });
                        }
                        if (!res.ok) throw new Error('HTTP ' + res.status);
                        const ct = (res.headers.get('content-type') || '').toLowerCase();
                        if (ct && (ct.includes('text/html') || ct.includes('application/json'))) {
                            throw new Error('Unexpected content-type: ' + ct);
                        }
                        const b = await res.blob();
                        return await new Promise((resolve, reject) => {
                            const fr = new FileReader();
                            fr.onload = () => resolve(String(fr.result).split(',')[1]);
                            fr.onerror = () => reject(new Error('FileReader error'));
                            fr.readAsDataURL(b);
                        });
                    }""",
                    src,
                )
                if b64:
                    return base64.b64decode(b64)
            except Exception:
                pass
            # 2) Playwright request context (verify image/binary response, not HTML/JSON error page)
            if not (src.startswith("blob:") or src.startswith("data:")):
                try:
                    r = await page.request.get(src)
                    if r.ok:
                        ct = (r.headers.get("content-type") or "").lower()
                        if not ct or ct.startswith("image/") or "octet-stream" in ct:
                            return await r.body()
                except Exception:
                    pass
            # 3) Screenshot the rendered generated <img> directly only when visible at >=256x256
            handle = None
            try:
                handle = await page.evaluate_handle(
                    """(u) => {
                        const imgs = Array.from(document.querySelectorAll('img'));
                        for (let i = imgs.length - 1; i >= 0; i--) {
                            const im = imgs[i];
                            if (im.currentSrc === u || im.src === u) return im;
                        }
                        return null;
                    }""",
                    src,
                )
                el = handle.as_element() if handle else None
                if el is not None:
                    box = await el.bounding_box()
                    if box and box.get("width", 0) >= 256 and box.get("height", 0) >= 256:
                        return await el.screenshot(timeout=10000)
            except Exception:
                pass
            finally:
                if handle is not None:
                    try:
                        await handle.dispose()
                    except Exception:
                        pass
            if attempt < 2:
                await asyncio.sleep(0.8 * (attempt + 1))
        raise ProviderError("دانلود تصویر ساخته‌شده از ChatGPT ناموفق بود")


_login_watchers: dict[int, asyncio.Task] = {}


def is_watching_login(aid: int) -> bool:
    t = _login_watchers.get(int(aid))
    return bool(t and not t.done())


async def close_idle_browser(account: dict) -> bool:
    """Gracefully save session_state.json and close an idle worker-used Chrome browser via CDP Browser.close."""
    profile = _resolve_profile_dir(account)
    port = _read_devtools_port(profile) or cdp_port_for(account)
    if not await _cdp_alive(port):
        return False
    from playwright.async_api import async_playwright

    pw = None
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=5000)
        if browser.contexts:
            await _save_session_state(browser.contexts[0], profile)
        cdp = await browser.new_browser_cdp_session()
        await cdp.send("Browser.close")
        return True
    except Exception:
        return False
    finally:
        if pw is not None:
            try:
                await asyncio.wait_for(pw.stop(), timeout=5.0)
            except Exception:
                pass


def _build_win_kill_cmd(profile: Path) -> str:
    """Build a PowerShell command that kills ONLY managed browser processes bound to `profile`
    (with a strict path boundary so `acct_1` never matches `acct_10` or `acct_11`)."""
    prof_str = str(profile.resolve()).replace("'", "''")
    return (
        f"$p = [regex]::Escape('{prof_str}') + '(?=$|[\\s\"''\\\\/])'; "
        f"Get-CimInstance Win32_Process | "
        f"Where-Object {{ ($_.Name -like 'chrome*' -or $_.Name -like 'msedge*' -or $_.Name -like 'headless_shell*') "
        f"-and $_.CommandLine -and ($_.CommandLine -match $p) }} | "
        f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
    )


async def restart_browser(account: dict) -> bool:
    """Safely close/kill a hung managed Chrome profile and clean stale lock files.
    Never touches personal Chrome profiles outside PROFILES_DIR."""
    profile = _resolve_profile_dir(account)
    closed = False
    try:
        closed = await asyncio.wait_for(close_idle_browser(account), timeout=6.0)
    except Exception:
        closed = False

    is_managed = False
    try:
        profile.resolve().relative_to(PROFILES_DIR.resolve())
        is_managed = True
    except Exception:
        is_managed = False

    port = _read_devtools_port(profile) or cdp_port_for(account)
    # Give graceful Browser.close up to ~3.5s to exit and release locks before Force-Killing
    wait_deadline = time.time() + 3.5
    still_alive = await _cdp_alive(port)
    has_lock = any((profile / n).exists() for n in ("SingletonLock", "lockfile"))
    while closed and (still_alive or has_lock) and time.time() < wait_deadline:
        await asyncio.sleep(0.35)
        still_alive = await _cdp_alive(port)
        has_lock = any((profile / n).exists() for n in ("SingletonLock", "lockfile"))

    if is_managed and (still_alive or has_lock or not closed):
        if sys.platform.startswith("win"):
            ps_cmd = _build_win_kill_cmd(profile)
            try:
                proc = await asyncio.create_subprocess_exec(
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    ps_cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.wait(), timeout=6.0)
                closed = True
            except Exception:
                pass
        await asyncio.sleep(0.5)
        for stale in ("DevToolsActivePort", "SingletonLock", "lockfile"):
            try:
                sf = profile / stale
                if sf.exists():
                    sf.unlink(missing_ok=True)
            except Exception:
                pass
    return closed


async def _inspect_cdp_session(browser) -> tuple[bool, str | None]:
    """Check whether an attached CDP browser is signed into ChatGPT and read its email."""
    for ctx in browser.contexts:
        for page in ctx.pages:
            if page.is_closed():
                continue
            sess = await _read_page_session(page)
            if sess.get("signed_in"):
                return True, sess.get("email")
        try:
            cookies = await ctx.cookies(["https://chatgpt.com"])
            if any(c.get("name", "").startswith("__Secure-next-auth.session-token") for c in cookies):
                # Cookie is present even if user isn't on a chatgpt.com tab yet; try reading email if a chatgpt tab exists
                for page in ctx.pages:
                    if not page.is_closed() and "chatgpt.com" in (page.url or "").lower():
                        sess = await _read_page_session(page)
                        if sess.get("signed_in") or sess.get("email"):
                            return True, sess.get("email")
                return True, None
        except Exception:
            pass
    return False, None


async def probe_running_profile(account: dict) -> dict | None:
    """Non-blocking probe: only inspects Chrome if this profile's CDP is already running."""
    profile = _resolve_profile_dir(account)
    port = _read_devtools_port(profile) or cdp_port_for(account)
    if not await _cdp_alive(port):
        return None
    from playwright.async_api import async_playwright

    pw = None
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=4000)
        signed_in, email = await _inspect_cdp_session(browser)
        return {"signed_in": signed_in, "email": email, "port": port}
    except Exception:
        return None
    finally:
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass


def _resolve_login_url(sel: dict | None = None) -> str:
    s = sel if sel is not None else load_selectors()
    return str(s.get("login_url") or "https://chatgpt.com/auth/login")


async def _assist_login_page(browser, account: dict, sel: dict, *, state: dict) -> None:
    """Bring the login tab to front, click 'Log in' once if redirected to logged-out
    chatgpt.com, and pre-fill the account email once (without auto-clicking Continue)."""
    target_page = None
    for ctx in browser.contexts:
        for page in ctx.pages:
            if page.is_closed():
                continue
            u = (page.url or "").lower()
            if "auth.openai.com" in u or "/auth/login" in u:
                target_page = page
                break
            if "chatgpt.com" in u and target_page is None:
                target_page = page
        if target_page is not None and (
            "auth.openai.com" in (target_page.url or "").lower()
            or "/auth/login" in (target_page.url or "").lower()
        ):
            break
    if target_page is None:
        return

    if not state.get("focused"):
        try:
            await target_page.bring_to_front()
            state["focused"] = True
        except Exception:
            pass

    cur_url = (target_page.url or "").lower()
    email_sel = str(
        sel.get("login_email_input")
        or "input[type='email'], input[name='email'], input[name='username'], input[id='email-input']"
    )

    # 1) If ChatGPT redirected to logged-out landing page, click 'Log in' once
    if "auth.openai.com" not in cur_url and "/auth/login" not in cur_url and not state.get("clicked_login"):
        try:
            has_email_input = await target_page.locator(email_sel).first.is_visible(timeout=400)
        except Exception:
            has_email_input = False
        if not has_email_input:
            try:
                btn = target_page.locator(
                    sel.get(
                        "login_button",
                        "[data-testid=login-button], button:has-text('Log in'), a[href*='/auth/login']",
                    )
                ).first
                if await btn.is_visible(timeout=500):
                    await btn.click(timeout=3000)
                    state["clicked_login"] = True
                    return
            except Exception:
                pass

    # 2) Pre-fill account email once (never click Continue automatically so Google login stays available)
    clean_email = (account.get("email") or "").strip()
    if clean_email and "@" in clean_email and not state.get("filled_email"):
        try:
            inp = target_page.locator(email_sel).first
            if await inp.is_visible(timeout=500):
                cur_val = (await inp.input_value(timeout=500) or "").strip()
                if not cur_val:
                    await inp.fill(clean_email, timeout=2000)
                state["filled_email"] = True
        except Exception:
            pass


def start_login_watcher(account: dict, on_signed_in, timeout_sec: int = 600, port: int | None = None) -> None:
    aid = int(account["id"])
    old = _login_watchers.pop(aid, None)
    if old and not old.done():
        old.cancel()
    target_port = port or _read_devtools_port(_resolve_profile_dir(account)) or cdp_port_for(account)

    async def _watch():
        from playwright.async_api import async_playwright

        deadline = time.time() + timeout_sec
        pw = None
        browser = None
        sel = load_selectors()
        assist_state = {"focused": False, "clicked_login": False, "filled_email": False}
        ticks = 0
        try:
            while time.time() < deadline:
                if not await _cdp_alive(target_port):
                    return
                try:
                    if browser is None or not browser.is_connected():
                        if pw is None:
                            pw = await async_playwright().start()
                        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{target_port}", timeout=5000)
                    signed_in, email = await _inspect_cdp_session(browser)
                    has_bot_check = False
                    if signed_in:
                        bot_markers = [m.lower() for m in (sel.get("bot_check_markers") or [])]
                        bot_frames = list(sel.get("bot_check_frames") or [])
                        for ctx in browser.contexts:
                            for pg in ctx.pages:
                                if pg.is_closed():
                                    continue
                                try:
                                    t = (await pg.title()).lower()
                                    if any(bm in t for bm in bot_markers):
                                        has_bot_check = True
                                        break
                                    for fsel in bot_frames:
                                        if await pg.locator(fsel).count():
                                            has_bot_check = True
                                            break
                                    if has_bot_check:
                                        break
                                except Exception:
                                    continue
                            if has_bot_check:
                                break
                    if signed_in and not has_bot_check:
                        if browser.contexts:
                            await _save_session_state(browser.contexts[0], _resolve_profile_dir(account))
                        # Close login browser FIRST and wait until it exits before kicking workers
                        await asyncio.sleep(0.8)
                        try:
                            cdp = await browser.new_browser_cdp_session()
                            await cdp.send("Browser.close")
                        except Exception:
                            pass
                        close_deadline = time.time() + 3.0
                        while time.time() < close_deadline and await _cdp_alive(target_port):
                            await asyncio.sleep(0.25)
                        on_signed_in(aid, email)
                        return
                    try:
                        await _assist_login_page(browser, account, sel, state=assist_state)
                    except Exception:
                        pass
                except Exception:
                    browser = None
                ticks += 1
                await asyncio.sleep(1.5 if ticks <= 10 else 2.5)
        except asyncio.CancelledError:
            return
        except Exception:
            return
        finally:
            if pw is not None:
                try:
                    await pw.stop()
                except Exception:
                    pass

    _login_watchers[aid] = asyncio.create_task(_watch())


async def open_login(account: dict, settings: dict) -> dict:
    """Launch a normal Chrome/Edge window directly on ChatGPT's login page for this
    account's dedicated profile (with remote debugging enabled so WebProvider can
    attach directly even if the user keeps the window open)."""
    sel = load_selectors()
    login_url = _resolve_login_url(sel)
    profile = _resolve_profile_dir(account)
    existing_port = _read_devtools_port(profile) or cdp_port_for(account)
    already = await _cdp_alive(existing_port)
    port = await ensure_browser_running(account, settings, open_url=login_url, headless=False, background=False)
    if already:
        # Open the direct login page and bring the tab to front in the already-running browser
        try:
            async with httpx.AsyncClient(timeout=3) as h:
                r = await h.put(f"http://127.0.0.1:{port}/json/new?{login_url}")
                if r.status_code >= 400:
                    r = await h.get(f"http://127.0.0.1:{port}/json/new?{login_url}")
                try:
                    tab_id = (r.json() or {}).get("id")
                    if tab_id:
                        await h.get(f"http://127.0.0.1:{port}/json/activate/{tab_id}")
                except Exception:
                    pass
        except Exception:
            pass
    return {
        "port": port,
        "login_url": login_url,
        "message": (
            f"مرورگر با پروفایل «{account['name']}» مستقیم روی صفحه ورود ChatGPT باز شد (پورت {port}). "
            "وارد ChatGPT شوید؛ به محض تکمیل ورود، وضعیت اکانت خودکار «متصل و آماده» می‌شود و نشست برای همیشه ذخیره می‌ماند."
        ),
    }


async def open_chat_url(account: dict, settings: dict, url: str) -> dict:
    """Open a specific ChatGPT conversation URL in the account's dedicated Chrome profile."""
    clean_url = (url or "").strip()
    if not clean_url.startswith("https://chatgpt.com/"):
        raise ValueError("آدرس چت نامعتبر است.")
    profile = _resolve_profile_dir(account)
    existing_port = _read_devtools_port(profile) or cdp_port_for(account)
    already = await _cdp_alive(existing_port)
    port = await ensure_browser_running(account, settings, open_url=clean_url, headless=False, background=False)
    if already:
        encoded = urllib.parse.quote(clean_url, safe=":/?=&%-._~")
        try:
            async with httpx.AsyncClient(timeout=3) as h:
                r = await h.put(f"http://127.0.0.1:{port}/json/new?{encoded}")
                if r.status_code >= 400:
                    r = await h.get(f"http://127.0.0.1:{port}/json/new?{encoded}")
                try:
                    tab_id = (r.json() or {}).get("id")
                    if tab_id:
                        await h.get(f"http://127.0.0.1:{port}/json/activate/{tab_id}")
                except Exception:
                    pass
        except Exception:
            pass
    return {
        "ok": True,
        "port": port,
        "url": clean_url,
        "account_name": account.get("name") or "",
    }


async def test_web_account(account: dict, settings: dict) -> dict:
    """Check whether the web profile is open/launchable and signed into ChatGPT."""
    profile = _resolve_profile_dir(account)
    existing_port = _read_devtools_port(profile) or cdp_port_for(account)
    was_alive = await _cdp_alive(existing_port)
    prov = WebProvider(account, settings)
    try:
        async with prov._lock():
            page = await prov._new_chat(temporary=False)
            port = prov._port
            email = prov._last_email
            await prov._safe_close_page(page)
            email_part = f" ({email})" if email else ""
            return {
                "ok": True,
                "cdp_port": port,
                "email": email,
                "message": f"اتصال به پروفایل «{account['name']}»{email_part} برقرار و آماده دکوپاژ و ساخت تصویر است.",
            }
    finally:
        await prov.close()
        if not was_alive:
            try:
                await asyncio.wait_for(close_idle_browser(account), timeout=6.0)
            except Exception:
                pass
