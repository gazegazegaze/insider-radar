"""Kurse von Yahoo (inoffizieller Chart-Endpunkt, kostenlos).

Pro Lauf wird jeder Ticker höchstens einmal abgefragt (1 Jahr Tagesdaten) und zwischengespeichert.
Bewusst ohne lange Wiederholungen: Ein fehlender Kurs darf den Lauf nicht minutenlang aufhalten.
Stooq als Ersatzquelle ist entfallen – es ist von GitHub-Servern aus nicht erreichbar.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger(__name__)

HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
YAHOO = "https://{host}/v8/finance/chart/{sym}?range=1y&interval=1d"
# Neutrale App-Kennung ohne persönliche Daten (keine E-Mail, kein Konto-/Repo-Name).
# Eine vorgetäuschte Browser-Kennung beantwortet Yahoo von GitHub-Servern aus mit 429.
UA = "insider-radar/1.0"

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept": "application/json"})
_cache: dict[str, dict | None] = {}


def _fetch(ticker: str) -> dict | None:
    sym = ticker.replace(".", "-") if not ticker.endswith("=X") else ticker
    for attempt, host in enumerate(HOSTS * 2):
        try:
            r = _session.get(YAHOO.format(host=host, sym=sym), timeout=15)
            if r.status_code == 429 and attempt < 3:
                time.sleep(2 + 3 * attempt)
                continue
            r.raise_for_status()
            res = (r.json().get("chart") or {}).get("result") or []
            if not res:
                return None
            res = res[0]
            tz = ZoneInfo(res["meta"].get("exchangeTimezoneName") or "America/New_York")
            q = res["indicators"]["quote"][0]
            bars = []
            for ts, o, c in zip(res.get("timestamp") or [], q.get("open") or [], q.get("close") or []):
                if c is None:
                    continue
                bars.append({"d": datetime.fromtimestamp(ts, tz).date().isoformat(),
                             "o": float(o) if o is not None else float(c), "c": float(c)})
            meta = res["meta"]
            return {"bars": bars, "tz": tz.key,
                    "last": float(meta["regularMarketPrice"]) if meta.get("regularMarketPrice") else
                            (bars[-1]["c"] if bars else None),
                    "last_time": datetime.fromtimestamp(meta.get("regularMarketTime") or 0, tz).isoformat()}
        except Exception as exc:
            log.info("Yahoo %s: %s", ticker, exc)
            return None
    return None


def data(ticker: str) -> dict | None:
    """{'bars': [{'d','o','c'}...], 'last': float, 'last_time': iso, 'tz': str} oder None."""
    if not ticker:
        return None
    if ticker not in _cache:
        _cache[ticker] = _fetch(ticker)
        d = _cache[ticker]
        log.info("Kurse %-8s %s", ticker,
                 f"{len(d['bars'])} Tage bis {d['bars'][-1]['d']}, aktuell {d['last']}" if d and d["bars"]
                 else "keine Daten")
    return _cache[ticker]


def history(client, ticker: str, start: date) -> list[tuple[str, float]]:
    """(Datum, Schlusskurs) ab start – kompatibel zur bisherigen Schnittstelle."""
    d = data(ticker)
    if not d:
        return []
    s = (start - timedelta(days=3)).isoformat()
    return [(b["d"], b["c"]) for b in d["bars"] if b["d"] >= s]
