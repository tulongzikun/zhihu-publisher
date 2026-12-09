---
name: zhihu-publish
description: Create or update a Zhihu column article from Markdown through the web editor, stage an edit draft, check the saved login session, or verify a submitted article. Use cookie login on headless hosts or interactive login on desktops.
---

# Zhihu Column Publisher

Create or update a 知乎专栏 article through Playwright. A draft is never reported as
published. An update is confirmed only when the
original public article ID shows the replacement title and body.

Resolve `SKILL_DIR` to the directory containing this file. Use the wrapper for the
current OS so the project virtual environment is used. On Unix:

```bash
SKILL_DIR="/path/to/zhihu-publisher"
"$SKILL_DIR/run.sh" <command> [...args]
```

On Windows, use `run.cmd` from Command Prompt or PowerShell, or `run.ps1` from
PowerShell. See `README.md` for the Windows setup commands.

## Setup (one-time)

Run `login` first. On a headless host, the user supplies the `z_c0` cookie from their
own browser (DevTools → Application → Cookies → `https://www.zhihu.com` → `z_c0`):

```bash
"$SKILL_DIR/run.sh" login --z-co "2|1:0|..."
"$SKILL_DIR/run.sh" status      # confirm the session is valid, shows the username
```

On a desktop, `run.cmd login --headed` (Windows) or `run.sh login --headed` (Unix)
opens an interactive login window. Check `status` afterward.

Session lives in `$SKILL_DIR/state/session.json` (gitignored). Re-login when `status`
reports logged_out.

## Publish

Stage a draft first whenever the user did not explicitly ask to publish:

```bash
"$SKILL_DIR/run.sh" publish /absolute/path/to/article.md            # stages a draft
"$SKILL_DIR/run.sh" publish /absolute/path/to/article.md --direct   # publishes now
```

`--direct` clicks Zhihu's one-shot publish button and only reports `status: "published"`
after confirming a canonical `/p/<id>` URL + matching title. Without `--direct`, it leaves
a verified draft (`status: "staged"`) and reports the persisted title.

## Update a published article

Use the original article ID or its canonical URL. The command replaces the title and
entire body; keep a private backup of the local Markdown first. Without `--direct`, it
saves and verifies the edit draft. `--direct` submits the edit and verifies the original
public article ID, title, and body before returning `status: "updated"`.

```bash
"$SKILL_DIR/run.sh" update /absolute/path/to/article.md --id 123456789
"$SKILL_DIR/run.sh" update /absolute/path/to/article.md --id 123456789 --direct
```

This path uses undocumented web editor behavior. It first checks the target article
and edit access. Topic and comment-mode changes are unsupported. After an update,
check the article's column, comments, creation declaration, and reward settings in
Zhihu because the edit interface does not return all original settings.

`articles/` is reserved for local Markdown, with
`article-map.example.json` showing path-to-ID pairs. The mapping is only an example;
the current `update` command still requires `--id`.

### Markdown input

Frontmatter is optional. Title comes from `--title` > frontmatter `title` > first `# H1`
(the first H1 is stripped from the body). Images must use `http(s)` URLs.

```markdown
---
title: "文章标题（≤100 字）"
topics: [人工智能, 软件工程]   # ≤5, matched against Zhihu topic suggestions
comment_mode: open            # open | review | closed
---

正文 Markdown……
```

## Operating rules (critical)

1. **Stage before submit.** Unless the user explicitly asks to publish or update the
   public article, omit `--direct`. Never claim a draft was published or updated.
2. **Trust only the JSON `status`.** Read `status` from stdout: `staged`, `published`,
   `updated`, `unconfirmed`, or `blocked`. For `unconfirmed`, surface the available
   `editor_verification`, `publish_verification`, and `public_verification` detail.
3. **Never retry a mutating action after `unconfirmed`.** It may already have taken effect;
   inspect first.
4. **Topics are exact-match only.** If a requested topic has no exact Zhihu suggestion,
   `topic_verification.status` is `unconfirmed`; do not auto-substitute a different topic.
5. If `status` is `blocked` (login wall / captcha), stop and ask the user to re-login.
6. If selectors break (Zhihu changed its editor DOM), the tool says so explicitly — adjust
   `zhihu_publisher/config.py` selectors and do one calibration run.

All output is JSON on stdout. Errors return JSON with `ok: false` and exit code 1.
