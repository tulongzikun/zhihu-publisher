"""Core publish flow against Zhihu's Draft.js column editor.

Sequence (faithful to the verified JMY2003 route):
  1. goto zhuanlan.zhihu.com/write, abort if a login/captcha wall appears
  2. fill the title field
  3. paste sanitized HTML into the editor via clipboard (synthetic-paste fallback
     for headless, where navigator.clipboard.write can be blocked)
  4. verify the editor holds the full normalized text + expected structure,
     and that it stays stable across two delayed reads
  5. apply up to 5 topics by exact suggestion match
  6. draft mode: reload the editor, confirm title+body survived (Zhihu saved it)
     direct mode: click the one-shot publish button, then confirm the browser
     lands on a canonical /p/<id> URL whose title matches

A staged draft is never reported as published. A direct publish that does not
reach a canonical article URL is reported unconfirmed, never as success.
"""
from __future__ import annotations

import hashlib
import platform
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PWTimeout,
)

from . import config as cfg
from .browser import BlockedError, open_publish_context, ZhihuError
from .markdown import CompiledArticle, compile_article


_MOD = "Meta" if platform.system() == "Darwin" else "Control"


# --- small DOM helpers ------------------------------------------------------

_CJK = "一-鿿　-〿＀-￯‘-”–—…"
# The editor pads link entities with ZWSPs and stray spaces; Chinese text
# does not use spaces adjacent to CJK characters, so drop any that appear.
# Applied symmetrically to both sides, this cannot create a false match.


