"""Offline desktop login and platform launch checks."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from zhihu_publisher.browser import (
    NotLoggedInError, ZhihuError, _browser_args, _interactive_login, _user_agent,
    goto_settled, login, session_z_c0, warm_up,
)


class DesktopLoginTests(unittest.TestCase):
    @patch("zhihu_publisher.browser._interactive_login")
    def test_headed_login_uses_desktop_flow_without_cookie(self, interactive: MagicMock) -> None:
        interactive.return_value = {"ok": True, "user": {"id": "me"}}
        self.assertEqual(login(headed=True)["user"]["id"], "me")
        interactive.assert_called_once_with(timeout_s=300)
        with self.assertRaises(ZhihuError):
            login(headed=True, z_co="cookie")

    @patch("zhihu_publisher.browser.platform.system", return_value="Windows")
    def test_windows_launch_omits_linux_only_flags(self, _system: MagicMock) -> None:
        args = _browser_args()["args"]
        self.assertNotIn("--no-sandbox", args)
        self.assertNotIn("--disable-dev-shm-usage", args)
        browser = MagicMock(version="143.0.0.0")
        agent = _user_agent(browser)
        self.assertIn("Windows NT 10.0", agent)
        self.assertIn("Chrome/143.0.0.0", agent)
        self.assertNotIn("HeadlessChrome", agent)

    @patch("zhihu_publisher.browser.print")
    @patch("zhihu_publisher.browser.is_logged_in")
    @patch("zhihu_publisher.browser.make_context")
    @patch("zhihu_publisher.browser.sync_playwright")
    def test_desktop_login_saves_only_after_session_verification(
        self, sync_playwright: MagicMock, make_context: MagicMock,
        is_logged_in: MagicMock, _print: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = MagicMock()
            make_context.return_value = context
            page = context.new_page.return_value
            page.is_closed.return_value = False
            sync_playwright.return_value.__enter__.return_value = MagicMock()
            is_logged_in.side_effect = [
                (False, {"status": 401}),
                (True, {"id": "me", "name": "Test"}),
            ]
            session_file = Path(tmp) / "state" / "session.json"
            with patch("zhihu_publisher.browser.cfg.STATE_DIR", session_file.parent), \
                 patch("zhihu_publisher.browser.cfg.SESSION_FILE", session_file):
                result = _interactive_login(timeout_s=10)
            self.assertEqual(result["user"]["id"], "me")
            self.assertEqual(is_logged_in.call_count, 2)
            context.storage_state.assert_called_once_with(path=str(session_file))
            context.close.assert_called_once()


class _Response:
    def __init__(self, status: int) -> None:
        self.status = status
        self.ok = status < 400


class _FakePage:
    """Duck-typed Playwright Page: records navigations, replays canned responses."""

    def __init__(self, statuses: list[int]) -> None:
        self.statuses = list(statuses)
        self.urls: list[str] = []
        self.waits: list[int] = []
        self.closed = False

    def goto(self, url: str, *, wait_until: str = "domcontentloaded") -> _Response | None:
        self.urls.append(url)
        return _Response(self.statuses.pop(0)) if self.statuses else None

    def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self.page = page

    def new_page(self) -> _FakePage:
        return self.page


class ColdStart403Tests(unittest.TestCase):
    def test_goto_settled_retries_the_403_shell_then_succeeds(self) -> None:
        page = _FakePage([403, 200])
        response = goto_settled(page, "https://zhuanlan.zhihu.com/p/123", attempts=3, delay_ms=10)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(page.urls), 2)
        self.assertEqual(page.waits, [10])

    def test_goto_settled_returns_last_response_when_all_attempts_are_403(self) -> None:
        page = _FakePage([403, 403, 403])
        response = goto_settled(page, "https://zhuanlan.zhihu.com/p/123", attempts=3, delay_ms=10)
        self.assertEqual(response.status, 403)
        self.assertEqual(len(page.urls), 3)
        self.assertEqual(page.waits, [10, 10])

    def test_warm_up_spends_one_throwaway_navigation_and_closes_the_page(self) -> None:
        from zhihu_publisher import config as cfg

        page = _FakePage([200])
        warm_up(_FakeContext(page), settle_ms=5)
        self.assertEqual(page.urls, [cfg.HOME_URL])
        self.assertEqual(page.waits, [5])
        self.assertTrue(page.closed)


class SessionCookieTests(unittest.TestCase):
    def test_reads_z_c0_from_the_saved_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "session.json"
            state.write_text(
                '{"cookies": [{"name": "d_c0", "value": "dev"}, '
                '{"name": "z_c0", "value": "token"}]}',
                encoding="utf-8",
            )
            with patch("zhihu_publisher.browser.cfg.SESSION_FILE", state):
                self.assertEqual(session_z_c0(), "token")

    def test_missing_session_and_missing_cookie_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent.json"
            with patch("zhihu_publisher.browser.cfg.SESSION_FILE", missing):
                with self.assertRaises(NotLoggedInError):
                    session_z_c0()
            no_cookie = Path(tmp) / "no-cookie.json"
            no_cookie.write_text('{"cookies": [{"name": "d_c0", "value": "dev"}]}',
                                 encoding="utf-8")
            with patch("zhihu_publisher.browser.cfg.SESSION_FILE", no_cookie):
                with self.assertRaises(NotLoggedInError):
                    session_z_c0()


if __name__ == "__main__":
    unittest.main()
