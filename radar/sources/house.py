"""House Clerk: Periodic Transaction Reports (PTR).

Index: https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{JAHR}FD.zip  (enthält {JAHR}FD.xml)
PDF:   https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{JAHR}/{DocID}.pdf

Elektronisch eingereichte PTRs sind Text-PDFs und werden geparst. Eingescannte Papiermeldungen
(DocID beginnt meist mit 8) enthalten keinen Text; sie werden nur mit Link gemeldet.
"""
from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..http import Client
from .congress_common import clean_ticker, norm_type, parse_amount, us_date

log = logging.getLogger(__name__)

INDEX_URL = "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{year}FD.zip"
PDF_URL = "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{year}/{doc}.pdf"

# Eine Transaktionszeile: [Owner] Asset ... Typ  Trade-Datum  Meldedatum  Betrag
TX_RE = re.compile(r"(?:^|\s)(?P<type>P|S\s*\(partial\)|S|E)\s+(?P<tdate>\d{1,2}/\d{1,2}/\d{4})\s+"
                   r"(?P<ndate>\d{1,2}/\d{1,2}/\d{4})\s*(?P<rest>.*)$")
TICKER_RE = re.compile(r"\((?P<ticker>[A-Z][A-Z0-9.\-]{0,7})\)\s*\[(?P<atype>[A-Z]{2})\]")
STOP_RE = re.compile(r"^(F\s+S\s*:|S\s+O\s*:|D\s*:|C\s*:|L\s*:|\*|Filing ID|I\s+P\s+O|ID Owner|Type Date|\$200\?)")
OWNER_RE = re.compile(r"^(SP|JT|DC)\b\s*")


@dataclass
class HouseFiling:
    doc_id: str
    year: int
    first: str
    last: str
    state_district: str
    filed: str
    url: str
    rows: list[dict] = field(default_factory=list)
    scanned: bool = False
    error: bool = False          # Abruf fehlgeschlagen -> beim nächsten Lauf erneut versuchen

    @property
    def state(self) -> str:
        return self.state_district[:2]

    @property
    def member(self) -> str:
        return f"{self.first} {self.last}".strip()


def parse_index(xml_bytes: bytes, year: int) -> list[HouseFiling]:
    root = ET.fromstring(xml_bytes)
    out = []
    for m in root.iter("Member"):
        if (m.findtext("FilingType") or "").strip() != "P":
            continue
        doc = (m.findtext("DocID") or "").strip()
        if not doc:
            continue
        out.append(HouseFiling(
            doc_id=doc, year=year,
            first=(m.findtext("First") or "").strip(),
            last=(m.findtext("Last") or "").strip(),
            state_district=(m.findtext("StateDst") or "").strip(),
            filed=us_date(m.findtext("FilingDate") or ""),
            url=PDF_URL.format(year=year, doc=doc),
        ))
    return out


def parse_ptr_text(text: str) -> list[dict]:
    """Zerlegt den PDF-Text in Datensätze. Umgebrochene Assetnamen/Beträge stehen in Folgezeilen."""
    records: list[dict] = []
    cur: dict | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = TX_RE.search(line)
        if m:
            cur = {"head": line[:m.start()].strip(), "type": m.group("type"), "tdate": m.group("tdate"),
                   "rest": m.group("rest"), "cont": []}
            records.append(cur)
        elif cur is not None:
            if STOP_RE.match(line):
                cur = None
            else:
                cur["cont"].append(line)
    rows = []
    for i, r in enumerate(records):
        cont = " ".join(r["cont"])
        tm = TICKER_RE.search(r["head"]) or TICKER_RE.search(cont)
        if not tm or tm.group("atype") != "ST":     # nur börsennotierte Aktien
            continue
        owner_m = OWNER_RE.match(r["head"])
        asset = OWNER_RE.sub("", r["head"])
        asset = TICKER_RE.sub("", asset).strip(" -")
        if not asset:
            asset = TICKER_RE.split(cont)[0].strip(" -")
        amount_text = r["rest"] + " " + " ".join(re.findall(r"\$[\d,]+", cont))
        low, high = parse_amount(amount_text)
        rows.append({
            "line": i,
            "owner": owner_m.group(1) if owner_m else "self",
            "ticker": clean_ticker(tm.group("ticker")),
            "asset": asset,
            "tx_type": norm_type(r["type"]),
            "tx_date": us_date(r["tdate"]),
            "amount_low": low,
            "amount_high": high,
        })
    return rows


def pdf_text(pdf_bytes: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def fetch_new(client: Client, is_seen, lookback_days: int = 7, today: date | None = None) -> list[HouseFiling]:
    today = today or date.today()
    since = (today - timedelta(days=lookback_days)).isoformat()
    years = {today.year, (today - timedelta(days=lookback_days)).year}
    filings: list[HouseFiling] = []
    for year in sorted(years):
        try:
            z = zipfile.ZipFile(io.BytesIO(client.get(INDEX_URL.format(year=year)).content))
            name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
            filings += parse_index(z.read(name), year)
        except Exception as exc:
            log.warning("House-Index %s nicht lesbar: %s", year, exc)
    new = [f for f in filings if f.filed >= since and not is_seen(f.doc_id)]
    for f in new:
        try:
            text = pdf_text(client.get(f.url).content)
            if len(text.strip()) < 50:
                f.scanned = True
            else:
                f.rows = parse_ptr_text(text)
        except Exception as exc:
            log.warning("House-PTR %s nicht lesbar: %s", f.doc_id, exc)
            f.error = True
    return new
