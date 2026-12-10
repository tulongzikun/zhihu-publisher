"""Update an existing published article through Zhihu's web editor.

The editor uses undocumented endpoints. A saved edit draft is only a staged
change; success requires reading the original public article ID again.
"""
from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Locator, Page

from . import config as cfg
from .browser import (
    BlockedError,
    ZhihuError,
    goto_settled,
    is_logged_in,
    open_publish_context,
    warm_up,
)
from .markdown import CompiledArticle, compile_article
from .publisher import (
    _assert_not_blocked,
    _click_publish,
    _compact,
    _first_visible,
    _paste_html,
    _preupload_images,
    _read_editor,
    _verify_editor,
    _verify_outcome,
    _wait_for_images,
)


def normalize_article_id(value: str) -> str:
    """Accept a decimal ID or a canonical Zhihu article URL; retain 19-digit IDs."""
    raw = str(value).strip()
    if raw.isascii() and raw.isdecimal():
        return raw
    parsed = urlparse(raw)
    match = re.fullmatch(r"/p/([0-9]+)/?", parsed.path)
    if parsed.scheme == "https" and parsed.hostname == cfg.PUBLISHED_HOST and match:
        return match.group(1)
    raise ZhihuError("Article ID must be decimal digits or https://zhuanlan.zhihu.com/p/<id>.")


def _article_url(template: str, article_id: str) -> str:
    return template.format(article_id=article_id)


def _request_json(context: Any, url: str, label: str) -> dict[str, Any]:
    response = context.request.get(
        url,
        headers={"Referer": cfg.CREATOR_URL, "Accept": "application/json, text/plain, */*"},
    )
    if response.status in (401, 403):
        raise BlockedError(f"{label} returned HTTP {response.status}; login or verification is required.")
    if not response.ok:
        raise ZhihuError(f"{label} returned HTTP {response.status}; article may not exist or be editable.")
    try:
        data = response.json()
    except ValueError as exc:
        raise ZhihuError(f"{label} did not return JSON.") from exc
    if not isinstance(data, dict):
        raise ZhihuError(f"{label} returned an unexpected response shape.")
    return data


def _response_article_id(data: dict[str, Any]) -> str | None:
    for obj in (data, data.get("article"), data.get("draft")):
        if isinstance(obj, dict):
            value = obj.get("article_id") or obj.get("id")
            if value is not None and re.fullmatch(r"[0-9]+", str(value)):
                return str(value)
    return None


