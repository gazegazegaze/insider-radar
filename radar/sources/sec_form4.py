"""SEC Form 4: neue Meldungen aus dem EDGAR-Atom-Feed holen und die XML parsen.

Formularcodes (SEC Investor Bulletin zu Forms 3/4/5):
  P = Kauf an der Börse oder von einer anderen Person  -> das einzige echte "Cash-Buy"-Signal
  A = Zuteilung/Award, M = Optionsausübung, G = Schenkung, F = Steuereinbehalt, S = Verkauf
Form 4 ist binnen zwei Geschäftstagen nach dem Trade fällig.
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from ..http import Client

log = logging.getLogger(__name__)

FEED_URL = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb="
            "&owner=include&start={start}&count=100&output=atom")
ATOM = "{http://www.w3.org/2005/Atom}"
ACC_RE = re.compile(r"(\d{10}-\d{2}-\d{6})")


@dataclass
class FeedEntry:
    accession: str
    form: str
    index_url: str
    filed: str


@dataclass
class Form4:
    accession: str
    url: str
    issuer_cik: str = ""
    issuer_name: str = ""
    ticker: str = ""
    owners: list[dict] = field(default_factory=list)
    plan_10b5_1: bool = False
    transactions: list[dict] = field(default_factory=list)

    @property
    def owner(self) -> dict:
        return self.owners[0] if self.owners else {}

    def purchases(self) -> list[dict]:
        return [t for t in self.transactions if t["code"] == "P" and t["acq_disp"] == "A"]


def parse_feed(xml_text: str) -> list[FeedEntry]:
    root = ET.fromstring(xml_text)
    out: dict[str, FeedEntry] = {}
    for e in root.iter(f"{ATOM}entry"):
        title = (e.findtext(f"{ATOM}title") or "").strip()
        form = title.split(" - ", 1)[0].strip()
        link = e.find(f"{ATOM}link")
        href = link.get("href", "") if link is not None else ""
        m = ACC_RE.search(e.findtext(f"{ATOM}id") or "") or ACC_RE.search(href)
        if not m:
            continue
        acc = m.group(1)
        summary = e.findtext(f"{ATOM}summary") or ""
        fm = re.search(r"Filed:</b>\s*(\d{4}-\d{2}-\d{2})|Filed:\s*(\d{4}-\d{2}-\d{2})", summary)
        filed = (fm.group(1) or fm.group(2)) if fm else (e.findtext(f"{ATOM}updated") or "")[:10]
        # Jede Meldung erscheint doppelt (Issuer + Reporting Owner) -> nach Accession deduplizieren
        out.setdefault(acc, FeedEntry(acc, form, href, filed))
    return list(out.values())


_BAD_TICKERS = {"", "N/A", "NA", "NONE", "-", "--", "NULL", "TBD"}


def normalize_ticker(raw: str) -> str:
    """'NASDAQ:SVC' -> 'SVC', 'BRK.B' bleibt, 'N/A'/'NONE' -> ''. Mehrere Ticker: der erste."""
    t = (raw or "").strip().upper()
    if t in _BAD_TICKERS:
        return ""
    if ":" in t:
        t = t.split(":")[-1]
    t = re.split(r"[\s,;/]+", t.strip())[0] if t.strip() else ""
    if t in _BAD_TICKERS or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,7}", t):
        return ""
    return t


def _val(node: ET.Element | None, path: str) -> str:
    if node is None:
        return ""
    el = node.find(path)
    if el is None:
        return ""
    v = el.find("value")
    text = v.text if v is not None else el.text
    return (text or "").strip()


def _num(s: str) -> float | None:
    try:
        return float(s.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _flag(s: str) -> bool:
    return s.strip().lower() in ("1", "true", "y", "yes")


def parse_form4(xml_text: str, accession: str = "", url: str = "") -> Form4:
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    f = Form4(accession=accession, url=url)
    f.issuer_cik = _val(root, "issuer/issuerCik").lstrip("0")
    f.issuer_name = _val(root, "issuer/issuerName")
    f.ticker = normalize_ticker(_val(root, "issuer/issuerTradingSymbol"))
    f.plan_10b5_1 = _flag(_val(root, "aff10b5One"))
    for ro in root.findall("reportingOwner"):
        rel = ro.find("reportingOwnerRelationship")
        f.owners.append({
            "cik": _val(ro, "reportingOwnerId/rptOwnerCik").lstrip("0"),
            "name": _val(ro, "reportingOwnerId/rptOwnerName"),
            "is_director": _flag(_val(rel, "isDirector")),
            "is_officer": _flag(_val(rel, "isOfficer")),
            "is_ten_pct": _flag(_val(rel, "isTenPercentOwner")),
            "title": _val(rel, "officerTitle"),
        })
    for i, tx in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction")):
        shares = _num(_val(tx, "transactionAmounts/transactionShares")) or 0.0
        price = _num(_val(tx, "transactionAmounts/transactionPricePerShare"))
        f.transactions.append({
            "line": i,
            "security": _val(tx, "securityTitle"),
            "date": _val(tx, "transactionDate")[:10],
            "code": _val(tx, "transactionCoding/transactionCode").upper(),
            "acq_disp": _val(tx, "transactionAmounts/transactionAcquiredDisposedCode").upper(),
            "shares": shares,
            "price": price,
            "value": shares * price if price is not None else None,
            "shares_after": _num(_val(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
            "direct": _val(tx, "ownershipNature/directOrIndirectOwnership"),
        })
    return f


def find_xml_url(client: Client, index_url: str) -> str | None:
    base = index_url.rsplit("/", 1)[0] + "/"
    items = client.get(base + "index.json").json().get("directory", {}).get("item", [])
    xmls = [i["name"] for i in items if i.get("name", "").lower().endswith(".xml")]
    return base + xmls[0] if xmls else None


def fetch_new(client: Client, is_seen, max_pages: int = 10
              ) -> tuple[list[FeedEntry], list[tuple[FeedEntry, Form4]]]:
    """Holt Feed-Seiten, bis bereits bekannte Meldungen auftauchen.

    Gibt (alle neuen Feed-Einträge, geparste Form-4-Meldungen) zurück.
    """
    fresh: list[FeedEntry] = []
    taken: set[str] = set()
    for page in range(max_pages):
        xml_text = client.get(FEED_URL.format(start=page * 100)).text
        raw_count = xml_text.count("<entry>")      # Seite = 100 Einträge (jede Meldung erscheint doppelt)
        entries = parse_feed(xml_text)
        if not entries:
            break
        # Während des Abrufs können neue Meldungen die Seiten verschieben -> doppelte überspringen
        new = [e for e in entries if not is_seen(e.accession) and e.accession not in taken]
        taken.update(e.accession for e in new)
        fresh.extend(new)
        if len(new) < len(entries) or raw_count < 100:   # Bekanntes erreicht oder letzte Seite
            break
    results = []
    for e in fresh:
        if e.form != "4":             # 4/A (Korrekturen) überspringen
            continue
        try:
            url = find_xml_url(client, e.index_url)
            if not url:
                continue
            results.append((e, parse_form4(client.get(url).content, e.accession, e.index_url)))
        except Exception as exc:      # einzelne kaputte Meldungen dürfen den Lauf nicht stoppen
            log.warning("Form 4 %s nicht lesbar: %s", e.accession, exc)
    return fresh, results
