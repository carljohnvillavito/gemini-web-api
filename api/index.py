"""Vercel entry point.

Vercel's Python runtime imports this module and serves the ASGI ``app``. The
engine package lives under ``scraper/`` so the repository root stays a plain
Node project for the CLI; the path shim keeps that layout intact.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRAPER = ROOT / "scraper"
if str(SCRAPER) not in sys.path:
    sys.path.insert(0, str(SCRAPER))

from gemini_scraper.server import app  # noqa: E402

__all__ = ["app"]
