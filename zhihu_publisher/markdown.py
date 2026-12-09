"""Markdown compilation for Zhihu: frontmatter -> title + sanitized HTML.

Ports the verified JMY2003 pipeline (marked + sanitize-html) to Python:
  * title from --title > frontmatter title > first H1 (then stripped from body)
  * images must be http(s) (clipboard paste cannot carry local files)
  * HTML allowlist matching what Zhihu's Draft.js editor ingests cleanly
  * topics (<=5) and comment_mode (open/review/closed)
  * expected structure counts used later to verify the paste took
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

import markdown as md_lib

try:  # preferred: fast Rust-based sanitizer
    import nh3
    _HAS_NH3 = True
except Exception:  # pragma: no cover - fallback path
    _HAS_NH3 = False

MAX_TITLE_LEN = 100
MAX_TOPICS = 5
VALID_COMMENT_MODES = ("open", "review", "closed")

# Tags/attrs Draft.js paste ingests well (mirrors sanitize-html allowlist).
_ALLOWED_TAGS = frozenset({
    "p", "br", "strong", "b", "em", "i", "del", "s", "blockquote", "pre",
    "code", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a",
    "img", "table", "thead", "tbody", "tfoot", "tr", "th", "td",
})
_ALLOWED_ATTRS = {
    "a": frozenset({"href", "title", "target"}),  # 'rel' managed by link_rel
    "img": frozenset({"src", "alt", "title", "width", "height"}),
    "code": frozenset({"class"}),
    "th": frozenset({"align"}),
    "td": frozenset({"align"}),
}
_URL_SCHEMES = frozenset({"http", "https", "mailto"})

_FRONTMATTER_RE = re.compile(r"^---\r?\n(?P<body>[\s\S]*?)\r?\n---\r?\n?", re.M)
_H1_RE = re.compile(r"^\s*#\s+(.+)\r?\n?", re.M)
# URL inside markdown parens, allowing one nesting level so wiki URLs such as
# .../宝山区_(上海市)) don't terminate the match at the inner close paren.
_URL_IN_PARENS = r"(?:[^()\s]|\([^()]*\))+"
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?P<url>" + _URL_IN_PARENS + r")(?:\s+[^)]*)?\)")


class MarkdownError(ValueError):
    """Raised when an article cannot be compiled."""


@dataclass
class CompiledArticle:
    title: str
    markdown: str               # body markdown (title H1 stripped)
    html: str                   # sanitized HTML for clipboard paste
    plain_text: str             # normalized plain text, for editor verification
    topics: list[str]
    comment_mode: str
    comment_mode_explicit: bool
    metadata: dict[str, Any]
    expected: dict[str, int] = field(default_factory=dict)
    image_urls: list[str] = field(default_factory=list)   # remote img srcs, in order


def _sanitize(html: str) -> str:
    if _HAS_NH3:
        return nh3.clean(
            html,
            tags=_ALLOWED_TAGS,
            attributes=_ALLOWED_ATTRS,
            url_schemes=_URL_SCHEMES,
            link_rel="noopener noreferrer",
        )
    # Fallback: best-effort allowlist scrubber via the stdlib. Less strict than
    # nh3 but keeps obviously unsafe constructs (script/style/on*=) out.
    return _stdlib_scrub(html)


def _stdlib_scrub(html: str) -> str:  # pragma: no cover - only without nh3
    from html.parser import HTMLParser

    class Scrub(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.out: list[str] = []
            self.skip = 0

        def handle_starttag(self, tag, attrs):
            if self.skip or tag not in _ALLOWED_TAGS:
                if tag in {"script", "style"}:
                    self.skip += 1
                return
            allowed = _ALLOWED_ATTRS.get(tag, frozenset())
            clean_attrs = [(k, v) for k, v in attrs if k in allowed]
            self.out.append(" ".join(
                ["<" + tag] + [f'{k}="{v}"' for k, v in clean_attrs]
            ) + ">")

        def handle_endtag(self, tag):
            if tag in {"script", "style"} and self.skip:
                self.skip -= 1
                return
            if tag in _ALLOWED_TAGS:
                self.out.append(f"</{tag}>")

        def handle_startendtag(self, tag, attrs):
            if tag in _ALLOWED_TAGS:
                self.out.append(f"<{tag}>")

        def handle_data(self, data):
            if not self.skip:
                self.out.append(data)

    s = Scrub()
    s.feed(html)
    return "".join(s.out)


def parse_frontmatter(source: str) -> tuple[dict[str, Any], str]:
    text = source.lstrip("﻿")
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    meta: dict[str, Any] = {}
    for line in m.group("body").splitlines():
        pair = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not pair:
            continue
        key, raw = pair.group(1), pair.group(2).strip()

        def _unquote(v: str) -> str:
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                return v[1:-1]
            return v

        if raw.startswith("[") and raw.endswith("]"):
            meta[key] = [
                _unquote(x.strip()) for x in raw[1:-1].split(",") if x.strip()
            ]
        elif re.fullmatch(r"(true|false)", raw, re.I):
            meta[key] = raw.lower() == "true"
        else:
            meta[key] = _unquote(raw)
    return meta, text[m.end():]


def markdown_to_plain(markdown_body: str) -> str:
    t = markdown_body
    t = re.sub(r"```[^\n]*\n([\s\S]*?)```", r"\1", t)          # code fences
    t = _IMAGE_RE.sub("", t)                                    # images
    t = re.sub(r"\[([^\]]+)\]\(" + _URL_IN_PARENS + r"\)", r"\1", t)  # links -> text
    t = re.sub(r"^#{1,6}\s+", "", t, flags=re.M)               # headings
    t = re.sub(r"^>\s?", "", t, flags=re.M)                    # blockquotes
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)             # bullets
    t = re.sub(r"^\s*\d+[.)]\s+", "", t, flags=re.M)           # ordered
    # Stash inline code before stripping emphasis so identifiers such as
    # MOVEFILE_WRITE_THROUGH keep their underscores.
    codes: list[str] = []
    t = re.sub(r"`([^`\n]+)`",
               lambda m: (codes.append(m.group(1)) or f"\x00{len(codes) - 1}\x00"),
               t)
    t = re.sub(r"[*_~`]", "", t)
    t = re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], t)
    # Tables render as real <table> elements in the editor: separator rows
    # vanish and pipes become cell whitespace in innerText.
    t = re.sub(r"^\s*\|?[\s:\-|]+\|?\s*$", "", t, flags=re.M)   # separator rows
    t = t.replace("|", " ")                                    # cell pipes
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _expected_structure(body: str) -> dict[str, int]:
    return {
        "headings": len(re.findall(r"^#{1,6}\s+", body, flags=re.M)),
        "listItems": len(re.findall(r"^\s*(?:[-*+]|\d+[.)])\s+", body, flags=re.M)),
        "blockquotes": len(re.findall(r"^>\s?", body, flags=re.M)),
        "codeBlocks": len(re.findall(r"^```", body, flags=re.M)) // 2,
        "links": len(re.findall(r"(?<!\!)\[[^\]]+\]\(" + _URL_IN_PARENS + r"\)", body)),
        "images": len(_IMAGE_RE.findall(body)),
        "tables": len(re.findall(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*$", body, flags=re.M)),
    }


def _normalize_topics(raw: Any) -> list[str]:
    if raw is None:
        return []
    items: Iterable[str] = raw if isinstance(raw, list) else re.split(r"[,，]", str(raw))
    out: list[str] = []
    for it in items:
        t = str(it).strip().lstrip("#")
        if t and t not in out:
            out.append(t)
    return out[:MAX_TOPICS]


def compile_article(source: str, *, title: str | None = None,
                    topics: list[str] | None = None,
                    comment_mode: str | None = None) -> CompiledArticle:
    """Compile Markdown source into a Zhihu-ready article description."""
    meta, raw_body = parse_frontmatter(source)
    if meta.get("column"):
        raise MarkdownError("Zhihu column submission is not implemented; remove 'column'.")

    heading = _H1_RE.match(raw_body)
    resolved_title = (title or meta.get("title") or (heading.group(1).strip() if heading else "")).strip()
    if not resolved_title:
        raise MarkdownError("Article needs a title: frontmatter 'title', --title, or a '# H1'.")
    if len(resolved_title) > MAX_TITLE_LEN:
        raise MarkdownError(f"Title is {len(resolved_title)} chars, exceeds {MAX_TITLE_LEN}.")

    body = raw_body[heading.end():].lstrip() if heading else raw_body

    image_urls = [m.group("url") for m in _IMAGE_RE.finditer(body)]
    bad = [u for u in image_urls if not re.match(r"^https?://", u, re.I)]
    if bad:
        raise MarkdownError(f"Images must use http(s) URLs; unsupported: {bad[:3]}")

    plain = markdown_to_plain(body)
    if not plain and not image_urls:
        raise MarkdownError("Article body is empty.")

    html = _sanitize(md_lib.markdown(body, extensions=["fenced_code", "tables", "sane_lists"]))

    final_topics = _normalize_topics(
        topics if topics is not None else (meta.get("topics") or meta.get("topic"))
    )

    cm_explicit = comment_mode is not None or "comment_mode" in meta or "commentMode" in meta
    cm = (comment_mode or meta.get("comment_mode") or meta.get("commentMode") or "open").strip().lower()
    if cm not in VALID_COMMENT_MODES:
        raise MarkdownError(f"comment_mode '{cm}' invalid; expected {VALID_COMMENT_MODES}.")

    return CompiledArticle(
        title=resolved_title,
        markdown=body,
        html=html,
        plain_text=plain,
        topics=final_topics,
        comment_mode=cm,
        comment_mode_explicit=cm_explicit,
        metadata=meta,
        expected=_expected_structure(body),
        image_urls=image_urls,
    )
