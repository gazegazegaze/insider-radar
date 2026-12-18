"""Score 0–100 für Insider- und Kongress-Käufe.

Belegte Bausteine:
- Routine vs. opportunistisch (Cohen/Malloy/Pomorski, Journal of Finance 2012): Ein Insider gilt als
  "routinemäßig", wenn er in den drei Vorjahren jeweils im selben Kalendermonat gehandelt hat. Nur die
  übrigen, "opportunistischen" Trades hatten in der Studie Vorhersagekraft.
- Führungspositionen im Kongress (VoxEU/CEPR-Kolumne zu Daten 1995–2021): Trades von Abgeordneten in
  Führungsrollen schnitten deutlich besser ab als die normaler Abgeordneter.

Heuristische Bausteine (plausibel, aber nicht eigens belegt): Größe, Cluster mehrerer Käufer,
Positionsaufstockung, Ausschuss-Branchen-Treffer, Überschneidung Insider/Kongress, Meldeverzug.
Die Gewichte sind Startwerte und sollen mit dem Paper-Trading-Log überprüft werden.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta


@dataclass
class Scored:
    score: int
    reasons: list[str] = field(default_factory=list)

    def add(self, pts: int, why: str) -> None:
        if pts:
            self.score += pts
            self.reasons.append(f"{why} ({pts:+d})")

    def done(self) -> "Scored":
        self.score = max(0, min(100, self.score))
        return self


# ---------------------------------------------------------------- Routine-Erkennung

def classify_routine(con, owner_cik: str, tx_date: str, history_complete: bool) -> str:
    """'routine' | 'opportunistic' | 'unknown' nach Cohen/Malloy/Pomorski."""
    y, m = int(tx_date[:4]), tx_date[5:7]
    months = [f"{y - k}-{m}" for k in (1, 2, 3)]
    hits = con.execute(
        f"SELECT COUNT(*) FROM insider_activity WHERE owner_cik=? AND ym IN ({','.join('?' * 3)})",
        (owner_cik, *months)).fetchone()[0]
    if hits == 3:
        return "routine"
    if history_complete:
        return "opportunistic"
    # Ohne vollständige Historie: nur sicher, wenn in den Vorjahren nachweislich gehandelt wurde,
    # aber nicht in jedem Jahr im selben Monat.
    any_hist = con.execute(
        "SELECT 1 FROM insider_activity WHERE owner_cik=? AND ym BETWEEN ? AND ? LIMIT 1",
        (owner_cik, f"{y - 3}-01", f"{y - 1}-12")).fetchone()
    return "opportunistic" if any_hist else "unknown"


# ---------------------------------------------------------------- Insider (Form 4)

def size_points(value: float) -> int:
    for limit, pts in ((5_000_000, 30), (1_000_000, 25), (500_000, 20), (250_000, 15), (100_000, 8)):
        if value >= limit:
            return pts
    return 0


def score_insider(*, value: float, routine: str, is_officer: bool, is_director: bool,
                  title: str, position_increase: float | None, cluster_buyers: int,
                  congress_overlap: int, plan_10b5_1: bool, filing_delay_days: int | None = None) -> Scored:
    s = Scored(0)
    s.add(size_points(value), f"Kaufsumme {fmt_usd(value)}")
    s.add({"opportunistic": 20, "unknown": 8, "routine": -20}[routine],
          {"opportunistic": "opportunistisch (kein Routinemuster)",
           "unknown": "Routine-Status unbekannt",
           "routine": "Routinekäufer (gleicher Monat in 3 Vorjahren)"}[routine])
    if is_officer or is_director:
        s.add(5, f"{title or ('Direktor' if is_director else 'Officer')}")
    if position_increase is not None:
        if position_increase >= 0.5:
            s.add(15, f"Position um {position_increase:.0%} aufgestockt")
        elif position_increase >= 0.2:
            s.add(10, f"Position um {position_increase:.0%} aufgestockt")
    if cluster_buyers >= 3:
        s.add(25, f"Cluster: {cluster_buyers} Insider kaufen binnen 14 Tagen")
    elif cluster_buyers == 2:
        s.add(15, "Cluster: 2 Insider kaufen binnen 14 Tagen")
    if congress_overlap:
        s.add(10, f"auch Kongress-Kauf binnen 30 Tagen ({congress_overlap})")
    if plan_10b5_1:
        s.add(-30, "vorab geplanter 10b5-1-Kauf")
    # Form 4 ist binnen 2 Geschäftstagen fällig; deutlich spätere Meldungen sind kein frisches Signal mehr
    if filing_delay_days is not None and filing_delay_days > 7:
        s.add(-20, f"verspätet gemeldet ({filing_delay_days} Tage nach dem Kauf)")
    return s.done()


# ---------------------------------------------------------------- Kongress

def amount_points(low: float | None) -> int:
    low = low or 0
    for limit, pts in ((1_000_001, 30), (250_001, 25), (100_001, 20), (50_001, 15), (15_001, 10)):
        if low >= limit:
            return pts
    return 0


def score_congress(*, amount_low: float | None, amount_high: float | None, committee_match: list[str],
                   leader: bool, chair_match: bool, other_members: int, insider_overlap: int,
                   delay_days: int | None) -> Scored:
    s = Scored(0)
    s.add(amount_points(amount_low), f"Betrag {fmt_range(amount_low, amount_high)}")
    if committee_match:
        s.add(25, "Ausschuss beaufsichtigt Branche: " + ", ".join(committee_match))
    if chair_match:
        s.add(10, "Vorsitz/Ranking Member in diesem Ausschuss")
    if leader:
        s.add(15, "Führungsrolle im Kongress")
    if other_members >= 2:
        s.add(20, f"{other_members + 1} Abgeordnete kaufen binnen 30 Tagen")
    elif other_members == 1:
        s.add(10, "2 Abgeordnete kaufen binnen 30 Tagen")
    if insider_overlap:
        s.add(20, f"auch Insider-Kauf (Form 4) binnen 30 Tagen ({insider_overlap})")
    if delay_days is not None:
        if delay_days <= 10:
            s.add(10, f"zügig gemeldet ({delay_days} Tage nach Trade)")
        elif delay_days > 45:
            s.add(-5, f"verspätet gemeldet ({delay_days} Tage)")
    return s.done()


# ---------------------------------------------------------------- Kontextabfragen

def cluster_buyers(con, issuer_cik: str, tx_date: str, window: int = 14) -> int:
    d = date.fromisoformat(tx_date)
    return con.execute(
        """SELECT COUNT(DISTINCT owner_cik) FROM insider_tx
           WHERE issuer_cik=? AND code='P' AND tx_date BETWEEN ? AND ?""",
        (issuer_cik, (d - timedelta(days=window)).isoformat(), (d + timedelta(days=window)).isoformat()),
    ).fetchone()[0]


def congress_buys(con, ticker: str, around: str, days: int = 30, exclude_member: str | None = None) -> int:
    if not ticker:
        return 0
    d = date.fromisoformat(around)
    q = """SELECT COUNT(DISTINCT COALESCE(bioguide, member)) FROM congress_tx
           WHERE ticker=? AND tx_type='purchase' AND tx_date BETWEEN ? AND ?"""
    args = [ticker, (d - timedelta(days=days)).isoformat(), (d + timedelta(days=days)).isoformat()]
    if exclude_member:
        q += " AND COALESCE(bioguide, member) != ?"
        args.append(exclude_member)
    return con.execute(q, args).fetchone()[0]


def insider_buys(con, ticker: str, around: str, days: int = 30) -> int:
    if not ticker:
        return 0
    d = date.fromisoformat(around)
    return con.execute(
        """SELECT COUNT(DISTINCT owner_cik) FROM insider_tx
           WHERE ticker=? AND code='P' AND tx_date BETWEEN ? AND ?""",
        (ticker, (d - timedelta(days=days)).isoformat(), (d + timedelta(days=days)).isoformat()),
    ).fetchone()[0]


# ---------------------------------------------------------------- Formatierung

def top_reasons(reasons: list[str], n: int = 4) -> str:
    """Die gewichtigsten Gründe zuerst, ohne Punktangabe."""
    def pts(r: str) -> int:
        m = re.search(r"\(([+-]\d+)\)$", r)
        return abs(int(m.group(1))) if m else 0
    return "; ".join(r.rsplit(" (", 1)[0] for r in sorted(reasons, key=pts, reverse=True)[:n])


def de_num(v: float, decimals: int = 0) -> str:
    s = f"{v:,.{decimals}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def fmt_usd(v: float | None) -> str:
    if v is None:
        return "?"
    if v >= 1_000_000:
        return f"{de_num(v / 1_000_000, 2)} Mio. $"
    if v >= 1_000:
        return f"{de_num(v / 1_000)} Tsd. $"
    return f"{de_num(v, 2)} $"


def fmt_range(lo: float | None, hi: float | None) -> str:
    if lo is None:
        return "?"
    if hi is None:
        return f"über {fmt_usd(lo - 1)}"
    return f"{fmt_usd(lo)} – {fmt_usd(hi)}"
