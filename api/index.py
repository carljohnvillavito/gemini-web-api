"""Vercel entry point.

The Python preset forwards every path to this module **with the original path
intact**, so the engine's own routing table works unmodified. Do not add a
``/(.*) -> /api/index`` rewrite: it arrives as ``scope['path'] == '/api/index'``
and every page and API route 404s through the bearer gate instead.

The engine package lives under ``scraper/`` so the repository root stays a plain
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
