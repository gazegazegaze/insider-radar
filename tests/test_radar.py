import io
import json
import sqlite3
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from radar import backfill, config, dashboard, db, notify, paper, pipeline, scoring
from radar.reference import Companies, Legislators, sector_for_sic
from radar.sources import house, sec_form4, senate
from radar.sources.congress_common import parse_amount

FX = Path(__file__).parent / "fixtures"
REF = Path(__file__).parent / "fixtures" / "ref"


# ------------------------------------------------------------------ Hilfen

class FakeResp:
    def __init__(self, body, status=200):
        self._b = body if isinstance(body, bytes) else body.encode()
        self.status_code = status

    @property
    def text(self): return self._b.decode()
    @property
    def content(self): return self._b
    def json(self): return json.loads(self._b)
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self): self.cookies = {"csrftoken": "tok"}


class FakeClient:
    """Bildet URL-Präfixe auf Antworten ab; protokolliert Aufrufe."""
    def __init__(self, routes): self.routes, self.calls, self.session = routes, [], FakeSession()

    def _find(self, url):
        self.calls.append(url)
        for prefix, body in self.routes.items():
            if url.startswith(prefix):
                return FakeResp(body() if callable(body) else body)
        raise RuntimeError(f"unerwartete URL {url}")

    def get(self, url, **kw): return self._find(url)
    def post(self, url, **kw): return self._find(url)


@pytest.fixture
def con(tmp_path):
    return db.connect(tmp_path / "t.db")


@pytest.fixture
def cfg(tmp_path):
    c = config.Config()
    c.db_path, c.site_dir = tmp_path / "t.db", tmp_path / "site"
    return c


def legislators():
    return Legislators(yaml.safe_load((REF / "legislators-current.yaml").read_text()),
                       yaml.safe_load((REF / "committee-membership-current.yaml").read_text()),
                       yaml.safe_load((REF / "committees-current.yaml").read_text()))


def idx_json(xml_name):
    return json.dumps({"directory": {"item": [{"name": "0001-index.htm"}, {"name": xml_name}]}})


SEC_ROUTES = {
    "https://www.sec.gov/cgi-bin/browse-edgar": (FX / "feed.xml").read_text(),
    "https://www.sec.gov/Archives/edgar/data/1045810/000123456726000001/index.json": idx_json("form4.xml"),
    "https://www.sec.gov/Archives/edgar/data/1045810/000123456726000001/form4.xml": (FX / "form4_buy.xml").read_text(),
    "https://www.sec.gov/Archives/edgar/data/1045810/000765432126000002/index.json": idx_json("doc4.xml"),
    "https://www.sec.gov/Archives/edgar/data/1045810/000765432126000002/doc4.xml": (FX / "form4_buy2.xml").read_text(),
    "https://www.sec.gov/Archives/edgar/data/1045810/000555555526000003/index.json": idx_json("x.xml"),
    "https://www.sec.gov/Archives/edgar/data/1045810/000555555526000003/x.xml": (FX / "form4_grant.xml").read_text(),
}


# ------------------------------------------------------------------ Parser

def test_feed_dedup_and_forms():
    entries = sec_form4.parse_feed((FX / "feed.xml").read_text())
    assert [e.accession for e in entries] == ["0001234567-26-000001", "0007654321-26-000002",
                                             "0005555555-26-000003", "0000999999-26-000004"]
    assert entries[0].filed == "2026-12-09" and entries[3].form == "4/A"


def test_form4_parse_only_code_p():
    f = sec_form4.parse_form4((FX / "form4_buy.xml").read_text(), "acc")
    assert f.ticker == "EXSC" and f.issuer_cik == "1045810"
    assert f.owner["is_officer"] and f.owner["title"] == "Chief Financial Officer"
    buys = f.purchases()
    assert len(buys) == 2                      # der Award (Code A) zählt nicht
    assert sum(b["value"] for b in buys) == pytest.approx(5000 * 120 + 3000 * 121.5)
    assert pipeline.position_increase(buys) == pytest.approx(8000 / 10000)


