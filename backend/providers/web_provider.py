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
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .base import AuthError, BotCheckError, ChatGPTProvider, ProviderError, RateLimitError
from ..config import DATA_DIR, PROFILES_DIR, ROOT
from ..imaging import finalize_image

SELECTORS_FILE = ROOT / "backend" / "providers" / "web_selectors.json"
BASE_CDP_PORT = 9222


class _ProjectMentionFallback(Exception):
    """Raised when ChatGPT Projects or @ file mentions are unavailable so we fall back to direct upload."""


def load_selectors() -> dict:
    return json.loads(SELECTORS_FILE.read_text(encoding="utf-8"))


def pick_mention_index(texts: list[str | None], fname: str) -> int:
    """Choose the @-menu entry for `fname`. `None` marks a hidden/unreadable item.
    Priority: full filename > exact stem token > stem substring. Returns -1 if none."""
    fname_l = fname.lower()
    stem_l = Path(fname).stem.lower()
    exact_stem = -1
    substr = -1
    for i, raw in enumerate(texts):
        if raw is None:
            continue
        t = raw.lower()
        if fname_l in t:
            return i
        if exact_stem < 0 and stem_l in t.replace("\n", " ").split():
            exact_stem = i
        if substr < 0 and stem_l in t:
            substr = i
    return exact_stem if exact_stem >= 0 else substr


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
        res = await page.evaluate(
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
                await self._pw.stop()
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
            page = await ctx.new_page()
        except Exception:
            await self.close()
            ctx = await self._connect()
            page = await ctx.new_page()
        await self._minimize_page_window(page)
        use_temp = bool(self.settings.get("web_temporary_chat", False)) if temporary is None else bool(temporary)
        url = self.sel["temporary_chat_url"] if use_temp else self.sel["new_chat_url"]
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            deadline = time.time() + 30
            box_found = False
            while time.time() < deadline:
                await self._check_blockers(page)
                if await page.locator(self.sel["prompt_box"]).count():
                    box_found = True
                    break
                await page.wait_for_timeout(800)
            if not box_found:
                await self._check_blockers(page)
                await self._save_debug_screenshot(page, "no_prompt_box")
                raise ProviderError(
                    "کادر پرامپت ChatGPT پیدا نشد. مطمئن شوید در پنجره مرورگر این پروفایل وارد اکانت ChatGPT شده‌اید."
                )
            # Double-check user is actually signed in; if cookies were lost, try restoring from session_state.json
            need_login = bool(await page.locator(self.sel["login_button"]).count())
            sess = await _read_page_session(page)
            if not need_login and sess.get("status") == 200 and not sess.get("signed_in"):
                need_login = True
            if need_login and session_state_path(self.profile).is_file():
                restored = await _restore_session_state(ctx, self.profile)
                if restored:
                    await page.goto(url, wait_until="domcontentloaded", timeout=35000)
                    await page.wait_for_timeout(2000)
                    need_login = bool(await page.locator(self.sel["login_button"]).count())
                    sess = await _read_page_session(page)
                    if not need_login and sess.get("status") == 200 and not sess.get("signed_in"):
                        need_login = True
            if need_login:
                raise AuthError("این پروفایل وارد ChatGPT نشده است. از بخش اکانت‌ها وارد ChatGPT شوید.")
            if sess.get("email"):
                self._last_email = sess["email"]
            if sess.get("signed_in"):
                await _save_session_state(ctx, self.profile)
            await page.wait_for_timeout(1000)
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
                await page.close()
        except Exception:
            pass

    async def _body_text(self, page) -> str:
        try:
            return (await page.inner_text("body", timeout=5000)).lower()
        except Exception:
            return ""

    async def _extract_last_assistant_text(self, page) -> str:
        """Read the latest assistant reply across both 2026 and legacy ChatGPT DOM structures."""
        asst_sel = self.sel.get(
            "assistant_message",
            "[data-markdown-text-style='assistant-message'], [data-dil-response], [data-content-search-unit-key$=':assistant'], [data-message-author-role=assistant]",
        )
        try:
            txt = await page.evaluate(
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
        alert_sel = self.sel.get("alert_containers", "[role='alert'], [data-testid*='toast'], [class*='toast'], [role='status']")
        try:
            alerts = await page.evaluate(
                """(alertSel) => {
                    const parts = [];
                    for (const el of document.querySelectorAll(alertSel)) {
                        const t = (el.innerText || '').trim();
                        if (t) parts.push(t);
                    }
                    return parts.join('\\n');
                }""",
                alert_sel,
            )
            last_reply = await self._extract_last_assistant_text(page)
            return f"{alerts}\n{last_reply}".strip().lower()
        except Exception:
            return ""

    def _match_rate_limit(self, text: str) -> str | None:
        low = (text or "").lower()
        for s in self.sel["rate_limit_markers"]:
            idx = low.find(s.lower())
            if idx != -1:
                return text[max(0, idx - 40): idx + 180].replace("\n", " ").strip()
        return None

    async def _check_blockers(self, page):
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
        # Scan only alerts/toasts and the latest assistant message (never user prompt or old sidebar)
        scoped = await self._alert_and_last_reply_text(page)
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

    async def _set_input_files(self, page, inp, valid: list[str]):
        is_multi = False
        try:
            is_multi = bool(await inp.evaluate("el => !!el.multiple"))
        except Exception:
            pass
        if is_multi or len(valid) <= 1:
            await inp.set_input_files(valid)
        else:
            for fpath in valid:
                await inp.set_input_files(fpath)
                await page.wait_for_timeout(500)

    async def _upload_files(self, page, files: list[str]):
        valid = [str(f) for f in files if f and Path(f).is_file()]
        if not valid:
            return
        inp = await self._find_file_input(page, multi=len(valid) > 1)
        if inp is not None:
            await self._set_input_files(page, inp, valid)
        else:
            attach_sel = self.sel.get("attach_button", "[data-testid=composer-plus-btn], button[aria-label*='Attach']")
            btn = page.locator(attach_sel).first
            if not await btn.count():
                await self._save_debug_screenshot(page, "no_file_input")
                raise ProviderError("دکمه یا ورودی آپلود تصویر در صفحه ChatGPT پیدا نشد.")
            try:
                async with page.expect_file_chooser(timeout=5000) as fc_info:
                    await btn.click()
                fc = await fc_info.value
                await fc.set_files(valid)
            except Exception:
                inp = await self._find_file_input(page, multi=len(valid) > 1)
                if inp is None:
                    await self._save_debug_screenshot(page, "no_file_input")
                    raise ProviderError("ورودی آپلود تصاویر رفرنس پیدا نشد.")
                await self._set_input_files(page, inp, valid)

        # Wait for all reference images to finish uploading (no spinner / composer ready)
        await page.wait_for_timeout(2000)
        deadline = time.time() + 45
        while time.time() < deadline:
            await self._check_blockers(page)
            uploading = await page.evaluate(
                """() => {
                    const form = document.querySelector('form');
                    if (!form) return false;
                    const busy = form.querySelector('[role="progressbar"], [aria-busy="true"], .animate-spin');
                    return !!busy;
                }"""
            )
            if not uploading:
                break
            await page.wait_for_timeout(1000)
        await page.wait_for_timeout(1000)

    async def _send(self, page, text: str, files: list[str] | None = None):
        if files:
            await self._upload_files(page, files)

        box = page.locator(self.sel["prompt_box"]).first
        await box.click()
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
        deadline = time.time() + 90
        while time.time() < deadline:
            await self._check_blockers(page)
            if await send.count() and await send.is_enabled():
                await send.click()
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
            await self._check_blockers(page)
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

    async def _find_generated_image(self, page) -> dict | None:
        try:
            return await page.evaluate(
                """() => {
                    const imgs = Array.from(document.querySelectorAll('img'));
                    let last = null;
                    for (const img of imgs) {
                        if (img.closest('[data-message-author-role="user"], [data-user-message-bubble="true"], [data-content-search-unit-key$=":user"]')) continue;
                        if (!img.complete || img.naturalWidth < 256 || img.naturalHeight < 256) continue;
                        const rect = img.getBoundingClientRect();
                        const st = getComputedStyle(img);
                        if (rect.width < 100 || rect.height < 100 || parseFloat(st.opacity || '1') < 0.9 || st.visibility === 'hidden') continue;
                        const blurMatch = (st.filter || '').match(/blur\\((\\d+(?:\\.\\d+)?)px\\)/);
                        if (blurMatch && parseFloat(blurMatch[1]) > 1) continue;
                        const inAsst = !!img.closest('[data-message-author-role="assistant"], [data-content-search-unit-key$=":assistant"], [data-dil-response], [data-markdown-text-style="assistant-message"]');
                        const altOk = /generated|image|تصویر|dalle/i.test(img.alt || '');
                        const srcOk = /oaiusercontent|estuary\\/content|^blob:/i.test(img.src || '');
                        if (inAsst || altOk || srcOk) {
                            last = { src: img.currentSrc || img.src, width: img.naturalWidth, height: img.naturalHeight };
                        }
                    }
                    return last;
                }"""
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
            except (AuthError, BotCheckError, RateLimitError, ProviderError):
                raise
            except Exception as e:
                if self._is_disconnect_err(e):
                    await self.close()
                    raise ProviderError("اتصال با پنجره کروم قطع شد؛ اتصال مجدد برقرار می‌شود.") from e
                raise
            finally:
                await self._safe_close_page(page)

    def _log_project_note(self, msg: str) -> None:
        fn = self.settings.get("_log_fn") if isinstance(self.settings, dict) else None
        if callable(fn):
            try:
                fn(msg)
            except Exception:
                pass

    async def _open_or_create_chatgpt_project(self, page, project_name: str, existing_url: str | None = None) -> str:
        """Navigate to an existing ChatGPT Project or create one named `project_name`."""
        from .. import db as _db

        def _is_project_url(u: str) -> bool:
            low = (u or "").lower()
            return ("/g/g-p-" in low) or ("/project" in low)

        if existing_url:
            await page.goto(existing_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(1500)
            await self._check_blockers(page)
            if _is_project_url(page.url) and await page.locator(self.sel["prompt_box"]).count():
                return page.url

        # Look for an existing project link in the sidebar matching project_name
        try:
            proj_link = page.locator(f"nav a:has-text({json.dumps(project_name)}), aside a:has-text({json.dumps(project_name)})").first
            if await proj_link.count():
                await proj_link.click()
                await page.wait_for_timeout(1800)
                await self._check_blockers(page)
                if _is_project_url(page.url):
                    return page.url
        except Exception:
            pass

        # Click "New project" button in sidebar
        new_btn_sel = self.sel.get(
            "projects_new_button",
            "button:has-text('New project'), [data-testid*='new-project'], a:has-text('New project')",
        )
        new_btn = page.locator(new_btn_sel).first
        if not await new_btn.count():
            raise _ProjectMentionFallback("گزینه ساخت پروژه (Projects) در این اکانت ChatGPT یافت نشد")
        await new_btn.click()
        await page.wait_for_timeout(1000)

        inp_sel = self.sel.get(
            "projects_modal_input",
            "[role='dialog'] input[type='text'], [role='dialog'] input:not([type='hidden']):not([type='file'])",
        )
        inp = page.locator(inp_sel).first
        if not await inp.count():
            raise _ProjectMentionFallback("فیلد نام پروژه در پنجره ChatGPT باز نشد")
        await inp.fill(project_name)
        await page.wait_for_timeout(300)

        sub_sel = self.sel.get(
            "projects_modal_submit",
            "[role='dialog'] button:has-text('Create project'), [role='dialog'] button:has-text('Create'), [role='dialog'] button[type='submit']",
        )
        sub = page.locator(sub_sel).first
        if await sub.count():
            await sub.click()
        else:
            await page.keyboard.press("Enter")

        deadline = time.time() + 18
        while time.time() < deadline:
            await self._check_blockers(page)
            if _is_project_url(page.url):
                await page.wait_for_timeout(1200)
                return page.url
            await page.wait_for_timeout(600)
        raise _ProjectMentionFallback("ساخت پروژه در ChatGPT تکمیل نشد")

    async def _upload_project_files(self, page, staged_paths: list[Path], clear_old: bool = False) -> None:
        """Open Project Files panel/modal inside a ChatGPT Project and upload English-named refs."""
        files_btn_sel = self.sel.get(
            "project_files_button",
            "button:has-text('Project files'), button:has-text('Add files'), button:has-text('Files'), [data-testid*='project-files']",
        )
        btn = page.locator(files_btn_sel).first
        if not await btn.count():
            raise _ProjectMentionFallback("دکمه آپلود فایل‌های پروژه (Project files) در ChatGPT پیدا نشد")
        await btn.click()
        await page.wait_for_timeout(1000)

        if clear_old:
            try:
                # Best-effort removal of previously uploaded files in project modal when refs changed
                for _ in range(10):
                    del_btn = page.locator("[role='dialog'] button[aria-label*='Remove'], [role='dialog'] button[aria-label*='Delete']").first
                    if not await del_btn.count():
                        break
                    await del_btn.click()
                    await page.wait_for_timeout(500)
            except Exception:
                pass

        inp_sel = self.sel.get("project_files_input", "[role='dialog'] input[type='file'], input[type='file']")
        inp = page.locator(inp_sel).first
        valid = [str(p) for p in staged_paths if p.is_file()]
        if await inp.count():
            await self._set_input_files(page, inp, valid)
        else:
            add_btn = page.locator("[role='dialog'] button:has-text('Add files'), [role='dialog'] button:has-text('Upload')").first
            if not await add_btn.count():
                raise _ProjectMentionFallback("ورودی آپلود فایل‌های پروژه در ChatGPT پیدا نشد")
            async with page.expect_file_chooser(timeout=5000) as fc_info:
                await add_btn.click()
            fc = await fc_info.value
            await fc.set_files(valid)

        # Wait for uploads to complete
        await page.wait_for_timeout(2000)
        deadline = time.time() + 45
        while time.time() < deadline:
            await self._check_blockers(page)
            busy = await page.evaluate(
                """() => {
                    const dlg = document.querySelector('[role="dialog"]') || document.body;
                    return !!dlg.querySelector('[role="progressbar"], [aria-busy="true"], .animate-spin');
                }"""
            )
            if not busy:
                break
            await page.wait_for_timeout(1000)
        await page.wait_for_timeout(800)
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(500)
        except Exception:
            pass

    async def _ensure_chatgpt_project_and_refs(
        self,
        page,
        project_id: int,
        project_name: str,
        staged_paths: list[Path],
        filenames: list[str],
        refs_hash: str,
    ) -> str:
        """Ensure this ChatGPT account has a Project with up-to-date English-named refs (uploading only if changed)."""
        from .. import db as _db

        aid = int(self.account["id"])
        sync_row = _db.one(
            "SELECT * FROM chatgpt_project_sync WHERE account_id=? AND project_id=?",
            (aid, int(project_id)),
        )
        existing_url = (sync_row or {}).get("chatgpt_project_url") or None
        saved_hash = (sync_row or {}).get("refs_hash") or ""

        if existing_url and saved_hash == refs_hash and refs_hash:
            # Refs unchanged: jump straight into the ChatGPT Project without re-uploading
            proj_url = await self._open_or_create_chatgpt_project(page, project_name, existing_url=existing_url)
            if proj_url == existing_url:
                self._log_project_note(
                    f"استفاده مجدد از رفرنس‌های پروژه «{project_name}» بدون آپلود مجدد ({', '.join(filenames)})"
                )
                return proj_url
            # Saved project URL was missing/deleted on ChatGPT and a fresh project was created: upload refs into it
            await self._upload_project_files(page, staged_paths, clear_old=False)
            _db.ex(
                "INSERT INTO chatgpt_project_sync("
                "account_id, project_id, chatgpt_project_url, chatgpt_project_name, refs_hash, ref_filenames, supported, last_synced_at, last_error"
                ") VALUES(?,?,?,?,?,?,1,?,NULL) "
                "ON CONFLICT(account_id, project_id) DO UPDATE SET "
                "chatgpt_project_url=excluded.chatgpt_project_url, "
                "chatgpt_project_name=excluded.chatgpt_project_name, "
                "refs_hash=excluded.refs_hash, "
                "ref_filenames=excluded.ref_filenames, "
                "supported=1, last_synced_at=excluded.last_synced_at, last_error=NULL",
                (aid, int(project_id), proj_url, project_name, refs_hash, json.dumps(filenames, ensure_ascii=False), _db.now()),
            )
            self._log_project_note(
                f"پروژه قبلی «{project_name}» یافت نشد؛ پروژه جدید در ChatGPT ساخته و رفرنس‌ها ({', '.join(filenames)}) همگام‌سازی شد."
            )
            return proj_url

        # First upload or refs changed -> open/create ChatGPT Project and sync files once
        proj_url = await self._open_or_create_chatgpt_project(page, project_name, existing_url=existing_url)
        await self._upload_project_files(page, staged_paths, clear_old=bool(sync_row))
        _db.ex(
            "INSERT INTO chatgpt_project_sync("
            "account_id, project_id, chatgpt_project_url, chatgpt_project_name, refs_hash, ref_filenames, supported, last_synced_at, last_error"
            ") VALUES(?,?,?,?,?,?,1,?,NULL) "
            "ON CONFLICT(account_id, project_id) DO UPDATE SET "
            "chatgpt_project_url=excluded.chatgpt_project_url, "
            "chatgpt_project_name=excluded.chatgpt_project_name, "
            "refs_hash=excluded.refs_hash, "
            "ref_filenames=excluded.ref_filenames, "
            "supported=1, last_synced_at=excluded.last_synced_at, last_error=NULL",
            (aid, int(project_id), proj_url, project_name, refs_hash, json.dumps(filenames, ensure_ascii=False), _db.now()),
        )
        self._log_project_note(
            f"رفرنس‌های پروژه «{project_name}» با نام انگلیسی ({', '.join(filenames)}) در پروژه ChatGPT اکانت «{self.account['name']}» همگام‌سازی شد."
        )
        return proj_url

    def _project_recently_failed(self, project_id: int, cooldown_sec: int = 600) -> bool:
        """True if the Project/@ flow failed for this account within `cooldown_sec`,
        so following images go straight to direct upload instead of re-failing slowly."""
        from datetime import datetime
        from .. import db as _db

        try:
            row = _db.one(
                "SELECT supported, last_synced_at FROM chatgpt_project_sync WHERE account_id=? AND project_id=?",
                (int(self.account["id"]), project_id),
            )
            if not row or row.get("supported") != 0 or not row.get("last_synced_at"):
                return False
            age = (datetime.now() - datetime.fromisoformat(row["last_synced_at"])).total_seconds()
            return 0 <= age < cooldown_sec
        except Exception:
            return False

    async def _send_with_mentions(self, page, text: str, filenames: list[str]) -> None:
        """Type @ mentions for each English-named project file, then paste prompt and send."""
        box = page.locator(self.sel["prompt_box"]).first
        if not await box.count():
            raise _ProjectMentionFallback("کادر پرامپت داخل پروژه ChatGPT پیدا نشد")
        await box.click()
        await page.wait_for_timeout(200)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")

        pop_sel = self.sel.get(
            "mention_popover_items",
            "[role='listbox'] [role='option'], [role='menu'] [role='menuitem'], [data-testid*='mention'] button",
        )
        for fname in filenames:
            stem = Path(fname).stem
            await page.keyboard.type(f"@{stem}", delay=25)
            matched = False
            deadline = time.time() + 4.0
            while time.time() < deadline:
                items = page.locator(pop_sel)
                cnt = await items.count()
                if cnt > 0:
                    texts: list[str | None] = []
                    for i in range(min(cnt, 15)):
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
                        await items.nth(chosen_idx).click()
                        matched = True
                        break
                await page.wait_for_timeout(250)
            if not matched:
                raise _ProjectMentionFallback(f"انتخاب فایل {fname} از منوی @ در ChatGPT ممکن نشد")
            await page.keyboard.type(" ", delay=15)
            await page.wait_for_timeout(200)

        norm_text = text.replace("\r\n", "\n")
        await page.keyboard.press("Shift+Enter")
        try:
            before_paste_len = len((await box.inner_text()).strip())
        except Exception:
            before_paste_len = 0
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
            pasted = (len(cur) - before_paste_len) >= max(1, int(len(norm_text.strip()) * 0.4))
        except Exception:
            pasted = False
        if not pasted:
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
        deadline = time.time() + 60
        while time.time() < deadline:
            await self._check_blockers(page)
            if await send.count() and await send.is_enabled():
                await send.click()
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

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        from .. import db as _db, skill_loader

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
        want_projects = bool(self.settings.get("web_use_chatgpt_projects", True))
        use_projects = want_projects and bool(project_id) and bool(ref_paths)
        use_chat_mentions = (
            bool(self.settings.get("web_reuse_refs_in_chat", True))
            and bool(project_id)
            and bool(ref_paths)
        )
        if use_projects:
            pid_int = int(project_id)
            aid_int = int(self.account["id"])
            if self._project_recently_failed(pid_int):
                use_projects = False  # skip a flow that just failed; retry after the cooldown
            elif use_chat_mentions:
                try:
                    existing_sync = _db.one(
                        "SELECT supported, chatgpt_project_url, refs_hash FROM chatgpt_project_sync "
                        "WHERE account_id=? AND project_id=?",
                        (aid_int, pid_int),
                    )
                    if (
                        existing_sync
                        and int(existing_sync.get("supported") or 0) == 1
                        and not (existing_sync.get("chatgpt_project_url") or "").strip()
                        and bool((existing_sync.get("refs_hash") or "").strip())
                    ):
                        use_projects = False
                except Exception:
                    pass

        async with self._lock():
            # Image generation is disabled in Temporary Chat on ChatGPT; always open a fresh regular chat.
            page = await self._new_chat(temporary=False)  # independent tab per image
            try:
                sent_via_project = False
                staged_paths: list[Path] = []
                filenames: list[str] = []
                refs_hash = ""
                if use_projects:
                    staged_paths, filenames, refs_hash = skill_loader.prepare_named_refs(
                        int(project_id), ref_paths=ref_paths, english_slug=english_slug
                    )
                    if staged_paths and filenames:
                        proj_ready = False
                        try:
                            await self._ensure_chatgpt_project_and_refs(
                                page,
                                int(project_id),
                                project_name or english_slug or f"Project {project_id}",
                                staged_paths,
                                filenames,
                                refs_hash,
                            )
                            proj_ready = True
                        except (AuthError, BotCheckError, RateLimitError):
                            raise
                        except Exception as proj_err:
                            reason = str(proj_err)[:260]
                            if use_chat_mentions:
                                self._log_project_note(
                                    f"پروژه ChatGPT در اکانت «{self.account['name']}» در دسترس نبود ({reason})؛ سوئیچ خودکار به استفاده مجدد با @ در چت معمولی."
                                )
                            else:
                                self._log_project_note(
                                    f"پروژه/@ در اکانت «{self.account['name']}» در دسترس نبود ({reason})؛ بازگشت خودکار به آپلود مستقیم رفرنس."
                                )
                                try:
                                    _db.ex(
                                        "INSERT INTO chatgpt_project_sync(account_id,project_id,supported,last_error,last_synced_at) VALUES(?,?,0,?,?) "
                                        "ON CONFLICT(account_id,project_id) DO UPDATE SET supported=0, last_error=excluded.last_error, last_synced_at=excluded.last_synced_at",
                                        (int(self.account["id"]), int(project_id), reason, _db.now()),
                                    )
                                except Exception:
                                    pass
                            await self._safe_close_page(page)
                            page = await self._new_chat(temporary=False)
                        if proj_ready:
                            try:
                                await self._send_with_mentions(page, full_prompt, filenames)
                                sent_via_project = True
                            except (AuthError, BotCheckError, RateLimitError):
                                raise
                            except Exception as mention_err:
                                reason = str(mention_err)[:260]
                                use_chat_mentions = False
                                self._log_project_note(
                                    f"پروژه/@ در اکانت «{self.account['name']}» در دسترس نبود ({reason})؛ بازگشت خودکار به آپلود مستقیم رفرنس."
                                )
                                try:
                                    _db.ex(
                                        "INSERT INTO chatgpt_project_sync(account_id,project_id,supported,last_error,last_synced_at) VALUES(?,?,0,?,?) "
                                        "ON CONFLICT(account_id,project_id) DO UPDATE SET supported=0, last_error=excluded.last_error, last_synced_at=excluded.last_synced_at",
                                        (int(self.account["id"]), int(project_id), reason, _db.now()),
                                    )
                                except Exception:
                                    pass
                                await self._safe_close_page(page)
                                page = await self._new_chat(temporary=False)
                if not sent_via_project and use_chat_mentions:
                    if not staged_paths or not filenames:
                        staged_paths, filenames, refs_hash = skill_loader.prepare_named_refs(
                            int(project_id), ref_paths=ref_paths, english_slug=english_slug
                        )
                    if staged_paths and filenames:
                        aid = int(self.account["id"])
                        pid = int(project_id)
                        sync_row = _db.one(
                            "SELECT * FROM chatgpt_project_sync WHERE account_id=? AND project_id=?",
                            (aid, pid),
                        )
                        saved_hash = (sync_row or {}).get("refs_hash") or ""
                        if saved_hash == refs_hash and refs_hash:
                            if not self._project_recently_failed(pid):
                                try:
                                    await self._send_with_mentions(page, full_prompt, filenames)
                                    sent_via_project = True
                                    self._log_project_note(
                                        f"استفاده مجدد از رفرنس‌ها در چت معمولی بدون آپلود مجدد ({', '.join(filenames)})"
                                    )
                                except (AuthError, BotCheckError, RateLimitError):
                                    raise
                                except Exception as mention_err:
                                    reason = str(mention_err)[:260]
                                    self._log_project_note(
                                        f"فراخوانی @ در چت معمولی اکانت «{self.account['name']}» ممکن نشد ({reason})؛ بازگشت خودکار به آپلود مستقیم رفرنس."
                                    )
                                    try:
                                        _db.ex(
                                            "UPDATE chatgpt_project_sync SET supported=0, last_error=?, last_synced_at=? "
                                            "WHERE account_id=? AND project_id=?",
                                            (reason, _db.now(), aid, pid),
                                        )
                                    except Exception:
                                        pass
                                    await self._safe_close_page(page)
                                    page = await self._new_chat(temporary=False)
                        else:
                            await self._send(page, full_prompt, [str(p) for p in staged_paths])
                            try:
                                _db.ex(
                                    "INSERT INTO chatgpt_project_sync("
                                    "account_id, project_id, chatgpt_project_url, chatgpt_project_name, refs_hash, ref_filenames, supported, last_synced_at, last_error"
                                    ") VALUES(?,?,'',?,?,?,1,?,NULL) "
                                    "ON CONFLICT(account_id, project_id) DO UPDATE SET "
                                    "chatgpt_project_url='', "
                                    "chatgpt_project_name=excluded.chatgpt_project_name, "
                                    "refs_hash=excluded.refs_hash, "
                                    "ref_filenames=excluded.ref_filenames, "
                                    "supported=1, last_synced_at=excluded.last_synced_at, last_error=NULL",
                                    (
                                        aid,
                                        pid,
                                        project_name or english_slug or f"Project {pid}",
                                        refs_hash,
                                        json.dumps(filenames, ensure_ascii=False),
                                        _db.now(),
                                    ),
                                )
                            except Exception:
                                pass
                            self._log_project_note(
                                f"رفرنس‌های پروژه با نام انگلیسی ({', '.join(filenames)}) در چت معمولی اکانت «{self.account['name']}» آپلود شد؛ تصاویر بعدی با @ فراخوانی می‌شوند."
                            )
                            sent_via_project = True

                if not sent_via_project:
                    upload_list = [str(p) for p in staged_paths] if staged_paths else ref_paths
                    await self._send(page, full_prompt, upload_list)

                deadline = time.time() + timeout
                last_src, stable_since = None, 0.0
                finished_no_img_since: float | None = None
                retries_clicked = 0
                while time.time() < deadline:
                    await self._check_blockers(page)
                    found = await self._find_generated_image(page)
                    streaming = await page.locator(self.sel["stop_button"]).count()
                    if found and found.get("src"):
                        finished_no_img_since = None
                        src = found["src"]
                        if src == last_src:
                            if not streaming and time.time() - stable_since > 4:
                                raw = await self._fetch(page, src)
                                return finalize_image(
                                    raw,
                                    out_path,
                                    crop_16_9=bool(self.settings.get("crop_16_9", True)),
                                    target_width=int(tw) if tw else None,
                                    target_height=int(th) if th else None,
                                )
                        else:
                            last_src, stable_since = src, time.time()
                    else:
                        if not streaming and retries_clicked < 2 and await self._maybe_click_retry(page):
                            retries_clicked += 1
                            finished_no_img_since = None
                            continue
                        reply = await self._extract_last_assistant_text(page)
                        if not streaming and reply.strip():
                            finished_no_img_since = finished_no_img_since or time.time()
                            if time.time() - finished_no_img_since > 20:
                                if self._match_rate_limit(reply):
                                    raise RateLimitError(f"محدودیت ChatGPT: {reply[:220]}")
                                dbg = await self._save_debug_screenshot(page, "no_image")
                                raise ProviderError(
                                    f"پاسخ ChatGPT بدون تصویر تمام شد: {reply[:240]}" + (f" (اسکرین‌شات: {dbg})" if dbg else "")
                                )
                        else:
                            finished_no_img_since = None
                    await page.wait_for_timeout(2000)
                dbg = await self._save_debug_screenshot(page, "image_timeout")
                raise ProviderError("تصویر در زمان مقرر ساخته نشد" + (f" (اسکرین‌شات: {dbg})" if dbg else ""))
            except (AuthError, BotCheckError, RateLimitError, ProviderError):
                raise
            except Exception as e:
                if self._is_disconnect_err(e):
                    await self.close()
                    raise ProviderError("اتصال با پنجره کروم قطع شد؛ اتصال مجدد برقرار می‌شود.") from e
                raise
            finally:
                await self._safe_close_page(page)

    async def _fetch(self, page, src: str) -> bytes:
        # First try in-page fetch with browser cookies (handles blob:, data:, and authenticated estuary/content URLs)
        try:
            b64 = await page.evaluate(
                """async (u) => {
                    const res = await fetch(u, { credentials: 'include' });
                    if (!res.ok) throw new Error('HTTP ' + res.status);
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
        # Fallback 1: Playwright request context
        if not (src.startswith("blob:") or src.startswith("data:")):
            try:
                r = await page.request.get(src)
                if r.ok:
                    return await r.body()
            except Exception:
                pass
        # Fallback 2: Screenshot the rendered generated image element directly
        try:
            loc = page.locator(f"img[src='{src}'], img[currentSrc='{src}']").last
            if await loc.count():
                return await loc.screenshot(timeout=10000)
        except Exception:
            pass
        raise ProviderError("دانلود تصویر ساخته‌شده از ChatGPT ناموفق بود")


_login_watchers: dict[int, asyncio.Task] = {}


def is_watching_login(aid: int) -> bool:
    t = _login_watchers.get(int(aid))
    return bool(t and not t.done())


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
                    if signed_in:
                        if browser.contexts:
                            await _save_session_state(browser.contexts[0], _resolve_profile_dir(account))
                        on_signed_in(aid, email)
                        # Let Chrome flush its SQLite cookies, then close the login browser cleanly
                        await asyncio.sleep(1.2)
                        try:
                            cdp = await browser.new_browser_cdp_session()
                            await cdp.send("Browser.close")
                        except Exception:
                            pass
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


async def test_web_account(account: dict, settings: dict) -> dict:
    """Check whether the web profile is open/launchable and signed into ChatGPT."""
    prov = WebProvider(account, settings)
    try:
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
