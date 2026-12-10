"""Offline publish-outcome polling: navigation must not abort the verdict."""
from __future__ import annotations

import unittest

from zhihu_publisher.publisher import PlaywrightError, _verify_outcome


class _FakePage:
    """Minimal Page stand-in: evaluate yields scripted states or raises."""

    def __init__(self, states: list[dict], *, destroy_once: bool = False,
                 error: PlaywrightError | None = None) -> None:
        self._states = list(states)
        self._destroy_once = destroy_once
        self._error = error
        self.waits = 0

    def evaluate(self, _script: str):
        if self._destroy_once:
            self._destroy_once = False
            raise PlaywrightError(
                "Page.evaluate: Execution context was destroyed, "
                "most likely because of a navigation"
            )
        if self._error is not None:
            raise self._error
        state = self._states.pop(0) if len(self._states) > 1 else self._states[0]
        return state

    def wait_for_timeout(self, _ms: int) -> None:
        self.waits += 1


def _canonical(title: str = "示例标题", article_id: str = "123") -> dict:
    return {
        "url": f"https://zhuanlan.zhihu.com/p/{article_id}",
        "documentTitle": f"{title} - 知乎",
        "heading": title,
    }


class VerifyOutcomeTests(unittest.TestCase):
    def test_navigation_during_poll_is_retried_not_fatal(self) -> None:
        page = _FakePage([_canonical()], destroy_once=True)
        outcome = _verify_outcome(page, "示例标题", 2000)
        self.assertEqual(outcome["status"], "published")
        self.assertEqual(outcome["article_id"], "123")
        self.assertEqual(page.waits, 1)

    def test_other_page_errors_still_propagate(self) -> None:
        page = _FakePage([_canonical()], error=PlaywrightError("Target closed"))
        with self.assertRaises(PlaywrightError):
            _verify_outcome(page, "示例标题", 2000)

    def test_edit_url_poll_returns_unconfirmed(self) -> None:
        page = _FakePage([
            {
                "url": "https://zhuanlan.zhihu.com/p/123/edit",
                "documentTitle": "写文章 - 知乎",
                "heading": "",
            }
        ])
        outcome = _verify_outcome(page, "示例标题", 300)
        self.assertEqual(outcome["status"], "unconfirmed")


if __name__ == "__main__":
    unittest.main()