def test_form4_grant_is_noise():
    f = sec_form4.parse_form4((FX / "form4_grant.xml").read_text())
    assert f.purchases() == []


def test_amounts():
    assert parse_amount("$1,001 - $15,000") == (1001, 15000)
    assert parse_amount("Over $50,000,000") == (50000001, None)
    assert parse_amount("--") == (None, None)


def test_house_index_and_ptr():
    filings = house.parse_index((FX / "house_index.xml").read_bytes(), 2026)
    assert [f.doc_id for f in filings] == ["20033001", "8221001", "20030000"]   # nur FilingType P
    assert filings[0].state == "CA" and filings[0].filed == "2026-12-08"
    rows = house.parse_ptr_text((FX / "house_ptr.txt").read_text())
    assert [(r["ticker"], r["tx_type"], r["owner"]) for r in rows] == [
        ("EXSC", "purchase", "JT"), ("AAPL", "sale", "self"), ("LMT", "purchase", "SP")]
    assert rows[0]["amount_low"] == 50001 and rows[0]["amount_high"] == 100000


def test_house_pdf_roundtrip(tmp_path):
    reportlab = pytest.importorskip("reportlab")
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 800
    for line in (FX / "house_ptr.txt").read_text().splitlines():
        c.drawString(20, y, line.replace("•", "-"))
        y -= 14
    c.save()
    rows = house.parse_ptr_text(house.pdf_text(buf.getvalue()))
    assert [r["ticker"] for r in rows] == ["EXSC", "AAPL", "LMT"]


def test_senate_parsers():
    filings = senate.parse_search_rows(json.loads((FX / "senate_search.json").read_text())["data"])
    assert filings[0].report_id == "aaaa-bbbb-1111" and not filings[0].paper
    assert filings[1].paper and filings[0].filed == "2026-12-08"
    rows = senate.parse_ptr_html((FX / "senate_ptr.html").read_text())
    assert [(r["ticker"], r["tx_type"], r["owner"]) for r in rows] == [("EXSC", "purchase", "self"),
                                                                       ("XOM", "sale", "JT")]
    assert rows[0]["amount_low"] == 250001


# ------------------------------------------------------------------ Stammdaten

def test_legislator_matching():
    leg = legislators()
    assert leg.match("senate", "Tommy", "Tuberville")["state"] == "AL"
    assert leg.match("house", "Michael T.", "McCaul", "TX")["bioguide"]
    assert "HSAS" in leg.match("house", "Ro", "Khanna", "CA")["committees"]
    assert leg.match("house", "Nobody", "Fictional", "ZZ") is None


def test_sectors():
    assert sector_for_sic(3674) == "Tech & Telekom"
    assert sector_for_sic(3812) == "Rüstung"
    assert sector_for_sic(2834) == "Gesundheit"
    assert sector_for_sic(5812) is None


# ------------------------------------------------------------------ Routine-Logik

def test_routine_classification(con):
    for ym in ("2025-12", "2024-12", "2023-12"):
        con.execute("INSERT INTO insider_activity VALUES ('1', ?)", (ym,))
    con.execute("INSERT INTO insider_activity VALUES ('2', '2025-03')")
    assert scoring.classify_routine(con, "1", "2026-12-07", False) == "routine"
    assert scoring.classify_routine(con, "2", "2026-12-07", False) == "opportunistic"
    assert scoring.classify_routine(con, "3", "2026-12-07", False) == "unknown"
    assert scoring.classify_routine(con, "3", "2026-12-07", True) == "unknown"     # keine Historie = kein Urteil


