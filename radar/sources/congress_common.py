"""Gemeinsame Hilfen für House- und Senate-Meldungen."""
from __future__ import annotations

import re
from datetime import datetime

AMOUNT_RE = re.compile(r"\$\s*([\d,]+)\s*(?:-|–)\s*\$\s*([\d,]+)|Over\s*\$\s*([\d,]+)", re.I)


def parse_amount(text: str) -> tuple[float | None, float | None]:
    """'$1,001 - $15,000' -> (1001, 15000); 'Over $50,000,000' -> (50000001, None)."""
    m = AMOUNT_RE.search(text or "")
    if not m:
        return None, None
    if m.group(3):
        return float(m.group(3).replace(",", "")) + 1, None
    return float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))


def us_date(s: str) -> str:
    """'01/15/2026' oder '1/5/2026' -> '2026-01-15'. Leerer String, wenn unlesbar."""
    s = (s or "").strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def norm_type(t: str) -> str:
    t = (t or "").strip().lower()
    if t.startswith("p"):
        return "purchase"
    if t.startswith("s"):
        return "sale"
    if t.startswith("e"):
        return "exchange"
    return t


def clean_ticker(t: str) -> str:
    t = (t or "").strip().upper()
    if t in ("", "--", "N/A"):
        return ""
    return t if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,7}", t) else ""
