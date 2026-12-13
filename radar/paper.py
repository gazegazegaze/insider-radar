"""Paper-Trading: Jedes Signal wird zum Schlusskurs des ersten Handelstags NACH dem Signal "gekauft"
(kein Blick in die Zukunft) und nach 5/20/60 Handelstagen gegen den Benchmark (SPY) bewertet.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date

from .prices import history

log = logging.getLogger(__name__)


def _after(series: list[tuple[str, float]], day: str) -> int | None:
    for i, (d, _) in enumerate(series):
        if d > day:
            return i
    return None


def update(con, client, benchmark: str = "SPY", horizons=(5, 20, 60), max_age_days: int = 120) -> int:
    rows = con.execute(
        """SELECT p.signal_id, p.ticker, p.status, p.entry_date, p.entry_price, p.bench_entry,
                  substr(s.created_at, 1, 10) AS created
           FROM paper p JOIN signals s ON s.id = p.signal_id
           WHERE p.status IN ('pending', 'open')""").fetchall()
    if not rows:
        return 0
    oldest = min(date.fromisoformat(r["created"]) for r in rows)
    bench = history(client, benchmark, oldest)
    bmap = dict(bench)
    cache: dict[str, list] = {}
    updated = 0
    for r in rows:
        if (date.today() - date.fromisoformat(r["created"])).days > max_age_days + 30:
            con.execute("UPDATE paper SET status='closed' WHERE signal_id=?", (r["signal_id"],))
            continue
        series = cache.setdefault(r["ticker"], history(client, r["ticker"], date.fromisoformat(r["created"])))
        if not series:
            if (date.today() - date.fromisoformat(r["created"])).days > 5:
                con.execute("UPDATE paper SET status='no_price' WHERE signal_id=?", (r["signal_id"],))
            continue
        i = _after(series, r["created"])
        if i is None:
            continue                                   # noch kein Handelstag seit dem Signal
        entry_date, entry = series[i]
        b_entry = bmap.get(entry_date)
        if r["status"] == "pending":
            con.execute("UPDATE paper SET status='open', entry_date=?, entry_price=?, bench_entry=? "
                        "WHERE signal_id=?", (entry_date, entry, b_entry, r["signal_id"]))
            updated += 1
        for h in horizons:
            if i + h >= len(series):
                continue
            mark_date, price = series[i + h]
            b_price = bmap.get(mark_date)
            ret = price / entry - 1
            b_ret = (b_price / b_entry - 1) if (b_price and b_entry) else None
            cur = con.execute(
                """INSERT OR IGNORE INTO paper_marks VALUES (?,?,?,?,?,?,?,?)""",
                (r["signal_id"], h, mark_date, price, b_price, ret, b_ret,
                 (ret - b_ret) if b_ret is not None else None))
            updated += cur.rowcount
        if all(i + h < len(series) for h in horizons):
            con.execute("UPDATE paper SET status='closed' WHERE signal_id=?", (r["signal_id"],))
    con.commit()
    log.info("Paper-Trading: %d Einträge aktualisiert", updated)
    return updated


def stats(con) -> list[dict]:
    """Kennzahlen je Signalart, Score-Band und Horizont."""
    rows = con.execute(
        """SELECT s.kind, s.score, m.horizon, m.ret, m.excess FROM paper_marks m
           JOIN signals s ON s.id = m.signal_id WHERE m.excess IS NOT NULL""").fetchall()
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        band = "80–100" if r["score"] >= 80 else "50–79" if r["score"] >= 50 else "0–49"
        groups[(r["kind"], band, r["horizon"])].append(r)
        groups[("alle", band, r["horizon"])].append(r)
    out = []
    for (kind, band, h), rs in sorted(groups.items()):
        ex = [x["excess"] for x in rs]
        out.append({"kind": kind, "band": band, "horizon": h, "n": len(rs),
                    "avg_ret": sum(x["ret"] for x in rs) / len(rs),
                    "avg_excess": sum(ex) / len(ex),
                    "hit_rate": sum(1 for e in ex if e > 0) / len(ex)})
    return out
