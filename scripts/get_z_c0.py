#!/usr/bin/env python3
"""Sign in through a real browser and print the fresh z_c0 cookie.

Opens a headed Chromium window on zhihu.com and waits for you to sign in
(the same flow as ``login --headed``), saves the session to
``state/session.json``, then prints the z_c0 value on stdout. Hand that
value to ``login --z-co`` on a headless host, or use it wherever a Zhihu
session cookie is needed.

    .venv/Scripts/python.exe scripts/get_z_c0.py
    .venv/Scripts/python.exe scripts/get_z_c0.py --timeout 600

A desktop session is required: the window must be visible so you can log in.
The printed token is a credential - do not paste it into logs, issues or
shell history.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zhihu_publisher.browser import ZhihuError, login, session_z_c0  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print a fresh Zhihu z_c0 after a browser login.")
    parser.add_argument("--timeout", type=int, default=300,
                        help="seconds to wait for the login to finish (default: 300)")
    args = parser.parse_args(argv)

    try:
        result = login(headed=True, timeout_s=args.timeout)
    except ZhihuError as exc:
        print(f"login failed: {exc}", file=sys.stderr)
        return 1

    user = result.get("user") or {}
    who = user.get("name") or user.get("id") or "?"
    print(f"# logged in as {who}", file=sys.stderr)
    print(session_z_c0())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
