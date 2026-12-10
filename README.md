# zhihu-publisher

Publish or update Markdown as a **知乎专栏 (Zhihu column article)** via headless Playwright,
with verified outcomes.

- [ZhihuSync](https://github.com/zhihu/ZhihuSync) documents an official OpenAPI publishing
  flow. This project uses the web editor because no documented official update endpoint is
  known for replacing an already published article at the same ID.
- On headless hosts, login is cookie-based (`z_c0`). Desktop systems can use
  `login --headed` to sign in in a browser window.
- A draft is never reported as published. A direct publish is confirmed only when the
  browser lands on a canonical `https://zhuanlan.zhihu.com/p/<id>` page with a matching title.

## Install on Linux/macOS

```bash
cd /path/to/zhihu-publisher
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

All commands go through `./run.sh` (uses the venv):

```bash
./run.sh --help
```

## Install on Windows

From PowerShell in the project directory (Python 3 must be installed):

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\run.cmd --help
```

[Playwright's Python installation guide](https://playwright.dev/python/docs/intro)
lists Windows 11+, Windows Server 2019+, and WSL as supported environments. Install
Chromium on the Windows machine with the command above; Playwright's browser binaries
are OS-specific and are installed separately from the Python package.

Use `.\run.cmd` in PowerShell or Command Prompt, or `.\run.ps1` in PowerShell if
scripts are enabled. Both launch `.venv\Scripts\python.exe` and pass arguments to
the same Python CLI. On a desktop, `.\run.cmd login --headed` opens the Zhihu
browser window and waits up to five minutes for login; `.\run.cmd status` checks
the saved session. Cookie login also works on Windows. The session remains in
`state/session.json` and is ignored by Git. On Windows, local files may use `\`
in shell arguments, while mapping paths use `/` for portability.

The Python code uses `pathlib` for temporary upload paths and a User-Agent matching
the host OS and launched Chromium version. The `publish` and `update` flows have
been exercised end to end on Windows 11 with Python 3.12 against a real column
article, including the editor's cold-start 403 handling.

## Fetch a fresh `z_c0` with a script

`scripts/get_z_c0.py` opens a real browser window, waits for you to sign in on
Zhihu (up to `--timeout` seconds, default 300), saves the session to
`state/session.json`, and prints the new `z_c0` on stdout:

```bash
.venv/Scripts/python.exe scripts/get_z_c0.py            # Windows
.venv/bin/python scripts/get_z_c0.py                     # macOS / Linux
python scripts/get_z_c0.py --timeout 600 > z_c0.txt      # when you need more time
```

The `# logged in as ...` line goes to stderr, so `> z_c0.txt` captures only the
token. That token is a credential: it grants access to the account, so do not
commit it, paste it into issues, or keep it in shell history longer than needed.

## Cookie login on a headless host

On a host without a display, provide a session cookie from a browser where you
are already signed in:

1. Open https://www.zhihu.com and log in (in a browser where you're signed in).
2. DevTools → Application → Cookies → `https://www.zhihu.com` → copy the **`z_c0`** value.
3. Store it:

```bash
./run.sh login --z-co "2|1:0|...."          # also grabs/derives d_c0 automatically on touch
./run.sh status                             # → {"logged_in": true, "user": {"name": ...}}
```

Alternatives: `--cookie-header "z_c0=...; d_c0=..."`, `--cookie-file cookies.txt`
(Playwright JSON or Netscape format). The session is saved to `state/session.json`
(gitignored). Re-run `login` whenever `status` shows logged out.

## Publish

```bash
./run.sh publish articles/my-article.md             # stage a verified draft
./run.sh publish articles/my-article.md --direct    # publish immediately (verified /p/<id> + title)
./run.sh publish articles/my-article.md --title "..." --topic 人工智能 --topic 软件工程
```

## Update an existing published article

```bash
./run.sh update articles/my-article.md --id 1234567890123456789
./run.sh update articles/my-article.md --id https://zhuanlan.zhihu.com/p/1234567890123456789 --direct
```

The first command saves and reloads the article's **edit draft**; the public article is
not reported as updated. `--direct` submits the edit, then reads the public page at the
original ID and checks the title, normalized body text, and structure before returning
`status: "updated"`. Both commands require the target article to be published and the
logged-in account to have edit access. The original ID is always handled as a string.

## Local Markdown ↔ Zhihu article mapping template

Use [`articles/`](articles/) for all local Markdown articles. The repository tracks
only `articles/.gitkeep`, so a clone has an empty folder ready for your files.
[`article-map.example.json`](article-map.example.json) shows a one-to-one mapping
from a repository-relative Markdown path to a published Zhihu article ID:

```json
{
  "articles": {
    "articles/example.md": "1234567890123456789"
  }
}
```

The example path and ID are placeholders, not a real article. Copy the template to
`article-map.json` and replace them with your local path and Zhihu article ID.
Keep IDs as strings to preserve 19-digit values, and use `/` in paths on both
Windows and Unix. Each Markdown path should map to one ID, and each ID should
appear once. The current `update` command still takes `--id` explicitly; the
mapping is a reference for manual updates, not an active automatic sync feature.

Real files under `articles/`, `article-map.json`, and `state/` are ignored by Git.
Do not force-add them: the Markdown may contain private content, the mapping
identifies your articles, and `state/` stores login cookies. Keep any desired
version history in a separate private backup.

The update command replaces the title and entire body. Keep a private backup of the
original Markdown before updating. Topics and `comment_mode` in update input are rejected:
the internal editor does not expose all of the original article's publishing settings,
so review its column, comment, creation and reward settings in Zhihu after submission.
Images follow the same remote `http(s)` rule as `publish`.

This uses Zhihu's undocumented web editor and its edit-draft read endpoint. It may need
recalibration when Zhihu changes its UI or responses. A successful draft save or submit
click alone does **not** prove the public article changed. If the result is `unconfirmed`,
inspect the original article and edit draft before retrying; the change may already have
been applied.

### Markdown format

```markdown
---
title: "标题（≤100 字）"
topics: [人工智能, 软件工程]   # ≤5 topics; matched to Zhihu's suggestions
comment_mode: open            # open | review | closed
---

正文……支持标题 / 列表 / 引用 / 代码块 / 链接 / 表格 / 远程图片（http(s)）。
单独一行的 `---`（前后各留一个空行）会变成知乎的**分割线**，用于章节内的场景转场。
```

- Title: `--title` > frontmatter `title` > first `# H1` (H1 is stripped from the body).
- Images must be `http(s)` URLs — clipboard paste can't carry local files; Zhihu re-hosts them.
- Without `--direct`, the tool reloads the editor to confirm Zhihu actually saved the draft.

## Result JSON

```jsonc
{ "status": "staged" | "published" | "updated" | "unconfirmed" | "blocked", "title": "...",
  "editor_verification": {...}, "publish_verification": {...} }
```

- `staged` — draft saved and verified. Not published.
- `published` — confirmed on `/p/<id>` with matching title.
- `updated` — original `/p/<id>` publicly shows the replacement title and body.
- `unconfirmed` — **do not assume success.** Read the verification detail; the editor may have
  changed, or a topic wasn't matched. Inspect before retrying.
- `blocked` — login wall / captcha / rate limit. Re-login.

## Troubleshooting

- **`not_logged_in` / `status` logged out** → `z_c0` expired; re-login.
- **`Could not find visible element for '...'`** → Zhihu changed the editor DOM. Edit the
  selector lists in `zhihu_publisher/config.py` and do one calibration `publish` (no `--direct`).
- **Paste didn't take (editor empty / `unconfirmed`)** → the tool tries clipboard-write then a
  synthetic paste event; if both fail, run with a display (`--headed` under Xvfb) or check that
  the editor's Draft.js paste handler still accepts `text/html`.
- **`403` on the first article navigation** → Zhihu's anti-bot shell answers 403 to the first
  request in a fresh context even with a valid session, then 200 on the next one. The tool warms
  the context up and retries such navigations, so a lone 403 in a log is not a failure; only a
  persistent 403 (`blocked`) is.
- **Playwright won't launch** → set `ZHIHU_CHROMIUM_PATH=/usr/bin/chromium-browser` to use the
  system browser instead of the bundled build.

## Tests

The suite is offline (`unittest`, no network) and covers Markdown compilation,
cookie parsing, the editor verification gates, the cold-start warm-up retry and
the update flow:

```bash
PYTHONPATH=. .venv/Scripts/python.exe -m unittest discover -s tests   # Windows
PYTHONPATH=. .venv/bin/python -m unittest discover -s tests            # macOS / Linux
```

## Calling from Claude Code

`SKILL.md` wraps this as a `zhihu-publish` skill. Stage before publishing, read the JSON
`status`, and never report a draft or an `unconfirmed` result as published.

## Files

```
zhihu_publisher/
  config.py      URLs, selectors, tunables
  markdown.py    frontmatter -> title + sanitized HTML + structure counts
  browser.py     headless context, cookie login, session verify
  publisher.py   fill title, paste, verify editor, topics, publish, verify outcome
  updater.py     target ownership/edit checks, draft update, public-page verification
  cli.py         login / status / publish / update  (JSON output)
scripts/get_z_c0.py  interactive browser login that prints a fresh z_c0
SKILL.md         Claude Code skill wrapper
run.sh           Unix venv wrapper
run.cmd          Windows Command Prompt / PowerShell wrapper
run.ps1          Windows PowerShell wrapper
articles/        reserved local Markdown directory (content ignored by Git)
article-map.example.json  path -> article ID example
```