def _compact(text: str) -> str:
    t = re.sub(r"[​‌‍⁠﻿]", "", str(text or ""))
    t = re.sub(rf"(?<=[{_CJK}])\s+", "", t)
    t = re.sub(rf"\s+(?=[{_CJK}])", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _first_visible(page: Page, selectors: list[str], name: str) -> Locator:
    last_err: Exception | None = None
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            loc.wait_for(state="visible", timeout=cfg.DEFAULT_TIMEOUT_MS)
            return loc
        except (PWTimeout, Exception) as e:  # noqa: BLE001 - try next selector
            last_err = e
    raise ZhihuError(f"Could not find visible element for '{name}'; tried {selectors}. "
                     f"Zhihu's editor DOM may have changed — recalibrate selectors in config.py. "
                     f"Last error: {last_err}")


def _assert_not_blocked(page: Page, action: str) -> None:
    url = page.url or ""
    if re.search(r"/(signin|signup|account/unhuman|captcha)", url):
        raise BlockedError(
            f"Blocked before '{action}': redirected to {url}. "
            "Log in again or solve the captcha in a browser, then retry."
        )


def _read_editor(page: Page, editor: Locator) -> dict[str, Any]:
    """Read normalized text + structure counts from the Draft.js editor.

    Image caption placeholders (添加图片注释…) are stripped first: every
    pasted image gets one, so they'd otherwise break text comparison.
    """
    handle = editor.element_handle()
    return page.evaluate(
        """(a) => {
            const el = a.el;
            // caption placeholders are inherent to inserted images
            const raw = String(el.innerText || "").split(a.ph).join(" ");
            const clean = (t) => {
                const cjk = "[\\u4e00-\\u9fff\\u3000-\\u303f\\uff00-\\uffef\\u2018-\\u201d\\u2013-\\u2014\\u2026]";
                return String(t || "")
                    .replace(/[\\u200b\\u200c\\u200d\\u2060\\ufeff]/g, "")
                    .replace(new RegExp("(?<=" + cjk + ")\\\\s+", "g"), "")
                    .replace(new RegExp("\\\\s+(?=" + cjk + ")", "g"), "")
                    .replace(/\\s+/g, " ").trim();
            };
            const q = (s) => (el ? el.querySelectorAll(s).length : 0);
            return {
              text: clean(raw),
              textLength: clean(raw).length,
              signals: {
                headings: q('h1,h2,h3,h4,h5,h6'),
                listItems: q('li'),
                blockquotes: q('blockquote'),
                codeBlocks: q('pre'),
                links: q('a[href]'),
                images: q('img'),
                tables: q('table'),
              },
            };
        }""",
        {"el": handle, "ph": cfg.CAPTION_PLACEHOLDER},
    )


# --- image re-hosting ---------------------------------------------------------

def _download(url: str, timeout: int = 60, tries: int = 5) -> bytes:
    """Fetch remote image bytes; Wikimedia et al. rate-limit this egress IP,
    so retry with backoff."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as err:  # noqa: BLE001 - retry any network error
            last = err
            time.sleep((attempt + 1) * 4)
    raise ZhihuError(f"download failed for {url}: {last}")


def _preupload_images(context, urls: list[str]) -> dict[str, Any]:
    """Re-host remote images onto Zhihu's own CDN before pasting.

    Pasted remote <img> srcs are re-hosted by Zhihu's server-side fetcher,
    which fails for rate-limited origins (upload.wikimedia.org -> 上传失败,
    and the draft autosaves without the images). Zhihu-hosted URLs paste
    through as real <img> elements with no async step.

    Route: on a throwaway editor page, feed each file through the editor's
    inline-image input; the editor uploads it (POST api.zhihu.com/images
    {image_hash: md5} + binary PUT) and inserts an <img> with the signed
    pic-private URL it uses for not-yet-published images. We harvest that
    src from the DOM, then discard the page — the real editor never sees
    the inserted blocks (a select-all paste does NOT reliably wipe them).
    The throwaway page's autosave leaves a junk draft; the caller/user
    cleans those up.
    Returns {"status": confirmed|skipped|failed, "map": {url: zhihu_url}}.
    """
    unique = list(dict.fromkeys(urls))
    if not unique:
        return {"status": "skipped", "map": {}}

    def _open_harvest_page():
        """(Re)open a throwaway creator page; returns (page, editor, input).

        A reused editor page can stall signing the 2nd+ fed image (the raw
        picx URL stays naturalWidth=0 forever, so the signed pic-private src
        is never issued). A fresh page reliably re-signs it, so the feed
        loop rotates the page after each failed feed cycle.
        """
        page = context.new_page()
        page.goto(cfg.CREATOR_URL, wait_until="domcontentloaded")
        _assert_not_blocked(page, "open image harvest editor")
        editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "article editor")
        upload_input = None
        last_err: Exception | None = None
        for sel in cfg.INLINE_IMAGE_INPUT_SELECTORS:
            loc = page.locator(sel).first
            try:
                loc.wait_for(state="attached", timeout=cfg.DEFAULT_TIMEOUT_MS)
                upload_input = loc
                break
            except (PWTimeout, Exception) as e:  # noqa: BLE001 - try next
                last_err = e
        if upload_input is None:
            raise ZhihuError(f"cannot find inline image upload input: {last_err}")
        return page, editor, upload_input

    page, editor, upload_input = _open_harvest_page()
    try:
        result_map: dict[str, str] = {}
        with tempfile.TemporaryDirectory() as td:
            for i, url in enumerate(unique):
                data = _download(url)
                object_key = f"v2-{hashlib.md5(data).hexdigest()}"
                path = Path(td) / f"img{i}"
                with path.open("wb") as f:
                    f.write(data)

                harvested = None
                deadline = time.monotonic() + 300
                cycle = 0
                while time.monotonic() < deadline and harvested is None:
                    # Reset first: re-setting the same path on an unchanged
                    # input fires no change event, so retries would no-op.
                    try:
                        upload_input.set_input_files([])
                    except Exception:  # noqa: BLE001 - reset is best-effort
                        pass
                    upload_input.set_input_files(str(path))
                    for _ in range(10):  # ~30s per feed before re-feeding
                        page.wait_for_timeout(3000)
                        harvested = page.evaluate(
                            """(a) => {
                                for (const img of a.el.querySelectorAll('img')) {
                                    if (img.src.includes(a.key) && img.complete
                                            && img.naturalWidth > 0)
                                        return img.src;
                                }
                                return null;
                            }""", {"el": editor.element_handle(), "key": object_key})
                        if harvested:
                            break
                    cycle += 1
                    if not harvested and time.monotonic() < deadline:
                        # stalled page: rotate to a fresh editor page
                        try:
                            page.close()
                        except Exception:  # noqa: BLE001 - best-effort
                            pass
                        page, editor, upload_input = _open_harvest_page()
                if not harvested:
                    return {"status": "failed", "map": result_map,
                            "reason": f"inline upload never resolved for {url}"}
                result_map[url] = harvested
        return {"status": "confirmed", "map": result_map}
    finally:
        try:
            page.close()
        except Exception:  # noqa: BLE001 - page cleanup is best-effort
            pass


# --- editor writing ---------------------------------------------------------

def _paste_html(page: Page, editor: Locator, html: str, plain: str) -> str:
    """Insert rich HTML into the editor. Returns the method that worked."""
    page.context.grant_permissions(
        ["clipboard-read", "clipboard-write"],
        origin=re.match(r"^https?://[^/]+", page.url).group(0),
    )
    # Method 1: real clipboard + keyboard paste (what JMY2003 uses).
    try:
        editor.click()
        page.evaluate(
            """async ({html, plain}) => {
                if (!navigator.clipboard || typeof ClipboardItem === 'undefined')
                    throw new Error('rich clipboard unavailable');
                const item = new ClipboardItem({
                    'text/html': new Blob([html], {type: 'text/html'}),
                    'text/plain': new Blob([plain], {type: 'text/plain'}),
                });
                await navigator.clipboard.write([item]);
            }""",
            {"html": html, "plain": plain},
        )
        page.keyboard.press(f"{_MOD}+A")
        page.keyboard.press(f"{_MOD}+V")
        page.wait_for_timeout(900)
        return "clipboard-write"
    except Exception as clip_err:  # noqa: BLE001 - fall back for headless
        # Method 2: synthetic paste event with a DataTransfer. Draft.js reads
        # clipboardData from the event, so this works without the clipboard API.
        editor.click()
        page.evaluate(
            """({html, plain}) => {
                const el = document.activeElement;
                const dt = new DataTransfer();
                dt.setData('text/html', html);
                dt.setData('text/plain', plain);
                const ev = new ClipboardEvent('paste',
                    {bubbles: true, cancelable: true, clipboardData: dt});
                el.dispatchEvent(ev);
            }""",
            {"html": html, "plain": plain},
        )
        page.wait_for_timeout(900)
        return f"synthetic-paste (clipboard failed: {clip_err})"


def _wait_for_images(page: Page, editor: Locator, expected: int,
                     timeout_s: int = 300) -> dict[str, Any]:
    """Zhihu re-hosts pasted remote images asynchronously: right after paste the
    editor shows "图片上传中" placeholders (plain text, not <img>), so an
    immediate structure count sees images=0 and an autosave from that state
    persists the draft WITHOUT the images (they are lost when the page closes).

    Poll until every expected image resolved into a real <img> and nothing is
    still uploading, then give autosave a moment to capture the uploaded state.
    """
    if expected <= 0:
        return {"status": "skipped", "expected": 0}
    started = time.monotonic()
    deadline = started + timeout_s
    last: dict[str, int] = {}
    while time.monotonic() < deadline:
        last = page.evaluate(
            """(el) => {
                const txt = el ? (el.innerText || '') : '';
                return {
                    imgs: el ? el.querySelectorAll('img').length : 0,
                    uploading: (txt.match(/图片上传中/g) || []).length,
                    failed: (txt.match(/上传失败/g) || []).length,
                };
            }""",
            editor.element_handle(),
        )
        if last.get("failed", 0) > 0:
            return {"status": "failed", "expected": expected, **last,
                    "waited_s": round(time.monotonic() - started, 1)}
        if last.get("imgs", 0) == expected and last.get("uploading", 0) == 0:
            page.wait_for_timeout(3000)  # let autosave capture the uploaded images
            return {"status": "confirmed", "expected": expected, **last,
                    "waited_s": round(time.monotonic() - started, 1)}
        page.wait_for_timeout(2500)
    return {"status": "timeout", "expected": expected, **last,
            "waited_s": round(time.monotonic() - started, 1)}


def _verify_editor(page: Page, editor: Locator, article: CompiledArticle,
                   label: str = "editor") -> dict[str, Any]:
    page.wait_for_timeout(1800)
    first = _read_editor(page, editor)
    page.wait_for_timeout(1500)
    observed = _read_editor(page, editor)

    expected_text = _compact(article.plain_text)
    text_matched = observed["text"] == expected_text
    stable = first["text"] == observed["text"] and first["signals"] == observed["signals"]

    mismatches: list[dict[str, int]] = []
    for key in ("headings", "listItems", "blockquotes", "codeBlocks", "links", "images", "tables"):
        want = int(article.expected.get(key, 0))
        got = int(observed["signals"].get(key, 0))
        minimum = 1 if (key == "blockquotes" and want > 0) else want
        if got < minimum:
            mismatches.append({"key": key, "expected": minimum, "observed": got})

    length_ratio = (observed["textLength"] / len(expected_text)) if expected_text else 0
    ok = text_matched and stable and not mismatches
    result = {
        "status": "confirmed" if ok else "unconfirmed",
        "label": label,
        "text_matched": text_matched,
        "stable": stable,
        "length_ratio": round(length_ratio, 3),
        "mismatches": mismatches,
        "observed": observed,
    }
    if not ok:
        result["reason"] = (
            f"{label} did not preserve full stable Markdown content "
            f"(text_matched={text_matched}, stable={stable})"
        )
    return result


# --- topics + publish -------------------------------------------------------

def _apply_topics(page: Page, topics: list[str]) -> dict[str, Any]:
    applied: list[str] = []
    for topic in topics:
        topic = _compact(topic)
        if not topic:
            continue
        topic_input = page.locator(cfg.TOPIC_INPUT_SELECTOR).first
        try:
            topic_input.wait_for(state="visible", timeout=2500)
        except Exception:  # noqa: BLE001 - try opening the add-topic control
            clicked = _click_text(page, [cfg.ADD_TOPIC_TEXT])
            if not clicked:
                return {"status": "unconfirmed", "applied": applied, "reason": "no 添加话题 control"}
            try:
                topic_input.wait_for(state="visible", timeout=2500)
            except Exception as e:  # noqa: BLE001
                return {"status": "unconfirmed", "applied": applied, "reason": f"topic input missing: {e}"}
        topic_input.fill(topic)
        page.wait_for_timeout(1500)
        choices = page.get_by_text(topic, exact=True)
        count = choices.count()
        selected = False
        for i in range(count - 1, -1, -1):
            c = choices.nth(i)
            try:
                if not c.is_visible():
                    continue
                # get_by_text matches article body words too (e.g. a standalone
                # "上海" span); only the suggestion popover entry is actionable.
                in_editor = c.evaluate(
                    "el => !!(el && el.closest && el.closest('.public-DraftEditor-content'))")
                if in_editor:
                    continue
                c.click()
                selected = True
                break
            except Exception:  # noqa: BLE001 - try the next candidate
                continue
        # the chip must actually land in the topic row, else the click hit
        # something else (or no exact suggestion exists)
        landed = page.evaluate(
            """() => {
                const inp = document.querySelector('input[placeholder="搜索话题..."]');
                if (!inp) return '';
                const row = inp.closest('div').parentElement;
                return row ? (row.innerText || '') : '';
            }""")
        if not selected or topic not in landed:
            return {"status": "unconfirmed", "applied": applied,
                    "reason": f"no exact Zhihu topic suggestion for '{topic}'"
                              + ("" if not selected else " (clicked but chip did not land)")}
        applied.append(topic)
        page.wait_for_timeout(300)
    return {"status": "confirmed", "applied": applied}


def _click_text(page: Page, texts: tuple[str, ...] | list[str], *, scope: str = "") -> bool:
    return page.evaluate(
        """({texts, scope}) => {
            const visible = (el) => el instanceof HTMLElement &&
                (el.offsetParent !== null || el.getClientRects().length > 0);
            const enabled = (el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
            const root = scope ? document.querySelector(scope) : document;
            const nodes = [...(root || document).querySelectorAll("button,[role='button']")]
                .filter(visible).filter(enabled);
            const norm = (t) => (t || '').replace(/\\s+/g, ' ').trim();
            // prefer the last matching button (Zhihu's real action button)
            for (let i = nodes.length - 1; i >= 0; i--) {
                if (texts.includes(norm(nodes[i].innerText || nodes[i].textContent))) {
                    nodes[i].click(); return true;
                }
            }
            return false;
        }""",
        {"texts": list(texts), "scope": scope},
    )


def _click_publish(page: Page) -> dict[str, Any]:
    page.wait_for_timeout(300)
    primary = _click_text(page, cfg.PUBLISH_PRIMARY_TEXT)
    if not primary:
        raise ZhihuError(f"No enabled publish button matching {cfg.PUBLISH_PRIMARY_TEXT}; "
                         "editor DOM may have changed.")
    page.wait_for_timeout(1000)
    # If a settings/confirm dialog appeared, click its confirm button. The
    # primary click can already submit and navigate, which destroys the JS
    # execution context mid-evaluate; the outcome is decided by
    # _verify_outcome, so that specific failure must not abort the run.
    confirmed = False
    try:
        confirmed = _click_text(page, cfg.PUBLISH_CONFIRM_TEXT)
    except PlaywrightError as exc:
        if "Execution context was destroyed" not in str(exc):
            raise
    return {"clicked_primary": True, "clicked_confirm": confirmed}


def _verify_outcome(page: Page, expected_title: str, timeout_ms: int) -> dict[str, Any]:
    import time
    expected = _compact(expected_title)
    deadline = time.monotonic() + timeout_ms / 1000.0
    last: dict[str, Any] = {}
    while time.monotonic() <= deadline:
        try:
            state = page.evaluate(
                """() => ({
                    url: location.href,
                    documentTitle: document.title,
                    heading: (document.querySelector('article h1, main h1, h1') || {}).innerText || '',
                })"""
            )
        except PlaywrightError as exc:
            # The confirm click can still be navigating; the old document's
            # JS context is gone, so re-read the new document next round
            # instead of aborting a publish that already went through.
            if "Execution context was destroyed" not in str(exc):
                raise
            page.wait_for_timeout(cfg.PUBLISH_POLL_MS)
            continue
        last = state
        try:
            parsed = re.match(r"https?://([^/]+)/p/(\d+)/?(?:[?#].*)?$", state["url"])
            article_id = None
            if parsed:
                host, article_id = parsed.group(1), parsed.group(2)
            else:
                edit_m = re.search(r"/p/(\d+)/edit", state["url"])
                if edit_m:
                    article_id = edit_m.group(1)

            heading = _compact(state.get("heading", ""))
            doc_title = _compact(state.get("documentTitle", ""))
            on_canonical = bool(parsed and parsed.group(1) == cfg.PUBLISHED_HOST)
            title_ok = (heading == expected) if heading else doc_title.startswith(expected)

            if on_canonical and title_ok and expected:
                return {"status": "published", "article_id": article_id,
                        "url": state["url"], "heading": heading}
            if re.search(r"/(signin|signup|account/unhuman|captcha)", state["url"]):
                return {"status": "blocked", "url": state["url"]}
        except Exception:  # noqa: BLE001 - keep polling
            pass
        page.wait_for_timeout(cfg.PUBLISH_POLL_MS)
    return {"status": "unconfirmed", "url": last.get("url"), "detail": last}


# --- orchestration ----------------------------------------------------------

def publish(file: str, *, direct: bool = False, title: str | None = None,
            topics: list[str] | None = None, headless: bool = True) -> dict[str, Any]:
    source = open(file, encoding="utf-8").read()
    article = compile_article(source, title=title, topics=topics)

    with open_publish_context(headless=headless) as context:
        page = context.new_page()
        page.goto(cfg.CREATOR_URL, wait_until="domcontentloaded")
        _assert_not_blocked(page, "open article editor")

        # title
        title_loc = _first_visible(page, cfg.ARTICLE_TITLE_SELECTORS, "article title")
        title_loc.fill(article.title)

        # body
        editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "article editor")
        image_preupload = _preupload_images(context, article.image_urls)
        html = article.html
        if image_preupload["status"] == "confirmed":
            for original, picx in image_preupload["map"].items():
                html = html.replace(original, picx)
        method = _paste_html(page, editor, html, article.plain_text)
        image_wait = _wait_for_images(page, editor, int(article.expected.get("images", 0)))
        editor_verification = _verify_editor(page, editor, article)

        # topics
        topic_verification = ({"status": "skipped", "applied": []}
                              if not article.topics
                              else (_apply_topics(page, article.topics)
                                    if editor_verification["status"] == "confirmed"
                                    else {"status": "unconfirmed", "applied": [],
                                          "reason": "body not confirmed"}))

        overall_editor_ok = (editor_verification["status"] == "confirmed"
                             and (topic_verification["status"] in ("confirmed", "skipped")))

        result: dict[str, Any] = {
            "source": file, "title": article.title, "topics": article.topics,
            "direct": direct, "paste_method": method,
            "image_preupload": {k: v for k, v in image_preupload.items() if k != "map"},
            "image_wait": image_wait,
            "editor_verification": editor_verification,
            "topic_verification": topic_verification,
        }

        if image_preupload["status"] not in ("confirmed", "skipped"):
            result["status"] = "unconfirmed"
            result["reason"] = f"image pre-upload failed: {image_preupload.get('reason')}"
            return result

        if image_wait["status"] not in ("confirmed", "skipped"):
            result["status"] = "unconfirmed"
            result["reason"] = f"images did not finish re-hosting: {image_wait}"
            return result

        if not overall_editor_ok:
            result["status"] = "unconfirmed"
            result["reason"] = "article body or topics not confirmed; nothing published"
            return result

        if not direct:
            # draft: confirm Zhihu persisted it across a reload
            page.wait_for_timeout(1800)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(1200)
            persisted_title_loc = _first_visible(page, cfg.ARTICLE_TITLE_SELECTORS, "persisted title")
            persisted_title = _compact(persisted_title_loc.input_value() or "")
            persisted_editor = _first_visible(page, cfg.ARTICLE_EDITOR_SELECTORS, "persisted editor")
            body_persisted = _verify_editor(page, persisted_editor, article, label="persisted body")
            survived = persisted_title == _compact(article.title) and body_persisted["status"] == "confirmed"
            result["status"] = "staged" if survived else "unconfirmed"
            result["draft_persistence"] = body_persisted
            result["persisted_title"] = persisted_title
            if not survived:
                result["reason"] = "draft did not survive editor reload"
            return result

        # direct publish
        click = _click_publish(page)
        outcome = _verify_outcome(page, article.title, cfg.PUBLISH_VERIFY_TIMEOUT_MS)
        result["publish_click"] = click
        result["publish_verification"] = outcome
        if outcome["status"] == "published":
            result["status"] = "published"
        elif outcome["status"] == "blocked":
            result["status"] = "blocked"
            raise BlockedError(f"Publish blocked: {outcome}")
        else:
            result["status"] = "unconfirmed"
            result["reason"] = outcome.get("detail")
        return result