def _await_title(title: Locator, *, timeout_s: float = 15.0) -> str:
    """Read the title input, waiting for the editor to re-populate it.

    The editor fills its inputs asynchronously after a reload, so an immediate
    read can return "" and look like a lost draft. Polls until non-empty or
    ``timeout_s`` elapses, then returns whatever is there.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        value = _compact(title.input_value())
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.3)


def _preflight(context: Any, page: Page, article_id: str) -> dict[str, Any]:
    """Require a published original and a readable edit draft for this exact ID."""
    public_url = _article_url(cfg.ARTICLE_URL, article_id)
    public_data = _request_json(
        context, _article_url(cfg.ARTICLE_API_URL, article_id), "public article"
    )
    if _response_article_id(public_data) != article_id:
        raise ZhihuError("Public article API did not confirm the requested article ID.")
    old_title = str(public_data.get("title") or "").strip()
    if not old_title:
        raise ZhihuError("Public article API did not return a title.")
    author = public_data.get("author")
    if isinstance(author, dict) and author.get("id") is not None:
        logged_in, me = is_logged_in(context)
        if not logged_in or str(author["id"]) != str(me.get("id")):
            raise ZhihuError("The target article is not owned by the logged-in account.")

    response = goto_settled(page, public_url)
    _assert_not_blocked(page, "read published article")
    if not response or not response.ok or not re.fullmatch(
        rf"https://{re.escape(cfg.PUBLISHED_HOST)}/p/{article_id}/?(?:[?#].*)?", page.url
    ):
        raise ZhihuError("The requested ID did not open as a public article.")

    draft_data = _request_json(
        context, _article_url(cfg.ARTICLE_DRAFT_API_URL, article_id), "edit draft"
    )
    if _response_article_id(draft_data) != article_id:
        raise ZhihuError("Edit draft API did not confirm the requested article ID or edit access.")

    goto_settled(page, _article_url(cfg.ARTICLE_EDIT_URL, article_id))
    _assert_not_blocked(page, "open target editor")
    if not re.fullmatch(
        rf"https://{re.escape(cfg.PUBLISHED_HOST)}/p/{article_id}/edit/?(?:[?#].*)?", page.url
    ):
        raise ZhihuError("Editor redirected away from the requested article ID.")
    title_loc = _first_visible(page, cfg.ARTICLE_TITLE_SELECTORS, "target article title")
    editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "target article editor")
    current_title = title_loc.input_value().strip()
    if not current_title or not _read_editor(page, editor)["text"]:
        raise ZhihuError("Target editor did not load its existing title and body; refusing overwrite.")
    return {"original_title": old_title, "editor_title": current_title, "url": public_url}


def _published_body(page: Page) -> Any | None:
    for selector in cfg.PUBLISHED_BODY_SELECTORS:
        loc = page.locator(selector).first
        try:
            if loc.count() and loc.is_visible() and loc.inner_text().strip():
                return loc
        except Exception:  # noqa: BLE001 - continue to the next known body selector
            continue
    return None


def _read_public(page: Page, article: CompiledArticle, article_id: str) -> dict[str, Any]:
    url_ok = bool(re.fullmatch(
        rf"https://{re.escape(cfg.PUBLISHED_HOST)}/p/{article_id}/?(?:[?#].*)?", page.url
    ))
    heading = _compact(page.locator("article h1, main h1, h1").first.inner_text())
    body = _published_body(page)
    observed = _read_editor(page, body) if body is not None else None
    expected_text = _compact(article.plain_text)
    mismatches = []
    if observed:
        for key, want in article.expected.items():
            minimum = 1 if key == "blockquotes" and want > 0 else want
            got = observed["signals"].get(key, 0)
            if got < minimum:
                mismatches.append({"key": key, "expected": minimum, "observed": got})
    title_ok = heading == _compact(article.title)
    body_ok = bool(observed and observed["text"] == expected_text and not mismatches)
    return {
        "status": "confirmed" if url_ok and title_ok and body_ok else "unconfirmed",
        "url": page.url,
        "article_id": article_id,
        "title_matched": title_ok,
        "body_matched": body_ok,
        "body_found": body is not None,
        "mismatches": mismatches,
        "observed_text_length": observed["textLength"] if observed else None,
    }


def _verify_public(context: Any, article: CompiledArticle, article_id: str,
                   timeout_ms: int) -> dict[str, Any]:
    """Read the public page after submit; redirects or editor state never count."""
    page = context.new_page()
    deadline = time.monotonic() + timeout_ms / 1000
    last: dict[str, Any] = {"status": "unconfirmed", "reason": "public page was not checked"}
    try:
        while time.monotonic() < deadline:
            try:
                response = goto_settled(page, _article_url(cfg.ARTICLE_URL, article_id))
                _assert_not_blocked(page, "verify updated public article")
                if response and response.ok:
                    page.wait_for_timeout(1000)
                    last = _read_public(page, article, article_id)
                    if last["status"] == "confirmed":
                        return last
                else:
                    last = {"status": "unconfirmed", "http_status": response.status if response else None}
            except BlockedError:
                raise
            except Exception as exc:  # noqa: BLE001 - public page may still be rebuilding
                last = {"status": "unconfirmed", "reason": str(exc)}
            page.wait_for_timeout(1500)
        return last
    finally:
        page.close()


def update(file: str, article_id: str, *, direct: bool = False,
           title: str | None = None, headless: bool = True) -> dict[str, Any]:
    """Replace one article's edit draft; submit only with direct=True."""
    article_id = normalize_article_id(article_id)
    with open(file, encoding="utf-8") as stream:
        article = compile_article(stream.read(), title=title)
    if article.topics or article.comment_mode_explicit:
        raise ZhihuError(
            "Updating topics or comment_mode is unsupported; remove those fields for this update."
        )

    with open_publish_context(headless=headless) as context:
        page = context.new_page()
        # Preflight's first request is an API call on the article host; a
        # brand-new context answers 403 until that host has been visited once.
        warm_up(context, url=_article_url(cfg.ARTICLE_URL, article_id))
        preflight = _preflight(context, page, article_id)
        editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "target article editor")
        image_preupload = _preupload_images(context, article.image_urls)
        result: dict[str, Any] = {
            "action": "update", "source": file, "article_id": article_id,
            "url": preflight["url"], "original_title": preflight["original_title"],
            "title": article.title, "direct": direct,
            "image_preupload": {k: v for k, v in image_preupload.items() if k != "map"},
        }
        if image_preupload["status"] not in ("confirmed", "skipped"):
            result.update(status="unconfirmed", reason="image pre-upload failed; target was not edited")
            return result

        html = article.html
        for original, hosted in image_preupload["map"].items():
            html = html.replace(original, hosted)
        title_loc = _first_visible(page, cfg.ARTICLE_TITLE_SELECTORS, "target article title")
        title_loc.fill(article.title)
        result["paste_method"] = _paste_html(page, editor, html, article.plain_text)
        result["image_wait"] = _wait_for_images(
            page, editor, int(article.expected.get("images", 0))
        )
        result["editor_verification"] = _verify_editor(page, editor, article)
        if result["image_wait"]["status"] not in ("confirmed", "skipped") or \
                result["editor_verification"]["status"] != "confirmed":
            result.update(status="unconfirmed", reason="edited body or images were not confirmed")
            return result

        page.wait_for_timeout(1800)
        page.reload(wait_until="domcontentloaded")
        _assert_not_blocked(page, "verify saved edit draft")
        if not re.fullmatch(
            rf"https://{re.escape(cfg.PUBLISHED_HOST)}/p/{article_id}/edit/?(?:[?#].*)?", page.url
        ):
            result.update(status="unconfirmed", reason="edit draft reload left the requested article")
            return result
        # The editor re-populates its fields asynchronously after a reload; reading
        # the title input too early yields "" and fakes a failed persistence check.
        persisted_title = _await_title(
            _first_visible(page, cfg.ARTICLE_TITLE_SELECTORS, "saved title")
        )
        saved_editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "saved body")
        persistence = _verify_editor(page, saved_editor, article, label="saved edit draft")
        result["draft_persistence"] = persistence
        result["persisted_title"] = persisted_title
        if persisted_title != _compact(article.title) or persistence["status"] != "confirmed":
            result.update(status="unconfirmed", reason="edit draft did not survive reload")
            return result
        if not direct:
            result["status"] = "staged"
            return result

        result["publish_click"] = _click_publish(page)
        outcome = _verify_outcome(page, article.title, cfg.PUBLISH_VERIFY_TIMEOUT_MS)
        result["publish_verification"] = outcome
        if outcome["status"] == "published" and outcome.get("article_id") != article_id:
            result.update(status="unconfirmed", reason="publish redirected to a different article ID")
            return result
        if outcome["status"] == "blocked":
            result.update(status="blocked", reason="publish hit a verification wall")
            return result
        public = _verify_public(context, article, article_id, cfg.PUBLISH_VERIFY_TIMEOUT_MS * 2)
        result["public_verification"] = public
        result["status"] = "updated" if public["status"] == "confirmed" else "unconfirmed"
        if result["status"] != "updated":
            result["reason"] = "public page did not confirm the updated title and body at the original ID"
        return result