def test_score_bounds():
    hi = scoring.score_insider(value=6e6, routine="opportunistic", is_officer=True, is_director=False, title="CEO",
                               position_increase=2.0, cluster_buyers=4, congress_overlap=1, plan_10b5_1=False)
    lo = scoring.score_insider(value=3e5, routine="routine", is_officer=False, is_director=False, title="",
                               position_increase=0.01, cluster_buyers=1, congress_overlap=0, plan_10b5_1=True)
    assert hi.score == 100 and lo.score == 0
    base = dict(value=2e6, routine="opportunistic", is_officer=True, is_director=False, title="CEO",
                position_increase=0.6, cluster_buyers=1, congress_overlap=0, plan_10b5_1=False)
    fresh, late = scoring.score_insider(**base, filing_delay_days=2), scoring.score_insider(**base, filing_delay_days=228)
    assert fresh.score - late.score == 20 and any("verspätet" in r for r in late.reasons)


def test_backfill_quarter(con):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("REPORTINGOWNER.tsv", "ACCESSION_NUMBER\tRPTOWNERCIK\tRPTOWNERNAME\n"
                                         "A1\t0000000042\tX\nA2\t0000000043\tY\n")
        z.writestr("NONDERIV_TRANS.tsv", "ACCESSION_NUMBER\tNONDERIV_TRANS_SK\tTRANS_DATE\tTRANS_CODE\n"
                                         "A1\t1\t15-JAN-2024\tP\nA1\t2\t20-FEB-2024\tA\nA2\t3\t2024-03-05\tS\n")
    assert backfill.load_quarter(con, buf.getvalue()) == 2
    assert {tuple(r) for r in con.execute("SELECT * FROM insider_activity")} == {("42", "2024-01"), ("43", "2024-03")}


# ------------------------------------------------------------------ End-to-End

def test_full_poll(con, cfg, monkeypatch):
    # Kongress: Abgeordnete + Ticker-/Branchendaten
    companies = Companies(con, None)
    con.execute("INSERT INTO company VALUES ('1045810', 'EXSC', 'Example Semi', 3674, 'Semiconductors')")
    con.execute("INSERT INTO company VALUES ('936468', 'LMT', 'Lockheed', 3760, 'Guided Missiles')")
    leg = legislators()

    client = FakeClient(SEC_ROUTES)
    n = pipeline.poll_form4(con, cfg, client)
    assert n == 2                                         # zwei echte Käufe, der Award ist Rauschen
    s1 = con.execute("SELECT * FROM signals WHERE id='form4:0001234567-26-000001'").fetchone()
    assert "Cluster: 2 Insider" in s1["reasons"]
    assert "Chief Financial Officer" in s1["summary"]
    assert db.is_seen(con, "form4", "0000999999-26-000004")   # 4/A gesehen, aber nicht ausgewertet

    # zweiter Lauf: nichts Neues, keine Doppel-Signale
    assert pipeline.poll_form4(con, cfg, FakeClient(SEC_ROUTES)) == 0

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("2026FD.xml", (FX / "house_index.xml").read_text())
    senate_routes = {
        "https://efdsearch.senate.gov/search/home/": '<input name="csrfmiddlewaretoken" value="t">',
        "https://efdsearch.senate.gov/search/report/data/": (FX / "senate_search.json").read_text(),
        "https://efdsearch.senate.gov/search/view/ptr/aaaa-bbbb-1111/": (FX / "senate_ptr.html").read_text(),
    }
    routes = {"https://disclosures-clerk.house.gov/public_disc/financial-pdfs/": zbuf.getvalue(),
              "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20033001.pdf": b"pdf",
              "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/8221001.pdf": b"scan",
              **senate_routes}
    texts = {b"pdf": (FX / "house_ptr.txt").read_text(), b"scan": ""}
    monkeypatch.setattr(house, "pdf_text", lambda b: texts[b])
    real_fetch = house.fetch_new
    monkeypatch.setattr(house, "fetch_new", lambda cl, seen, lb: real_fetch(cl, seen, lb, today=date(2026, 12, 10)))
    real_sfetch = senate.fetch_new
    monkeypatch.setattr(senate, "fetch_new", lambda cl, seen, lb: real_sfetch(cl, seen, lb, today=date(2026, 12, 10)))

    n = pipeline.poll_congress(con, cfg, FakeClient(routes), leg, companies)
    assert n == 3                                         # Khanna: EXSC + LMT, Tuberville: EXSC
    khanna_lmt = con.execute("SELECT * FROM signals WHERE id='house:20033001:LMT'").fetchone()
    assert "Armed Services" in khanna_lmt["reasons"]      # Rüstungsaktie + Streitkräfte-Ausschuss
    exsc_sen = con.execute("SELECT * FROM signals WHERE id='senate:aaaa-bbbb-1111:EXSC'").fetchone()
    assert "Insider-Kauf (Form 4)" in exsc_sen["reasons"] # Überschneidung mit den Form-4-Käufen
    assert "2 Abgeordnete" in exsc_sen["reasons"]         # Khanna kaufte EXSC ebenfalls
    kinds = {r[0] for r in con.execute("SELECT kind FROM signals")}
    assert "congress_paper" in kinds                      # McCaul-Scan + Whitehouse-Papier als Hinweis
    assert db.is_seen(con, "house", "8221001") and not db.is_seen(con, "house", "20030000")  # alt

    # Push: nur Score >= Schwelle, nie doppelt
    cfg.push_min_score = 60
    sent = []
    monkeypatch.setattr(notify, "_send", lambda urls, t, b, fmt="text": sent.append(t) or True)
    notify.push_new(con, cfg)
    first = len(sent)
    notify.push_new(con, cfg)
    assert first >= 1 and len(sent) == first
    scores = [r[0] for r in con.execute("SELECT score FROM signals WHERE kind!='congress_paper'")]
    assert first == sum(s >= 60 for s in scores)

    # Digest + Dashboard
    subj, html = notify.build_digest(con, cfg)
    assert "Signale" in subj and "EXSC" in html and "Scans" in html
    out = dashboard.build(con, cfg)
    assert "EXSC" in out.read_text()


