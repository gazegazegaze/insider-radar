"""Stammdaten: Abgeordnete + Ausschüsse (unitedstates/congress-legislators) und Ticker -> Branche (SEC)."""
from __future__ import annotations

import json
import logging
import unicodedata
from datetime import date

import yaml

from .db import kv_get, kv_set
from .http import Client

log = logging.getLogger(__name__)

LEG_URL = "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/legislators-current.yaml"
CM_URL = "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/committee-membership-current.yaml"
COMMITTEES_URL = "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/committees-current.yaml"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:0>10}.json"

# Branchen nach SIC-Code (Bereiche inklusiv) und Ausschüsse, die diese Branche beaufsichtigen.
# Die Zuordnung ist eine pragmatische Näherung, keine offizielle Liste.
SECTORS: dict[str, dict] = {
    "Rüstung":        {"sic": [(3480, 3489), (3720, 3729), (3760, 3769), (3795, 3795), (3812, 3812)],
                       "committees": {"HSAS", "SSAS", "HLIG", "SLIN", "HSHM", "SSGA"}},
    "Energie":        {"sic": [(1200, 1399), (2900, 2999), (4900, 4991)],
                       "committees": {"HSIF", "SSEG", "SSEV", "HSII"}},
    "Finanzen":       {"sic": [(6000, 6411), (6500, 6799)],
                       "committees": {"HSBA", "SSBK"}},
    "Gesundheit":     {"sic": [(2830, 2836), (3841, 3845), (3851, 3851), (5122, 5122), (6324, 6324), (8000, 8099)],
                       "committees": {"HSIF", "SSHR", "SSFI", "HSWM", "SPAG"}},
    "Tech & Telekom": {"sic": [(3570, 3579), (3600, 3699), (4800, 4899), (7370, 7379)],
                       "committees": {"HSIF", "SSCM", "HSSY", "HSZS", "HSJU", "SSJU"}},
    "Landwirtschaft": {"sic": [(100, 999), (2000, 2099), (2870, 2879), (3523, 3523)],
                       "committees": {"HSAG", "SSAF"}},
    "Verkehr":        {"sic": [(3710, 3716), (3730, 3743), (4000, 4799)],
                       "committees": {"HSPW", "SSCM"}},
    "Bau & Rohstoffe": {"sic": [(1000, 1199), (1400, 1799), (3310, 3399)],
                       "committees": {"HSPW", "SSEV", "HSII", "SSEG"}},
}


def sector_for_sic(sic: int | None) -> str | None:
    if not sic:
        return None
    for name, spec in SECTORS.items():
        if any(lo <= sic <= hi for lo, hi in spec["sic"]):
            return name
    return None


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    for junk in (",", ".", " jr", " sr", " iii", " ii", " iv"):
        s = s.replace(junk, "")
    return " ".join(s.replace("-", " ").split())


class Legislators:
    def __init__(self, legislators: list, membership: dict, committees: list):
        self.names = {c["thomas_id"]: c["name"] for c in committees}
        by_member: dict[str, set] = {}
        chairs: dict[str, set] = {}
        for cid, members in (membership or {}).items():
            parent = cid[:4]                        # Unterausschüsse dem Hauptausschuss zuordnen
            for m in members or []:
                by_member.setdefault(m.get("bioguide", ""), set()).add(parent)
                title = (m.get("title") or "").lower()
                if len(cid) == 4 and ("chair" in title or "ranking" in title):
                    chairs.setdefault(m.get("bioguide", ""), set()).add(cid)
        today = date.today().isoformat()
        self.people = []
        for p in legislators:
            term = p["terms"][-1]
            n = p["name"]
            self.people.append({
                "bioguide": p["id"]["bioguide"],
                "chamber": "senate" if term["type"] == "sen" else "house",
                "state": term.get("state", ""),
                "party": term.get("party", ""),
                "first": _norm(n.get("first", "")), "nick": _norm(n.get("nickname", "")),
                "last": _norm(n.get("last", "")),
                "full": n.get("official_full") or f"{n.get('first', '')} {n.get('last', '')}",
                "committees": sorted(by_member.get(p["id"]["bioguide"], set())),
                "chairs": sorted(chairs.get(p["id"]["bioguide"], set())),
                # Aktuelle Fraktions-/Parteiführung (Rolle ohne Ende oder mit Ende in der Zukunft)
                "leader": any((r.get("end") or "9999") >= today for r in p.get("leadership_roles", [])),
            })

    def match(self, chamber: str, first: str, last: str, state: str = "") -> dict | None:
        lf, ll = _norm(first), _norm(last)
        cands = [p for p in self.people if p["chamber"] == chamber and
                 (p["last"] == ll or ll.endswith(" " + p["last"]) or p["last"].endswith(" " + ll))]
        if state:
            cands = [p for p in cands if p["state"] == state] or cands
        if len(cands) > 1 and lf:
            fn = lf.split()[0]
            narrowed = [p for p in cands if p["first"].startswith(fn) or fn.startswith(p["first"][:3])
                        or (p["nick"] and fn.startswith(p["nick"][:3]))]
            cands = narrowed or cands
        return cands[0] if len(cands) == 1 else None


