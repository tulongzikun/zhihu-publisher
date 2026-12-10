"""Browser + session management.

Cookie login works on headless hosts. On desktop systems, --headed opens a
browser for an interactive login. Both paths persist Playwright storage_state.
"""
from __future__ import annotations

import json
import platform
import sys
import time
from typing import Any

from playwright.sync_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Playwright,
    Response,
    sync_playwright,
)

from . import config as cfg


class ZhihuError(RuntimeError):
    """Base error for user-facing failures."""


class NotLoggedInError(ZhihuError):
    """No usable Zhihu session."""


class BlockedError(ZhihuError):
    """Login wall / captcha / rate limit blocking the operation."""


def _browser_args() -> dict[str, Any]:
    chromium_args = ["--disable-blink-features=AutomationControlled"]
    if platform.system() == "Linux":
        chromium_args += ["--no-sandbox", "--disable-dev-shm-usage"]
    args: dict[str, Any] = dict(
        headless=True,
        args=chromium_args,
    )
    if cfg.CHROMIUM_EXECUTABLE_PATH:
        args["executable_path"] = cfg.CHROMIUM_EXECUTABLE_PATH
    return args


def _user_agent(browser: Any) -> str:
    """Match the host OS and launched Chromium version without HeadlessChrome."""
    os_token = {
        "Windows": "Windows NT 10.0; Win64; x64",
        "Darwin": "Macintosh; Intel Mac OS X 10_15_7",
    }.get(platform.system(), "X11; Linux x86_64")
    major = str(browser.version).split(".", 1)[0]
    return (f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36")


def make_context(pw: Playwright, *, headless: bool = True,
                 storage_state: str | None = None) -> BrowserContext:
    browser = pw.chromium.launch(**{**_browser_args(), "headless": headless})
    ctx_kwargs: dict[str, Any] = dict(
        user_agent=_user_agent(browser),
        viewport={"width": 1366, "height": 900},
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
    )
    if storage_state:
        ctx_kwargs["storage_state"] = storage_state
    context = browser.new_context(**ctx_kwargs)
    context.set_default_timeout(cfg.DEFAULT_TIMEOUT_MS)
    return context


def have_session() -> bool:
    return cfg.SESSION_FILE.exists()


# --- cookie parsing ---------------------------------------------------------

def _parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """Parse a 'name=value; name2=value2' string (or a raw Cookie: header)."""
    header = header.strip()
    if header.lower().startswith("cookie:"):
        header = header.split(":", 1)[1].strip()
    cookies: list[dict[str, Any]] = []
    for part in header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies.append(_cookie_dict(name.strip(), value.strip()))
    return cookies


def _parse_cookie_file(path: str) -> list[dict[str, Any]]:
    """Accept a Playwright JSON cookie array or a Netscape cookies.txt."""
    raw = open(path, encoding="utf-8").read().strip()
    if raw.startswith("[") or raw.startswith("{"):
        data = json.loads(raw)
        items = data if isinstance(data, list) else data.get("cookies", [])
        out = []
        for c in items:
            out.append(_cookie_dict(c.get("name", ""), c.get("value", ""),
                                    domain=c.get("domain", cfg.COOKIE_DOMAIN),
                                    path=c.get("path", "/")))
        return out
    cookies = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) >= 7:
            domain, _path, _secure, _expires, name, value = fields[:6]
            cookies.append(_cookie_dict(name, value, domain=domain))
    return cookies


def _cookie_dict(name: str, value: str, *, domain: str = cfg.COOKIE_DOMAIN,
                 path: str = "/") -> dict[str, Any]:
    return {
        "name": name, "value": value,
        "domain": domain, "path": path,
        "secure": True, "httpOnly": name in {"z_c0", "d_c0"}, "sameSite": "Lax",
    }


def collect_login_cookies(*, z_co: str | None = None, d_co: str | None = None,
                          cookie_header: str | None = None,
                          cookie_file: str | None = None) -> list[dict[str, Any]]:
    cookies: list[dict[str, Any]] = []
    if cookie_file:
        cookies += _parse_cookie_file(cookie_file)
    if cookie_header:
        cookies += _parse_cookie_header(cookie_header)
    if z_co:
        cookies.append(_cookie_dict("z_c0", z_co.strip().strip('"')))
    if d_co:
        cookies.append(_cookie_dict("d_c0", d_co.strip().strip('"')))
    # de-dup by name, later wins
    by_name = {c["name"]: c for c in cookies}
    if not by_name.get("z_c0"):
        raise NotLoggedInError(
            "No z_c0 cookie provided. Zhihu needs the z_c0 auth token. "
            "Get it from your browser (DevTools > Application > Cookies > zhihu.com)."
        )
    return list(by_name.values())


# --- session actions --------------------------------------------------------

def is_logged_in(context: BrowserContext) -> tuple[bool, dict[str, Any]]:
    """Hit /api/v4/me; 200 + JSON with an id means the session is valid."""
    try:
        resp = context.request.get(
            cfg.ME_API_URL, headers={"Referer": cfg.HOME_URL, "Accept": "application/json, text/plain, */*"}
        )
        if resp.ok:
            data = resp.json()
            if data and data.get("id"):
                return True, data
        return False, {"status": resp.status, "body": (resp.text()[:300])}
    except PlaywrightError as e:
        return False, {"error": str(e)}