def test_paper_trading(con, monkeypatch):
    con.execute("""INSERT INTO signals(id, kind, ticker, name, created_at, score, reasons, summary)
                   VALUES ('s1', 'insider', 'EXSC', 'x', '2026-11-02T22:00:00Z', 85, '[]', 'a\nb')""")
    con.execute("INSERT INTO paper(signal_id, ticker) VALUES ('s1', 'EXSC')")
    days = [(date(2026, 11, 2) + timedelta(days=i)).isoformat() for i in range(0, 40)]
    stock = [(d, 100 + i) for i, d in enumerate(days)]          # +1 $/Tag
    bench = [(d, 500.0) for d in days]                          # flach
    monkeypatch.setattr(paper, "history", lambda c, t, s: bench if t == "SPY" else stock)
    paper.update(con, None, "SPY", (5, 20, 60))
    p = con.execute("SELECT * FROM paper").fetchone()
    assert p["entry_date"] == "2026-11-03" and p["entry_price"] == 101   # erster Tag NACH dem Signal
    marks = {r["horizon"]: r for r in con.execute("SELECT * FROM paper_marks")}
    assert set(marks) == {5, 20} and marks[5]["ret"] == pytest.approx(106 / 101 - 1)
    assert marks[5]["excess"] == pytest.approx(marks[5]["ret"])
    st = paper.stats(con)
    assert any(s["kind"] == "alle" and s["band"] == "80–100" and s["horizon"] == 20 for s in st)


