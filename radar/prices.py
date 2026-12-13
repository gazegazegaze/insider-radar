"""Tagesschlusskurse. Primär Yahoo-Chart-Endpunkt, ersatzweise Stooq-CSV.

Beide Quellen sind kostenlos, aber inoffiziell: Sie können sich ohne Ankündigung ändern.
"""
from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime, timedelta, timezone

from .http import Client

log = logging.getLogger(__name__)

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d"
STOOQ = "https://stooq.com/q/d/l/?s={sym}.us&i=d"


def _yahoo(client: Client, ticker: str, start: date) -> list[tuple[str, float]]:
    p1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime.now(timezone.utc).timestamp())
    js = client.get(YAHOO.format(sym=ticker.replace(".", "-"), p1=p1, p2=p2)).json()
    res = js["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    out = []
    for ts, c in zip(res.get("timestamp", []), closes):
        if c is not None:
            out.append((datetime.fromtimestamp(ts, timezone.utc).date().isoformat(), float(c)))
    return out


def _stooq(client: Client, ticker: str, start: date) -> list[tuple[str, float]]:
    text = client.get(STOOQ.format(sym=ticker.lower().replace(".", "-"))).text
    rows = csv.DictReader(io.StringIO(text))
    return [(r["Date"], float(r["Close"])) for r in rows if r.get("Date", "") >= start.isoformat() and r.get("Close")]


def history(client: Client, ticker: str, start: date) -> list[tuple[str, float]]:
    """Liste (Datum, Schlusskurs), aufsteigend sortiert. Leer, wenn keine Quelle liefert."""
    for src in (_yahoo, _stooq):
        try:
            data = src(client, ticker, start - timedelta(days=3))
            if data:
                return sorted(data)
        except Exception as exc:
            log.debug("%s für %s fehlgeschlagen: %s", src.__name__, ticker, exc)
    log.warning("Keine Kurse für %s", ticker)
    return []