def login(*, z_co: str | None = None, d_co: str | None = None,
          cookie_header: str | None = None, cookie_file: str | None = None,
          headed: bool = False, timeout_s: int = 300) -> dict[str, Any]:
    """Authenticate through supplied cookies or an interactive desktop browser."""
    if headed:
        if any((z_co, d_co, cookie_header, cookie_file)):
            raise ZhihuError("Use --headed for interactive login, or supply cookies without --headed.")
        return _interactive_login(timeout_s=timeout_s)
    cookies = collect_login_cookies(z_co=z_co, d_co=d_co, cookie_header=cookie_header,
                                    cookie_file=cookie_file)
    with sync_playwright() as pw:
        context = make_context(pw, headless=True)
        try:
            context.add_cookies(cookies)
            # touch the site so the storage_state captures domain cookies properly
            page = context.new_page()
            try:
                page.goto(cfg.HOME_URL, wait_until="domcontentloaded")
            finally:
                page.close()
            ok, info = is_logged_in(context)
            if not ok:
                raise NotLoggedInError(f"z_c0 rejected by Zhihu. Response: {info}")
            cfg.STATE_DIR.mkdir(parents=True, exist_ok=True)
            context.storage_state(path=str(cfg.SESSION_FILE))
            return {"ok": True, "user": _summarize_user(info)}
        finally:
            context.close()


def _interactive_login(timeout_s: int = 300) -> dict[str, Any]:
    """Wait for the user to log in on Zhihu's home page, then save the session."""
    with sync_playwright() as pw:
        context = make_context(pw, headless=False)
        try:
            page = context.new_page()
            page.goto(cfg.HOME_URL, wait_until="domcontentloaded")
            print(f"Log in in the opened Zhihu browser window; waiting up to {timeout_s} seconds.",
                  file=sys.stderr)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if page.is_closed():
                    raise NotLoggedInError("Login window was closed before a session was verified.")
                ok, info = is_logged_in(context)
                if ok:
                    cfg.STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
                    context.storage_state(path=str(cfg.SESSION_FILE))
                    return {"ok": True, "user": _summarize_user(info)}
                page.wait_for_timeout(2000)
            raise NotLoggedInError(f"Interactive login timed out after {timeout_s} seconds.")
        finally:
            context.close()


def session_z_c0() -> str:
    """Return the z_c0 cookie of the saved session, or raise if it is missing."""
    if not cfg.SESSION_FILE.exists():
        raise NotLoggedInError(f"no session file at {cfg.SESSION_FILE}; run `login --headed` first.")
    data = json.loads(cfg.SESSION_FILE.read_text(encoding="utf-8"))
    for cookie in data.get("cookies", []):
        if cookie.get("name") == "z_c0" and cookie.get("value"):
            return str(cookie["value"])
    raise NotLoggedInError("the saved session has no z_c0 cookie; re-run `login --headed`.")


def status() -> dict[str, Any]:
    if not have_session():
        return {"logged_in": False, "reason": f"no session file at {cfg.SESSION_FILE}"}
    with sync_playwright() as pw:
        context = make_context(pw, headless=True, storage_state=str(cfg.SESSION_FILE))
        try:
            ok, info = is_logged_in(context)
            return {"logged_in": ok, "user": _summarize_user(info) if ok else None,
                    "detail": None if ok else info}
        finally:
            context.close()


def _summarize_user(info: dict[str, Any]) -> dict[str, Any]:
    return {k: info.get(k) for k in ("id", "name", "headline", "url_token") if k in info}


def warm_up(context: BrowserContext, *, url: str | None = None,
            settle_ms: int = 1200) -> None:
    """Absorb Zhihu's cold-start 403 with one throwaway same-context navigation.

    On a brand-new context, the first navigation to zhuanlan.zhihu.com/p/<id>
    answers 403 (anti-bot shell) even with a valid session; the next request in
    the same context answers 200. The shell still renders the article, so this
    is about the HTTP status the fail-safe gates check, not about content.
    """
    page = context.new_page()
    try:
        page.goto(url or cfg.HOME_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(settle_ms)
    except PlaywrightError:
        pass
    finally:
        page.close()


def goto_settled(page: Page, url: str, *, wait_until: str = "domcontentloaded",
                 attempts: int = 3, delay_ms: int = 900) -> Response | None:
    """Navigate, retrying while Zhihu answers with its 403 anti-bot shell.

    The first request for a zhuanlan article URL in a fresh context answers 403
    even for a logged-in session (the shell still renders the page), and the
    same URL answers 200 on a retry. Only GET navigations pass through here, so
    retrying is safe to do before any write.
    """
    response: Response | None = None
    for attempt in range(max(1, attempts)):
        response = page.goto(url, wait_until=wait_until)
        if response is not None and response.status != 403:
            return response
        if attempt + 1 < attempts:
            page.wait_for_timeout(delay_ms)
    return response


def open_publish_context(*, headless: bool = True):
    """Context manager yielding an authenticated BrowserContext for publishing."""
    from contextlib import contextmanager

    if not have_session():
        raise NotLoggedInError(
            f"Not logged in. Run: {sys.argv[0]} login --z-co <token>  "
            f"(get z_c0 from your browser's DevTools > Cookies > zhihu.com)"
        )
    pw_cm = sync_playwright().start()
    try:
        context = make_context(pw_cm, headless=headless,
                               storage_state=str(cfg.SESSION_FILE))
        warm_up(context)
        ok, info = is_logged_in(context)
        if not ok:
            context.close()
            pw_cm.stop()
            raise NotLoggedInError(f"Session expired or invalid. Re-run login. Detail: {info}")

        @contextmanager
        def _ctx():
            try:
                yield context
            finally:
                context.close()
                pw_cm.stop()

        return _ctx()
    except Exception:
        try:
            pw_cm.stop()
        except Exception:
            pass
        raise
