"""Offline checks for the safeguards around an existing article update."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from zhihu_publisher.browser import ZhihuError
from zhihu_publisher.markdown import compile_article
from zhihu_publisher.updater import (
    _await_title,
    _preflight,
    _read_public,
    normalize_article_id,
    update,
)


class ArticleIdTests(unittest.TestCase):
    def test_large_id_is_kept_as_text_and_other_hosts_are_rejected(self) -> None:
        article_id = "1234567890123456789"
        self.assertEqual(normalize_article_id(article_id), article_id)
        self.assertEqual(
            normalize_article_id(f"https://zhuanlan.zhihu.com/p/{article_id}"), article_id
        )
        for bad in ("https://evil.example/p/123", "https://zhuanlan.zhihu.com/p/123/edit",
                    "123; rm -rf /", "http://zhuanlan.zhihu.com/p/123"):
            with self.subTest(bad=bad), self.assertRaises(ZhihuError):
                normalize_article_id(bad)


class PreflightTests(unittest.TestCase):
    @patch("zhihu_publisher.updater._request_json")
    @patch("zhihu_publisher.updater.is_logged_in", return_value=(True, {"id": "me"}))
    def test_other_authors_article_is_rejected_before_opening_editor(
        self, _me: MagicMock, request_json: MagicMock
    ) -> None:
        request_json.return_value = {"id": "123", "title": "Old", "author": {"id": "other"}}
        page = MagicMock()
        with self.assertRaisesRegex(ZhihuError, "not owned"):
            _preflight(MagicMock(), page, "123")
        page.goto.assert_not_called()

    @patch("zhihu_publisher.updater._request_json")
    def test_wrong_edit_draft_id_is_rejected_before_writing(self, request_json: MagicMock) -> None:
        request_json.side_effect = [
            {"id": "123", "title": "Old"},
            {"id": "999", "title": "Other draft"},
        ]
        page = MagicMock(url="https://zhuanlan.zhihu.com/p/123")
        page.goto.return_value.ok = True
        with self.assertRaisesRegex(ZhihuError, "Edit draft API"):
            _preflight(MagicMock(), page, "123")
        page.goto.assert_called_once_with("https://zhuanlan.zhihu.com/p/123",
                                          wait_until="domcontentloaded")


class PublicVerificationTests(unittest.TestCase):
    @patch("zhihu_publisher.updater._published_body", return_value=MagicMock())
    @patch("zhihu_publisher.updater._read_editor")
    def test_same_title_without_replacement_body_cannot_confirm(
        self, read_editor: MagicMock, _body: MagicMock
    ) -> None:
        article = compile_article("# New title\n\nNew body.\n")
        page = MagicMock(url="https://zhuanlan.zhihu.com/p/123")
        page.locator.return_value.first.inner_text.return_value = "New title"
        read_editor.return_value = {
            "text": "Old body.", "textLength": 9,
            "signals": {key: 0 for key in article.expected},
        }
        result = _read_public(page, article, "123")
        self.assertEqual(result["status"], "unconfirmed")
        read_editor.return_value["text"] = "New body."
        self.assertEqual(_read_public(page, article, "123")["status"], "confirmed")
        page.url = "https://zhuanlan.zhihu.com/p/999"
        self.assertEqual(_read_public(page, article, "123")["status"], "unconfirmed")


class UpdateFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.file = str(Path(self.tmp.name) / "article.md")
        Path(self.file).write_text("# New title\n\nNew body.\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, direct: bool, outcome: dict | None = None,
             public: dict | None = None) -> tuple[dict, MagicMock, MagicMock]:
        page = MagicMock(url="https://zhuanlan.zhihu.com/p/123/edit")
        context = MagicMock()
        context.new_page.return_value = page
        cm = MagicMock()
        cm.__enter__.return_value = context
        loc = MagicMock()
        loc.input_value.return_value = "New title"
        with patch("zhihu_publisher.updater.open_publish_context", return_value=cm), \
             patch("zhihu_publisher.updater._preflight", return_value={
                 "original_title": "Old title", "url": "https://zhuanlan.zhihu.com/p/123"
             }), \
             patch("zhihu_publisher.updater._first_visible", return_value=loc), \
             patch("zhihu_publisher.updater._preupload_images", return_value={
                 "status": "skipped", "map": {}
             }), \
             patch("zhihu_publisher.updater._paste_html", return_value="clipboard"), \
             patch("zhihu_publisher.updater._wait_for_images", return_value={
                 "status": "skipped"
             }), \
             patch("zhihu_publisher.updater._verify_editor", return_value={
                 "status": "confirmed"
             }), \
             patch("zhihu_publisher.updater._assert_not_blocked"), \
             patch("zhihu_publisher.updater._click_publish", return_value={
                 "clicked_primary": True
             }) as click_publish, \
             patch("zhihu_publisher.updater._verify_outcome", return_value=outcome or {
                 "status": "unconfirmed"
             }), \
             patch("zhihu_publisher.updater._verify_public", return_value=public or {
                 "status": "unconfirmed"
             }) as verify_public:
            result = update(self.file, "123", direct=direct)
        return result, click_publish, verify_public

    def test_staging_does_not_submit(self) -> None:
        result, click, public = self._run(False)
        self.assertEqual(result["status"], "staged")
        click.assert_not_called()
        public.assert_not_called()

    def test_submit_without_public_confirmation_is_unconfirmed(self) -> None:
        result, click, public = self._run(True)
        self.assertEqual(result["status"], "unconfirmed")
        click.assert_called_once()
        public.assert_called_once()

    def test_redirect_to_different_article_id_is_unconfirmed(self) -> None:
        result, _, public = self._run(
            True, outcome={"status": "published", "article_id": "999"}
        )
        self.assertEqual(result["status"], "unconfirmed")
        public.assert_not_called()

    def test_only_public_confirmation_reports_updated(self) -> None:
        result, _, _ = self._run(
            True, public={"status": "confirmed", "article_id": "123"}
        )
        self.assertEqual(result["status"], "updated")


class _TitleInput:
    """Duck-typed Locator.input_value: replays a value sequence, then sticks."""

    def __init__(self, values: list[str]) -> None:
        self.values = list(values)
        self.reads = 0

    def input_value(self) -> str:
        self.reads += 1
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


class PersistedTitleTests(unittest.TestCase):
    def test_waits_for_the_editor_to_repopulate_instead_of_faking_a_lost_draft(self) -> None:
        title = _TitleInput(["", "", "示例 标题"])
        # _compact() drops inner whitespace, matching how titles are compared.
        self.assertEqual(_await_title(title), "示例标题")
        self.assertEqual(title.reads, 3)

    def test_gives_up_and_returns_empty_when_the_title_never_arrives(self) -> None:
        self.assertEqual(_await_title(_TitleInput([""]), timeout_s=0), "")


class ColdStartWarmUpTests(unittest.TestCase):
    def test_update_warms_the_article_host_before_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "article.md"
            source.write_text("# New title" + chr(10) + chr(10) + "New body." + chr(10),
                              encoding="utf-8")
            page = MagicMock()
            context = MagicMock()
            context.new_page.return_value = page
            cm = MagicMock()
            cm.__enter__.return_value = context
            order: list[str] = []

            def preflight(*_args, **_kwargs):
                order.append("preflight")
                raise ZhihuError("stop after preflight")

            def warm(*_args, **_kwargs):
                order.append("warm_up")

            patches = (
                patch("zhihu_publisher.updater.open_publish_context", return_value=cm),
                patch("zhihu_publisher.updater.warm_up", side_effect=warm),
                patch("zhihu_publisher.updater._preflight", side_effect=preflight),
            )
            with patches[0], patches[1] as warm_up_mock, patches[2]:
                with self.assertRaises(ZhihuError):
                    update(str(source), "123", direct=True)

            # A cold context answers 403 on the article host; the warm-up must
            # run before the preflight request, not after it.
            self.assertEqual(order, ["warm_up", "preflight"])
            self.assertEqual(
                warm_up_mock.call_args.kwargs["url"], "https://zhuanlan.zhihu.com/p/123"
            )

if __name__ == "__main__":
    unittest.main()
