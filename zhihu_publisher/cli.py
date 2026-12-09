"""Command-line interface.

Subcommands:
  login    establish a session (cookies or interactive desktop browser)
  status   report whether the stored session is still valid
  publish  compile Markdown and stage a draft, or publish with --direct
  update   replace an existing article's edit draft, or submit with --direct

All results are printed as JSON on stdout for easy parsing by Claude Code.
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback

from . import __version__
from .browser import BlockedError, NotLoggedInError, ZhihuError, login, status


def _print(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _run_login(args: argparse.Namespace) -> int:
    info = login(z_co=args.z_co, d_co=args.d_co, cookie_header=args.cookie_header,
                 cookie_file=args.cookie_file, headed=args.headed)
    _print({"ok": True, "action": "login", **info})
    return 0


def _run_status(args: argparse.Namespace) -> int:
    res = status()
    _print({"action": "status", **res})
    return 0 if res.get("logged_in") else 1


def _run_publish(args: argparse.Namespace) -> int:
    # imported lazily so `status`/`login` don't require a usable browser session
    from .publisher import publish
    result = publish(
        args.file, direct=args.direct, title=args.title,
        topics=args.topic, headless=not args.headed,
    )
    _print(result)
    return 0 if result.get("status") in ("staged", "published") else 1


def _run_update(args: argparse.Namespace) -> int:
    from .updater import update
    result = update(args.file, args.id, direct=args.direct, title=args.title,
                    headless=not args.headed)
    _print(result)
    return 0 if result.get("status") in ("staged", "updated") else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zhihu-publisher",
        description="Publish or update Markdown in a Zhihu column (专栏) via browser automation.",
    )
    p.add_argument("--version", action="version", version=f"zhihu-publisher {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pl = sub.add_parser("login", help="store a Zhihu session from cookies or a browser login")
    pl.add_argument("--z-co", help="z_c0 auth token (recommended)")
    pl.add_argument("--d-co", help="d_c0 device cookie (optional)")
    pl.add_argument("--cookie-header", help='raw "name=val; ..." or "Cookie: ..." string')
    pl.add_argument("--cookie-file", help="path to Playwright JSON cookies or Netscape cookies.txt")
    pl.add_argument("--headed", action="store_true", help="interactive browser login (desktop only)")
    pl.set_defaults(func=_run_login)

    ps = sub.add_parser("status", help="check the stored session")
    ps.set_defaults(func=_run_status)

    pp = sub.add_parser("publish", help="stage a draft or publish an article")
    pp.add_argument("file", help="Markdown file (.md)")
    pp.add_argument("--direct", action="store_true",
                    help="publish immediately. Without it, only a draft is staged.")
    pp.add_argument("--title", help="override title (frontmatter / # H1 otherwise)")
    pp.add_argument("--topic", action="append", default=None,
                    help="topic to attach; repeat for multiple (<=5)")
    pp.add_argument("--headed", action="store_true",
                    help="run the browser visibly (desktop only). Default: headless.")
    pp.set_defaults(func=_run_publish)

    up = sub.add_parser("update", help="stage an edit to an existing published article")
    up.add_argument("file", help="replacement Markdown file (.md)")
    up.add_argument("--id", required=True,
                    help="original article ID or https://zhuanlan.zhihu.com/p/<id>")
    up.add_argument("--direct", action="store_true",
                    help="submit the edit now; without it, only the edit draft is staged")
    up.add_argument("--title", help="override title (frontmatter / # H1 otherwise)")
    up.add_argument("--headed", action="store_true", help="run the browser visibly")
    up.set_defaults(func=_run_update)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except NotLoggedInError as e:
        _print({"ok": False, "error": "not_logged_in", "message": str(e)}); return 1
    except BlockedError as e:
        _print({"ok": False, "error": "blocked", "message": str(e)}); return 1
    except ZhihuError as e:
        _print({"ok": False, "error": "zhihu_error", "message": str(e)}); return 1
    except Exception as e:  # noqa: BLE001 - surface any failure as JSON
        _print({"ok": False, "error": type(e).__name__,
                "message": str(e), "trace": traceback.format_exc()})
        return 1


if __name__ == "__main__":
    sys.exit(main())