def test_feed_paging_continues_on_full_pages():
    def page(start):
        items = "".join(
            f"<entry><title>4/A - X (1) (Issuer)</title><link href='https://www.sec.gov/Archives/edgar/data/1/"
            f"{start+i:018d}/a-index.htm'/><id>urn:tag:sec.gov,2008:accession-number="
            f"{start + i // 2:010d}-26-{start + i // 2:06d}</id></entry>" for i in range(100))
        return f"<feed xmlns='http://www.w3.org/2005/Atom'>{items}</feed>"
    pages = iter([page(0), page(1000), "<feed xmlns='http://www.w3.org/2005/Atom'></feed>"])
    client = FakeClient({"https://www.sec.gov/cgi-bin/browse-edgar": lambda: next(pages)})
    fresh, _ = sec_form4.fetch_new(client, lambda a: False, max_pages=5)
    assert len(fresh) == 100 and len([c for c in client.calls if "browse-edgar" in c]) == 3


def test_backfill_without_extension(con):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("2026q3/REPORTINGOWNER", "ACCESSION_NUMBER\tRPTOWNERCIK\nA1\t0000000007\n")
        z.writestr("2026q3/NONDERIV_TRANS.txt", "ACCESSION_NUMBER\tTRANS_DATE\tTRANS_CODE\nA1\t03-SEP-2026\tP\n")
        z.writestr("form345_metadata.json", "{}")
    assert backfill.load_quarter(con, buf.getvalue()) == 1


def test_normalize_ticker():
    n = sec_form4.normalize_ticker
    assert n("NASDAQ:SVC") == "SVC" and n("brk.b") == "BRK.B" and n("N/A") == "" and n("NONE") == ""
    assert n("ABC, DEF") == "ABC" and n("") == ""


def test_planspiel(con, monkeypatch):
    from radar import planspiel, prices
    # Signal 1: Mo 15.12. 22:00 UTC (nach Börsenschluss) -> Kauf Di 16.12. zur Eröffnung
    # Signal 2: Di 16.12. 12:00 UTC (vor 9:30 ET)         -> Kauf Di 16.12. zur Eröffnung (gleicher Tag)
    # Signal 3: gleicher Ticker/Tag wie 1 -> kein zweiter Kauf
    for sid, t, score, ts in [("a", "AAA", 85, "2026-12-15T22:00:00Z"), ("b", "BBB", 72, "2026-12-16T12:00:00Z"),
                              ("c", "AAA", 60, "2026-12-15T23:00:00Z"), ("d", "CCC", 40, "2026-12-15T23:00:00Z"),
                              ("e", "DDD", 55, "2026-12-17T16:00:00Z")]:
        con.execute("INSERT INTO signals(id, kind, ticker, name, created_at, score, reasons, summary) "
                    "VALUES (?, 'insider', ?, ?, ?, ?, '[]', 'x')", (sid, t, t, ts, score))
    bars = lambda o16, o17: [{"d": "2026-12-15", "o": 9, "c": 9}, {"d": "2026-12-16", "o": o16, "c": o16},
                             {"d": "2026-12-17", "o": o17, "c": o17}]
    fake = {"AAA": {"bars": bars(10, 11), "last": 12.0, "last_time": ""},
            "BBB": {"bars": bars(20, 20), "last": 18.0, "last_time": ""},
            "DDD": {"bars": bars(5, 5)[:2], "last": 5.0, "last_time": ""},
            "SPY": {"bars": bars(500, 505), "last": 510.0, "last_time": "t"},
            "EURUSD=X": {"bars": bars(1.10, 1.10), "last": 1.10, "last_time": ""}}
    monkeypatch.setattr(prices, "data", lambda t: fake.get(t))
    r = planspiel.compute(con)
    books = {b["threshold"]: b for b in r["books"]}
    assert books[80]["n"] == 1 and books[70]["n"] == 2 and books[50]["n"] == 2   # AAA nur einmal, DDD wartet
    assert books[80]["pl"] == pytest.approx(200.0)                             # 10 -> 12 $ = +20 %
    assert books[70]["pl"] == pytest.approx(200.0 - 100.0)                     # BBB 20 -> 18 $ = −10 %
    assert books[80]["spy_pl"] == pytest.approx(1000 * (510 / 500 - 1))
    assert r["waiting"] == ["DDD"]
    assert planspiel.load(con)["books"][0]["threshold"] == 80

    # Verspätete Meldung: Trade im Mai, Signal im Dezember -> wird nicht gekauft
    con.execute("INSERT INTO signals(id, kind, ticker, name, created_at, score, reasons, summary) "
                "VALUES ('form4:OLD', 'insider', 'BBB', 'x', '2026-12-15T22:00:00Z', 90, '[]', 'x')")
    con.execute("INSERT INTO insider_tx(accession, line, ticker, tx_date, code) VALUES ('OLD', 0, 'BBB', '2026-05-04', 'P')")
    r = planspiel.compute(con, max_trade_age_days=7)
    assert [o["ticker"] for o in r["too_old"]] == ["BBB"] and r["too_old"][0]["age_days"] == 225
    assert {b["threshold"]: b["n"] for b in r["books"]}[80] == 1                 # nur AAA, nicht der Nachzügler
    r = planspiel.compute(con, max_trade_age_days=None)
    assert {b["threshold"]: b["n"] for b in r["books"]}[80] == 2                 # ohne Filter mit Nachzügler


