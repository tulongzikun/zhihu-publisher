"""Zhihu column publisher — Markdown -> 知乎专栏, via Playwright.

A faithful, environment-aware port of the browser-automation publish route.
Login is established by cookie injection (headless-friendly) or a headed
browser; publishing runs headless against the Draft.js column editor.
"""

__version__ = "0.1.0"
