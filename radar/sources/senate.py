"""Senate eFD: Periodic Transaction Reports.

Ablauf (wie im Browser):
 1. https://efdsearch.senate.gov/search/home/ laden (CSRF-Cookie)
 2. Nutzungshinweis bestätigen (prohibition_agreement=1)
 3. Suche über /search/report/data/ (JSON), Berichtstyp 11 = Periodic Transaction Report
 4. Jeden elektronischen Bericht /search/view/ptr/<id>/ als HTML-Tabelle lesen
Papiermeldungen (/search/view/paper/...) sind Bilder und werden nur mit Link gemeldet.

Hinweis: Die Seite hat keine offizielle API; das Verfahren kann sich ändern.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from bs4 import BeautifulSoup

from ..http import Client
from .congress_common import clean_ticker, norm_type, parse_amount, us_date

log = logging.getLogger(__name__)

BASE = "https://efdsearch.senate.gov"
LINK_RE = re.compile(r"href=['\"](?P<path>/search/view/(?P<kind>ptr|paper)/(?P<id>[^/'\"]+)/?)['\"]")


@dataclass
class SenateFiling:
    report_id: str
    first: str
    last: str
    filed: str
    url: str
    paper: bool = False
    rows: list[dict] = field(default_factory=list)
    error: bool = False

    @property
    def member(self) -> str:
        return f"{self.first} {self.last}".strip()


def _csrf(client: Client) -> str:
    return client.session.cookies.get("csrftoken") or client.session.cookies.get("csrf") or ""


def open_session(client: Client) -> None:
    r = client.get(f"{BASE}/search/home/")
    soup = BeautifulSoup(r.text, "html.parser")
    token_el = soup.find("input", {"name": "csrfmiddlewaretoken"})
    token = token_el["value"] if token_el else _csrf(client)
    client.post(f"{BASE}/search/home/",
                data={"prohibition_agreement": "1", "csrfmiddlewaretoken": token},
                headers={"Referer": f"{BASE}/search/home/"})


def parse_search_rows(data: list) -> list[SenateFiling]:
    out = []
    for row in data:
        if len(row) < 5:
            continue
        first, last, _office, link_html, filed = row[:5]
        m = LINK_RE.search(link_html or "")
        if not m:
            continue
        out.append(SenateFiling(
            report_id=m.group("id"),
            first=BeautifulSoup(first or "", "html.parser").get_text(" ", strip=True),
            last=BeautifulSoup(last or "", "html.parser").get_text(" ", strip=True),
            filed=us_date(filed),
            url=BASE + m.group("path"),
            paper=m.group("kind") == "paper",
        ))
    return out


def search(client: Client, since: date, until: date) -> list[SenateFiling]:
    filings, start = [], 0
    while True:
        payload = {
            "start": str(start), "length": "100", "report_types": "[11]", "filer_types": "[]",
            "submitted_start_date": since.strftime("%m/%d/%Y 00:00:00"),
            "submitted_end_date": until.strftime("%m/%d/%Y 23:59:59"),
            "candidate_state": "", "senator_state": "", "office_id": "",
            "first_name": "", "last_name": "",
            "csrfmiddlewaretoken": _csrf(client),
        }
        r = client.post(f"{BASE}/search/report/data/", data=payload,
                        headers={"Referer": f"{BASE}/search/", "X-CSRFToken": _csrf(client)})
        js = r.json()
        batch = parse_search_rows(js.get("data", []))
        filings += batch
        start += 100
        if start >= int(js.get("recordsFiltered", 0) or 0) or not batch:
            break
    return filings


def parse_ptr_html(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if table is None:
        return []
    headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]

    def col(name: str) -> int | None:
        return next((i for i, h in enumerate(headers) if name in h), None)

    ix = {k: col(k) for k in ("transaction date", "owner", "ticker", "asset name", "asset type", "type", "amount")}
    # "type" kommt auch in "asset type" vor -> exakte Spalte suchen
    ix["type"] = next((i for i, h in enumerate(headers) if h == "type"), ix["type"])
    rows = []
    for i, tr in enumerate(table.find("tbody").find_all("tr") if table.find("tbody") else []):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        get = lambda k: cells[ix[k]] if ix.get(k) is not None and ix[k] < len(cells) else ""
        if "stock" not in get("asset type").lower():
            continue
        low, high = parse_amount(get("amount"))
        owner = get("owner").lower()
        rows.append({
            "line": i,
            "owner": {"self": "self", "spouse": "SP", "joint": "JT", "child": "DC", "dependent": "DC"}.get(owner, owner),
            "ticker": clean_ticker(get("ticker")),
            "asset": get("asset name"),
            "tx_type": norm_type(get("type")),
            "tx_date": us_date(get("transaction date")),
            "amount_low": low,
            "amount_high": high,
        })
    return rows


def fetch_new(client: Client, is_seen, lookback_days: int = 7, today: date | None = None) -> list[SenateFiling]:
    today = today or date.today()
    open_session(client)
    filings = search(client, today - timedelta(days=lookback_days), today)
    new = [f for f in filings if not is_seen(f.report_id)]
    for f in new:
        if f.paper:
            continue
        try:
            f.rows = parse_ptr_html(client.get(f.url, headers={"Referer": f"{BASE}/search/"}).text)
        except Exception as exc:
            log.warning("Senate-PTR %s nicht lesbar: %s", f.report_id, exc)
            f.error = True
    return new