def test_feed_paging_survives_pair_split_across_pages():
    """Issuer- und Owner-Eintrag derselben Meldung liegen auf zwei Seiten -> trotzdem weiterblättern."""
    seq = [999999] + [i for i in range(300) for _ in (0, 1)]

    class C:
        def get(self, url, **kw):
            start = int(url.split("start=")[1].split("&")[0])
            items = "".join(f"<entry><title>4/A - X</title><link href='https://www.sec.gov/a/b/c-index.htm'/>"
                            f"<id>accession-number={i:010d}-26-{i:06d}</id></entry>" for i in seq[start:start + 100])
            return FakeResp(f"<feed xmlns='http://www.w3.org/2005/Atom'>{items}</feed>")
    fresh, _ = sec_form4.fetch_new(C(), lambda a: False, max_pages=10)
    assert len(fresh) == 301


def test_is_common():
    c = sec_form4.is_common
    assert c("Common Stock") and c("Class A Ordinary Shares") and c("Common Shares of Beneficial Interest") and c("")
    assert c("Common Stock (including preferred stock purchase rights)") and c("American Depositary Shares")
    assert not c("Variable Rate MuniFund Term Preferred Shares") and not c("Series A Preferred, convertible into Common")
    assert not c("Warrants to purchase Common Stock") and not c("6.5% Senior Notes due 2030")


def _tx(con, acc, cik, shares, after, security="Common Stock", seen="2026-12-16 22:35:10", owners=None):
    con.execute("INSERT INTO insider_tx(accession, line, issuer_cik, ticker, owner_cik, owner_ciks, tx_date, code, "
                "shares, price, shares_after, security) VALUES (?,0,'9','T',?,?,'2026-12-15','P',?,10,?,?)",
                (acc, cik, owners or cik, shares, after, security))
    con.execute("INSERT INTO seen VALUES ('form4', ?, ?)", (acc, seen))


def test_cluster_counts_independent_buyers(con):
    n = lambda **k: scoring.cluster_buyers(con, "9", "2026-12-15", **k)
    _tx(con, "A", "1", 500, 9000)
    _tx(con, "B", "2", 500, 9000)                              # Fonds + Manager melden denselben Kauf
    assert n() == 1
    _tx(con, "C", "3", 500, 700)                               # gleiche Stückzahl, anderer Bestand = echter Zweiter
    assert n() == 2
    _tx(con, "D", "4", 80, 80, security="Series B Preferred Stock")
    assert n() == 2
    _tx(con, "E", "5", 60, 60, seen="2026-12-18 10:00:00")     # erst später bekannt
    assert n() == 3 and n(as_of="2026-12-16T22:34:55Z") == 2
    _tx(con, "F", "6", 70, 70, owners="6,3")                   # gemeinsame Meldung mit Insider 3
    assert n() == 3