def load_legislators(con, client: Client) -> Legislators:
    """Lädt die Daten höchstens einmal pro Woche neu und hält sie in der Datenbank vor."""
    cached = kv_get(con, "legislators_json")
    stamp = kv_get(con, "legislators_date", "")
    if cached and stamp and (date.today() - date.fromisoformat(stamp)).days < 7:
        d = json.loads(cached)
        return Legislators(d["l"], d["m"], d["c"])
    try:
        d = {"l": yaml.safe_load(client.get(LEG_URL).text),
             "m": yaml.safe_load(client.get(CM_URL).text),
             "c": yaml.safe_load(client.get(COMMITTEES_URL).text)}
        kv_set(con, "legislators_json", json.dumps(d))
        kv_set(con, "legislators_date", date.today().isoformat())
    except Exception as exc:
        if not cached:
            raise
        log.warning("Abgeordnetendaten nicht aktualisiert, nutze Cache: %s", exc)
        d = json.loads(cached)
    return Legislators(d["l"], d["m"], d["c"])


class Companies:
    """Ticker/CIK -> Name und SIC-Code, mit Cache in der Datenbank."""

    def __init__(self, con, client: Client | None):
        self.con, self.client = con, client
        con.execute("""CREATE TABLE IF NOT EXISTS company (
            cik TEXT PRIMARY KEY, ticker TEXT, name TEXT, sic INTEGER, sic_desc TEXT)""")
        con.execute("CREATE INDEX IF NOT EXISTS ix_company_ticker ON company(ticker)")

    def refresh_tickers(self) -> None:
        if kv_get(self.con, "tickers_date") == date.today().isoformat() or self.client is None:
            return
        try:
            data = self.client.get(TICKERS_URL).json()
        except Exception as exc:
            log.warning("Tickerliste nicht geladen: %s", exc)
            return
        for row in data.values():
            self.con.execute(
                """INSERT INTO company(cik, ticker, name) VALUES (?, ?, ?)
                   ON CONFLICT(cik) DO UPDATE SET ticker=excluded.ticker, name=excluded.name""",
                (str(row["cik_str"]), row["ticker"].upper(), row["title"]))
        kv_set(self.con, "tickers_date", date.today().isoformat())

    def cik_for_ticker(self, ticker: str) -> str | None:
        row = self.con.execute("SELECT cik FROM company WHERE ticker=?", (ticker.upper(),)).fetchone()
        return row["cik"] if row else None

    def sic(self, cik: str | None) -> int | None:
        if not cik:
            return None
        row = self.con.execute("SELECT sic FROM company WHERE cik=?", (cik,)).fetchone()
        if row and row["sic"] is not None:
            return row["sic"] or None
        if self.client is None:
            return None
        try:
            js = self.client.get(SUBMISSIONS_URL.format(cik=cik)).json()
            sic = int(js.get("sic") or 0)
            self.con.execute(
                """INSERT INTO company(cik, name, sic, sic_desc) VALUES (?, ?, ?, ?)
                   ON CONFLICT(cik) DO UPDATE SET sic=excluded.sic, sic_desc=excluded.sic_desc""",
                (cik, js.get("name", ""), sic, js.get("sicDescription", "")))
            return sic or None
        except Exception as exc:
            log.warning("SIC für CIK %s nicht geladen: %s", cik, exc)
            return None

    def sector_for_ticker(self, ticker: str) -> str | None:
        return sector_for_sic(self.sic(self.cik_for_ticker(ticker)))
