"""Einmaliger Rückgriff auf die Handelshistorie der Insider für die Routine-Erkennung.

Quelle: SEC "Insider Transactions Data Sets" (vierteljährliche ZIP-Dateien mit TSV-Tabellen aus
Form 3/4/5). Gespeichert wird nur, in welchen Monaten ein Insider an der Börse gekauft oder
verkauft hat (Code P/S) – das hält die Datenbank klein.

Hinweis: URL-Schema und Spaltennamen folgen der SEC-Dokumentation der Datensätze; falls die SEC
sie ändert, bricht der Rückgriff mit einer klaren Meldung ab, der Live-Betrieb läuft weiter.
"""
from __future__ import annotations

import csv
import io
import logging
import zipfile
from datetime import date, datetime

from .db import kv_set

log = logging.getLogger(__name__)

# Die SEC hat den Speicherort ab 2026 Q2 geändert; alle bekannten Orte werden nacheinander versucht.
URLS = (
    "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
    "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
)


def _ym(s: str) -> str | None:
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s.title() if "-" in s and s[3:6].isalpha() else s, fmt).strftime("%Y-%m")
        except ValueError:
            pass
    return None


def _tsv(z: zipfile.ZipFile, table: str):
    """Findet die Tabelle unabhängig von Ordner und Dateiendung (.tsv, .txt oder keine)."""
    table = table.upper().split(".")[0]
    def stem(n: str) -> str:
        return n.replace("\\", "/").rsplit("/", 1)[-1].upper().split(".")[0]
    member = next((n for n in z.namelist() if stem(n) == table), None)
    if member is None:
        raise KeyError(f"{table} fehlt im Archiv (enthalten: {', '.join(z.namelist()[:12])})")
    with z.open(member) as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t")
        for row in reader:
            yield {k.upper(): v for k, v in row.items() if k}


def load_quarter(con, zip_bytes: bytes) -> int:
    z = zipfile.ZipFile(io.BytesIO(zip_bytes))
    owners: dict[str, list[str]] = {}
    for r in _tsv(z, "REPORTINGOWNER.TSV"):
        owners.setdefault(r["ACCESSION_NUMBER"], []).append(r["RPTOWNERCIK"].lstrip("0"))
    n = 0
    for r in _tsv(z, "NONDERIV_TRANS.TSV"):
        if r.get("TRANS_CODE", "").upper() not in ("P", "S"):
            continue
        ym = _ym(r.get("TRANS_DATE", ""))
        if not ym:
            continue
        for cik in owners.get(r["ACCESSION_NUMBER"], []):
            n += con.execute("INSERT OR IGNORE INTO insider_activity(owner_cik, ym) VALUES (?, ?)",
                             (cik, ym)).rowcount
    con.commit()
    return n


def run(con, client, years: int = 3, today: date | None = None) -> None:
    today = today or date.today()
    cur_q = (today.month - 1) // 3 + 1
    quarters = []
    y, q = today.year, cur_q
    for _ in range(years * 4 + 1):
        q -= 1
        if q == 0:
            y, q = y - 1, 4
        quarters.append((y, q))
    ok = 0
    for y, q in reversed(quarters):
        for url in URLS:
            try:
                n = load_quarter(con, client.get(url.format(y=y, q=q), timeout=300).content)
                log.info("Insider-Historie %sQ%s: %d Monatseinträge (%s)", y, q, n, url.split("/")[2])
                ok += 1
                break
            except Exception as exc:
                log.warning("Insider-Historie %sQ%s über %s nicht geladen: %s", y, q, url.split("/")[2], exc)
    # Vollständig gilt die Historie nur, wenn mindestens 12 Quartale geladen wurden
    if ok >= years * 4:
        kv_set(con, "insider_history_complete", "1")
    kv_set(con, "insider_history_loaded", f"{ok} Quartale bis {today.isoformat()}")
    con.commit()
    log.info("Insider-Historie: %d von %d Quartalen geladen", ok, len(quarters))
    if ok == 0:
        # Lauf ausdrücklich als Fehler markieren, statt grün durchzulaufen
        raise SystemExit("Kein einziges Quartal geladen – siehe Warnungen oben (SEC_USER_AGENT gesetzt?)")