IDX = """Form Type   Company Name                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------
4           EXAMPLE SEMICONDUCTOR CORP     1045810     20261216    edgar/data/1045810/0001234567-26-000001.txt
4           DOE JANE                       1234567     20261216    edgar/data/1234567/0001234567-26-000001.txt
4           ROE RICHARD                    7654321     2026-12-16  edgar/data/7654321/0007654321-26-000002.txt
4/A         SOMETHING ELSE INC             999999      20261216    edgar/data/999999/0000999999-26-000004.txt
424B2       BANK 4 INC                     777         20261216    edgar/data/777/0000000777-26-000004.txt
"""


def _recon_client():
    wrap = lambda n: "<SEC-DOCUMENT>\n<XML>\n" + (FX / n).read_text() + "\n</XML>"
    base = "https://www.sec.gov/Archives/edgar/"
    return FakeClient({base + "daily-index/2026/QTR4/index.json":
                       json.dumps({"directory": {"item": [{"name": "form.20261216.idx"}]}}),
                       base + "daily-index/2026/QTR4/form.20261216.idx": IDX,
                       base + "data/1045810/000123456726000001/": wrap("form4_buy.xml"),
                       base + "data/7654321/000765432126000002/": wrap("form4_buy2.xml")})


def test_reconcile_marks_late(con, cfg):
    assert [(e.accession, e.filed) for e in sec_form4.parse_daily_index(IDX)] == [
        ("0001234567-26-000001", "2026-12-16"), ("0007654321-26-000002", "2026-12-16")]
    db.mark_seen(con, "form4", "0007654321-26-000002")
    assert pipeline.reconcile_form4(con, cfg, _recon_client(), today=date(2026, 12, 17)) == 1
    s = con.execute("SELECT * FROM signals").fetchall()
    assert len(s) == 1 and s[0]["late"] == 1 and s[0]["pushed"] == 1
    assert con.execute("SELECT COUNT(*) FROM paper").fetchone()[0] == 0
    assert pipeline.reconcile_form4(con, cfg, _recon_client(), today=date(2026, 12, 17)) == 0


def test_rescore_uses_knowledge_of_the_time(con, cfg):
    f = sec_form4.parse_form4((FX / "form4_buy.xml").read_text(), "0001234567-26-000001")
    pipeline.ingest_form4(con, f, "2026-12-09")
    con.execute("UPDATE insider_tx SET security=NULL, owner_ciks=NULL")     # Zustand der alten Datenbank
    con.execute("INSERT INTO seen VALUES ('form4', '0001234567-26-000001', '2026-12-09 20:00:05')")
    url = "https://www.sec.gov/Archives/edgar/data/1045810/000123456726000001/0001234567-26-000001-index.htm"
    con.execute("INSERT INTO signals(id, kind, ticker, name, created_at, score, reasons, summary, url, pushed) VALUES "
                "('form4:0001234567-26-000001', 'insider', 'EXSC', 'x', '2026-12-09T20:00:00Z', 99, '[]', 'x', ?, 1)", (url,))
    _tx(con, "Z", "77", 5, 5, seen="2026-12-12 00:00:00")
    con.execute("UPDATE insider_tx SET issuer_cik='1045810', tx_date='2026-12-08' WHERE accession='Z'")
    assert pipeline.rescore(con, cfg, _recon_client()) == 1
    r = con.execute("SELECT * FROM signals").fetchone()
    assert "Cluster" not in r["reasons"] and "keine Handelshistorie" in r["reasons"] and r["pushed"] == 1
    assert r["score"] == 20 + 8 + 5 + 15                       # 964.500 $, keine Historie, CFO, +80 %
    assert pipeline.rescore(con, cfg, None) == 0               # nur einmal
