"""Planspiel: drei hypothetische Portfolios.

Regel: Für jedes Signal ab einer Score-Schwelle werden 1.000 € investiert – zum Eröffnungskurs der
ersten US-Börsensitzung, die NACH dem Zeitpunkt des Signals beginnt ("nächste Gelegenheit").
Mehrere Signale zum selben Ticker am selben Einstiegstag zählen als ein Kauf.
Euro werden zum EUR/USD-Schlusskurs des Einstiegstags getauscht; bewertet wird zum aktuellen Kurs
und aktuellen Wechselkurs. Gebühren, Spread und Steuern sind nicht berücksichtigt.
Zum Vergleich wird dasselbe Geld zu denselben Zeitpunkten in den S&P-500-ETF SPY gesteckt.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from . import prices
from .db import kv_get, kv_set

log = logging.getLogger(__name__)

THRESHOLDS = (80, 70, 50)
EUR_PER_TRADE = 1000.0
ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)


def _entry_bar(bars: list[dict], signal_utc: datetime) -> dict | None:
    for b in bars:
        session_open = datetime.combine(datetime.fromisoformat(b["d"]).date(), OPEN, ET)
        if session_open > signal_utc:
            return b
    return None


def _fx_on(fx: dict, day: str) -> float | None:
    rate = None
    for b in fx["bars"]:
        if b["d"] <= day:
            rate = b["c"]
        else:
            break
    return rate


def compute(con) -> dict:
    fx = prices.data("EURUSD=X")
    spy = prices.data("SPY")
    if not fx or not spy or not fx["bars"]:
        raise RuntimeError("Wechselkurs oder SPY-Kurse nicht verfügbar")
    fx_now = fx["last"]
    sigs = con.execute(
        """SELECT id, kind, ticker, name, score, created_at FROM signals
           WHERE kind IN ('insider', 'congress') AND ticker != '' AND score >= ?
           ORDER BY created_at""", (min(THRESHOLDS),)).fetchall()

    positions = []          # je Signal mit Einstieg
    waiting, no_price = [], []
    seen: set[tuple] = set()
    for s in sigs:
        t0 = datetime.strptime(s["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        d = prices.data(s["ticker"])
        if not d or not d["bars"]:
            no_price.append(s["ticker"])
            continue
        bar = _entry_bar(d["bars"], t0)
        if bar is None:
            waiting.append(s["ticker"])
            continue
        key = (s["ticker"], bar["d"])
        if key in seen:                      # gleicher Ticker, gleicher Einstiegstag -> ein Kauf
            # höchsten Score übernehmen
            for p in positions:
                if (p["ticker"], p["entry_date"]) == key:
                    p["score"] = max(p["score"], s["score"])
            continue
        seen.add(key)
        rate = _fx_on(fx, bar["d"])
        spy_bar = next((b for b in spy["bars"] if b["d"] == bar["d"]), None)
        usd = EUR_PER_TRADE * rate
        shares = usd / bar["o"]
        value_eur = shares * d["last"] / fx_now
        spy_value = (usd / spy_bar["o"]) * spy["last"] / fx_now if spy_bar else None
        positions.append({
            "ticker": s["ticker"], "name": s["name"], "kind": s["kind"], "score": s["score"],
            "signal": s["created_at"], "entry_date": bar["d"], "entry_usd": round(bar["o"], 4),
            "last_usd": round(d["last"], 4), "shares": round(shares, 4),
            "value_eur": round(value_eur, 2), "pl_eur": round(value_eur - EUR_PER_TRADE, 2),
            "pl_pct": value_eur / EUR_PER_TRADE - 1,
            "spy_value_eur": round(spy_value, 2) if spy_value else None,
        })

    books = []
    for t in THRESHOLDS:
        pos = [p for p in positions if p["score"] >= t]
        inv = EUR_PER_TRADE * len(pos)
        val = sum(p["value_eur"] for p in pos)
        spy_val = sum(p["spy_value_eur"] or EUR_PER_TRADE for p in pos)
        books.append({
            "threshold": t, "n": len(pos), "invested": inv, "value": round(val, 2),
            "pl": round(val - inv, 2), "pl_pct": (val / inv - 1) if inv else None,
            "spy_value": round(spy_val, 2), "spy_pl": round(spy_val - inv, 2),
            "spy_pl_pct": (spy_val / inv - 1) if inv else None,
            "winners": sum(1 for p in pos if p["pl_eur"] > 0),
        })
    result = {
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "price_time": spy["last_time"], "eurusd": fx_now,
        "books": books, "positions": positions,
        "waiting": sorted(set(waiting)), "no_price": sorted(set(no_price)),
    }
    kv_set(con, "planspiel", json.dumps(result))
    con.commit()
    for b in books:
        log.info("Planspiel ab Score %d: %d Käufe, investiert %.0f €, Wert %.2f € (%+.2f €, %s) | "
                 "gleich viel in SPY: %+.2f €", b["threshold"], b["n"], b["invested"], b["value"], b["pl"],
                 f"{b['pl_pct']:+.2%}" if b["pl_pct"] is not None else "–", b["spy_pl"])
    if waiting:
        log.info("Planspiel: warten auf Börsenöffnung: %s", ", ".join(result["waiting"]))
    if no_price:
        log.info("Planspiel: keine Kurse für %s", ", ".join(result["no_price"]))
    for p in sorted(positions, key=lambda p: -p["score"]):
        log.info("  %-6s Score %3d  Kauf %s @ %.2f $  jetzt %.2f $  %+.2f € (%+.1f%%)", p["ticker"], p["score"],
                 p["entry_date"], p["entry_usd"], p["last_usd"], p["pl_eur"], p["pl_pct"] * 100)
    return result


def load(con) -> dict | None:
    raw = kv_get(con, "planspiel")
    return json.loads(raw) if raw else None
