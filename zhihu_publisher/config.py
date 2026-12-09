"""Paths, URLs, and DOM selectors for the Zhihu column publisher.

Selectors mirror the verified JMY2003 flow (Draft.js column editor at
zhuanlan.zhihu.com/write). They are centralized here so a UI change only
needs one edit + one calibration run.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- filesystem layout ------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("ZHIHU_STATE_DIR", BASE_DIR / "state"))
SESSION_FILE = STATE_DIR / "session.json"        # Playwright storage_state (cookies)
PROFILE_DIR = STATE_DIR / "profile"              # headed persistent context (optional)

# --- network ----------------------------------------------------------------
CREATOR_URL = "https://zhuanlan.zhihu.com/write"   # the column editor
ARTICLE_URL = "https://zhuanlan.zhihu.com/p/{article_id}"
ARTICLE_EDIT_URL = "https://zhuanlan.zhihu.com/p/{article_id}/edit"
ARTICLE_API_URL = "https://zhuanlan.zhihu.com/api/articles/{article_id}"
ARTICLE_DRAFT_API_URL = ARTICLE_API_URL + "/draft"
HOME_URL = "https://www.zhihu.com/"
ME_API_URL = "https://www.zhihu.com/api/v4/me"     # returns user JSON when logged in
COOKIE_DOMAIN = ".zhihu.com"

# --- DOM selectors ----------------------------------------------------------
ARTICLE_TITLE_SELECTORS = [
    'textarea[placeholder*="请输入标题"]',
    'input[placeholder*="请输入标题"]',
]
ARTICLE_EDITOR_SELECTORS = [
    'div.public-DraftEditor-content[contenteditable="true"]',
    '[role="textbox"].public-DraftEditor-content[contenteditable="true"]',
]
PUBLISHED_BODY_SELECTORS = [
    "article .Post-RichTextContainer .RichText",
    "article .Post-RichText",
    "article [itemprop='articleBody']",
    "article .RichText.ztext",
]
TOPIC_INPUT_SELECTOR = 'input[placeholder="搜索话题..."]'
ADD_TOPIC_TEXT = "添加话题"

# Hidden file inputs that drive the editor's own uploads. The inline-image
# input is used to re-host remote images before pasting: feed the file, the
# editor runs POST api.zhihu.com/images {image_hash: md5} + binary PUT itself
# and inserts an <img> whose src is the signed pic-private URL — the editor's
# canonical form for not-yet-published images. That src is what we paste.
INLINE_IMAGE_INPUT_SELECTORS = [
    'input[accept^="image/webp"]',
    'input[accept*="image/png"]',
]

# Every image the editor inserts carries an empty caption block whose
# placeholder text pollutes innerText; stripped during verification.
CAPTION_PLACEHOLDER = "添加图片注释，不超过 140 字（可选）"

# Publish button text patterns. The editor's primary button publishes in one
# click (often no confirm dialog); a settings dialog may then ask for confirm.
PUBLISH_PRIMARY_TEXT = ("发布", "发表", "更新")
PUBLISH_CONFIRM_TEXT = ("确认发布", "确认更新", "发布", "发表", "更新", "提交")

# A canonical published article: https://zhuanlan.zhihu.com/p/<id>
PUBLISHED_HOST = "zhuanlan.zhihu.com"

# --- tunables ---------------------------------------------------------------
DEFAULT_TIMEOUT_MS = int(os.environ.get("ZHIHU_TIMEOUT_MS", "45000"))
PUBLISH_VERIFY_TIMEOUT_MS = int(os.environ.get("ZHIHU_PUBLISH_TIMEOUT_MS", "15000"))
PUBLISH_POLL_MS = 750

# Optional: point at system chromium if Playwright's bundled build is missing
# shared libs on this host.  e.g.  export ZHIHU_CHROMIUM_PATH=/usr/bin/chromium-browser
CHROMIUM_EXECUTABLE_PATH = os.environ.get("ZHIHU_CHROMIUM_PATH") or None
