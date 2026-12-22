"""Ein Abruf-Durchlauf: neue Meldungen holen, speichern, bewerten, Signale anlegen."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone

from . import scoring
from .db import is_seen, kv_get, kv_set, mark_seen
from .reference import SECTORS, Companies, Legislators, sector_for_sic
from .sources import house, sec_form4, senate

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _save_signal(con, *, sid, kind, ticker, name, score, reasons, summary, size_usd, price, url,
                 late: bool = False) -> bool:
    cur = con.execute(
        """INSERT OR IGNORE INTO signals(id, kind, ticker, name, created_at, score, reasons, summary,
                                         size_usd, insider_price, url, late, pushed)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, kind, ticker, name, _now(), score, json.dumps(reasons, ensure_ascii=False), summary,
         size_usd, price, url, int(late), int(late)))     # Nachzügler lösen keinen Push aus
    if cur.rowcount and ticker and not late:
        con.execute("INSERT OR IGNORE INTO paper(signal_id, ticker) VALUES (?, ?)", (sid, ticker))
    return bool(cur.rowcount)


# ======================================================================= Form 4

def ingest_form4(con, f: sec_form4.Form4, filed: str | None = None) -> None:
    owner = f.owner
    for t in f.transactions:
        if t["code"] in ("P", "S") and t["date"]:
            for o in f.owners:
                con.execute("INSERT OR IGNORE INTO insider_activity(owner_cik, ym) VALUES (?, ?)",
                            (o["cik"], t["date"][:7]))
    for t in f.purchases():
        con.execute(
            """INSERT OR IGNORE INTO insider_tx(accession, line, issuer_cik, issuer_name, ticker, owner_cik,
                   owner_name, owner_title, is_director, is_officer, is_ten_pct, tx_date, filed_date, code,
                   acq_disp, shares, price, value, shares_after, direct, plan_10b5_1, url, security, owner_ciks)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f.accession, t["line"], f.issuer_cik, f.issuer_name, f.ticker,
             owner.get("cik"), owner.get("name"), owner.get("title"),
             int(owner.get("is_director", False)), int(owner.get("is_officer", False)),
             int(owner.get("is_ten_pct", False)),
             t["date"], filed or date.today().isoformat(), t["code"], t["acq_disp"],
             t["shares"], t["price"], t["value"], t["shares_after"], t["direct"],
             int(f.plan_10b5_1), f.url, t["security"], ",".join(o["cik"] for o in f.owners)))


def position_increase(buys: list[dict]) -> float | None:
    last = buys[-1]
    if last["shares_after"] is None:
        return None
    bought = sum(b["shares"] for b in buys if b["direct"] == last["direct"])
    before = last["shares_after"] - bought
    if before <= 0:
        return 1.0          # neue Position
    return bought / before


def ticker_for_cik(con, cik: str) -> str:
    try:
        row = con.execute("SELECT ticker FROM company WHERE cik=? AND ticker IS NOT NULL", (cik,)).fetchone()
    except Exception:          # Tabelle existiert noch nicht
        return ""
    return sec_form4.normalize_ticker(row["ticker"]) if row else ""


def fixup_tickers(con) -> int:
    """Bereinigt Ticker bereits gespeicherter Signale (z. B. 'NASDAQ:SVC', 'N/A')."""
    fixed = 0
    for r in con.execute("SELECT id, kind, ticker, late FROM signals WHERE kind='insider'").fetchall():
        new = sec_form4.normalize_ticker(r["ticker"] or "")
        if not new and r["id"].startswith("form4:"):
            row = con.execute("SELECT issuer_cik FROM insider_tx WHERE accession=? LIMIT 1",
                              (r["id"][6:],)).fetchone()
            new = ticker_for_cik(con, row["issuer_cik"]) if row else ""
        if new != (r["ticker"] or ""):
            con.execute("UPDATE signals SET ticker=? WHERE id=?", (new, r["id"]))
            con.execute("UPDATE insider_tx SET ticker=? WHERE accession=?", (new, r["id"][6:]))
            if r["late"]:
                pass
            elif new:
                con.execute("INSERT OR IGNORE INTO paper(signal_id, ticker) VALUES (?, ?)", (r["id"], new))
                con.execute("UPDATE paper SET ticker=?, status='pending' WHERE signal_id=? AND status!='open'",
                            (new, r["id"]))
            else:
                con.execute("DELETE FROM paper WHERE signal_id=?", (r["id"],))
            log.info("Ticker korrigiert: %s %r -> %r", r["id"], r["ticker"], new)
            fixed += 1
    con.commit()
    return fixed


def assess_form4(con, cfg, f: sec_form4.Form4, filed: str, as_of: str | None = None) -> dict | None:
    """Bewertet eine Meldung. as_of: nur Wissen bis zu diesem Zeitpunkt verwenden (für Neubewertungen)."""
    if not f.ticker:
        f.ticker = ticker_for_cik(con, f.issuer_cik)
    buys = [b for b in f.purchases() if b["value"] and b["date"]]
    if not buys:
        return None
    value = sum(b["value"] for b in buys)
    if value < cfg.form4_min_value_usd:
        return None
    shares = sum(b["shares"] for b in buys)
    avg_price = value / shares if shares else None
    tx_date = min(b["date"] for b in buys)
    owner = f.owner
    routine = scoring.classify_routine(con, owner.get("cik", ""), tx_date,
                                       history_complete=kv_get(con, "insider_history_complete") == "1")
    sc = scoring.score_insider(
        value=value, routine=routine,
        is_officer=owner.get("is_officer", False), is_director=owner.get("is_director", False),
        title=owner.get("title", ""), position_increase=position_increase(buys),
        cluster_buyers=scoring.cluster_buyers(con, f.issuer_cik, tx_date, cfg.cluster_window_days, as_of),
        congress_overlap=scoring.congress_buys(con, f.ticker, tx_date, as_of=as_of), plan_10b5_1=f.plan_10b5_1,
        filing_delay_days=(date.fromisoformat(filed) - date.fromisoformat(tx_date)).days)
    role = owner.get("title") or ("Direktor" if owner.get("is_director") else
                                  "10-%-Eigner" if owner.get("is_ten_pct") else "Insider")
    summary = "\n".join([
        f"Insider-Kauf {f.ticker or '?'} · {f.issuer_name} · Score {sc.score}",
        f"{owner.get('name', '?')} ({role}) kaufte {scoring.de_num(shares)} Aktien à {scoring.de_num(avg_price, 2)} $ "
        f"= {scoring.fmt_usd(value)} am {tx_date}",
        "Gründe: " + scoring.top_reasons(sc.reasons),
        f"Meldung: {f.url}",
    ])
    return {"score": sc.score, "reasons": sc.reasons, "summary": summary, "size_usd": value, "price": avg_price}


def evaluate_form4(con, cfg, f: sec_form4.Form4, filed: str | None = None, late: bool = False) -> dict | None:
    a = assess_form4(con, cfg, f, filed or date.today().isoformat())
    if a is None:
        return None
    _save_signal(con, sid=f"form4:{f.accession}", kind="insider", ticker=f.ticker, name=f.issuer_name,
                 url=f.url, late=late, **a)
    return {"id": f"form4:{f.accession}", "score": a["score"]}


def poll_form4(con, cfg, client) -> int:
    fresh, filings = sec_form4.fetch_new(client, lambda acc: is_seen(con, "form4", acc), cfg.form4_max_pages)
    n = 0
    for e, f in filings:
        ingest_form4(con, f, e.filed)
    for e, f in filings:                      # erst alles speichern, dann bewerten (Cluster im selben Lauf)
        if evaluate_form4(con, cfg, f, e.filed):
            n += 1
    for e in fresh:
        mark_seen(con, "form4", e.accession)
    con.commit()
    log.info("Form 4: %d neue Meldungen, %d Signale", len(fresh), n)
    return n


FIRST_DAY = date(2026, 12, 14)      # erster voller Betriebstag; davor wird nichts nachgeholt


def reconcile_form4(con, cfg, client, days: int = 10, limit: int = 2500, today: date | None = None) -> int:
    """Gleicht mit dem SEC-Tagesverzeichnis ab und holt verpasste Form-4-Meldungen nach.

    Daraus entstehende Signale sind als late=1 markiert: kein Push, kein Paper-Trading, kein Planspiel."""
    today = today or date.today()
    found = signals = 0
    day = max(FIRST_DAY, today - timedelta(days=days))
    while day <= today and found < limit:
        entries = None
        if day.weekday() < 5:
            try:
                entries = sec_form4.daily_index(client, day)
            except Exception as exc:
                log.warning("Abgleich %s: Verzeichnis nicht lesbar: %s", day, exc)
        if entries is not None:
            missing = [e for e in entries if not is_seen(con, "form4", e.accession)][:limit - found]
            got, errors = [], 0
            for e in missing:
                try:
                    got.append((e, sec_form4.fetch_submission(client, e)))
                except Exception as exc:
                    errors += 1
                    log.warning("Abgleich: Form 4 %s nicht lesbar: %s", e.accession, exc)
            for e, f in got:
                ingest_form4(con, f, e.filed)
            new = sum(1 for e, f in got if evaluate_form4(con, cfg, f, e.filed, late=True))
            for e, _ in got:
                mark_seen(con, "form4", e.accession)
            con.commit()
            found += len(missing)
            signals += new
            log.info("Abgleich %s: %d Form 4 laut SEC, %d fehlten (%.0f %%), %d nachgeholt, %d Fehler, %d Signale",
                     day, len(entries), len(missing), 100 * len(missing) / max(1, len(entries)), len(got), errors, new)
        day += timedelta(days=1)
    return signals


SCORE_VERSION = "2"      # 2: Doppelmeldungen, fehlende Historie, nur Stammaktien, Verspätungsabzug


def rescore(con, cfg, client) -> int:
    """Bewertet alte Insider-Signale einmalig nach den aktuellen Regeln neu – mit dem damaligen Wissensstand."""
    if kv_get(con, "score_version", "1") == SCORE_VERSION:
        return 0
    rows = con.execute("SELECT * FROM signals WHERE kind='insider' AND late=0 ORDER BY created_at").fetchall()
    forms, errors = {}, 0
    for r in rows:
        acc = r["id"][6:]
        try:
            f = sec_form4.fetch_submission(client, sec_form4.FeedEntry(acc, "4", r["url"], ""))
        except Exception as exc:
            errors += 1
            log.warning("Neubewertung: %s nicht lesbar: %s", acc, exc)
            continue
        forms[r["id"]] = f
        owners = ",".join(o["cik"] for o in f.owners)
        for t in f.transactions:
            con.execute("UPDATE insider_tx SET security=?, owner_ciks=? WHERE accession=? AND line=?",
                        (t["security"], owners, acc, t["line"]))
    changed = 0
    for r in rows:
        f = forms.get(r["id"])
        if f is None:
            continue
        f.ticker = r["ticker"] or f.ticker
        a = assess_form4(con, cfg, f, r["created_at"][:10], as_of=r["created_at"]) or {
            "score": 0, "reasons": ["keine Stammaktien oder unter der Mindestsumme"], "summary": r["summary"],
            "size_usd": r["size_usd"], "price": r["insider_price"]}
        if a["score"] != r["score"]:
            changed += 1
            log.info("Neubewertung %s %-6s %d -> %d", r["created_at"][:10], r["ticker"], r["score"], a["score"])
        con.execute("UPDATE signals SET score=?, reasons=?, summary=?, size_usd=?, insider_price=? WHERE id=?",
                    (a["score"], json.dumps(a["reasons"], ensure_ascii=False), a["summary"], a["size_usd"],
                     a["price"], r["id"]))
    if not errors:
        kv_set(con, "score_version", SCORE_VERSION)
    con.commit()
    log.info("Neubewertung: %d von %d Signalen geändert, %d Fehler", changed, len(rows), errors)
    return changed


# ======================================================================= Kongress

def ingest_congress(con, chamber: str, report_id: str, member: dict, filed: str, rows: list[dict], url: str):
    for r in rows:
        con.execute(
            """INSERT OR IGNORE INTO congress_tx VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (chamber, report_id, r["line"], member["name"], member.get("bioguide"), member.get("state"),
             member.get("party"), r["owner"], r["ticker"], r["asset"], r["tx_type"], r["tx_date"], filed,
             r["amount_low"], r["amount_high"], url))


def evaluate_congress(con, cfg, companies: Companies, chamber: str, report_id: str, member: dict,
                      filed: str, rows: list[dict], url: str) -> int:
    by_ticker: dict[str, list[dict]] = {}
    for r in rows:
        if r["tx_type"] == "purchase" and r["ticker"]:
            by_ticker.setdefault(r["ticker"], []).append(r)
    n = 0
    for ticker, lots in by_ticker.items():
        low = sum(l["amount_low"] or 0 for l in lots)
        high = None if any(l["amount_high"] is None for l in lots) else sum(l["amount_high"] for l in lots)
        if low < cfg.congress_min_amount_usd:
            continue
        tx_date = min(l["tx_date"] for l in lots if l["tx_date"]) if any(l["tx_date"] for l in lots) else filed
        cik = companies.cik_for_ticker(ticker)
        sector = sector_for_sic(companies.sic(cik))
        committees = set(member.get("committees", []))
        matched = sorted(committees & SECTORS[sector]["committees"]) if sector else []
        names = [short_committee(member.get("committee_names", {}).get(c, c), c) for c in matched]
        chair = bool(set(member.get("chairs", [])) & set(matched))
        delay = (date.fromisoformat(filed) - date.fromisoformat(tx_date)).days if filed and tx_date else None
        who = member.get("bioguide") or member["name"]
        sc = scoring.score_congress(
            amount_low=low, amount_high=high, committee_match=names, leader=member.get("leader", False),
            chair_match=chair, other_members=scoring.congress_buys(con, ticker, tx_date, exclude_member=who),
            insider_overlap=scoring.insider_buys(con, ticker, tx_date), delay_days=delay)
        party = (member.get("party") or "?")[:1]
        label = "Senator" if chamber == "senate" else "Abg."
        owner = {"self": "", "SP": " (Ehepartner)", "JT": " (gemeinsam)", "DC": " (Kind)"}.get(lots[0]["owner"], "")
        summary = "\n".join([
            f"Kongress-Kauf {ticker} · {lots[0]['asset'][:40]} · Score {sc.score}",
            f"{label} {member['name']} ({party}-{member.get('state', '?')}){owner}: "
            f"{scoring.fmt_range(low, high)}, Trade {tx_date}, gemeldet {filed}"
            + (f" ({delay} Tage später)" if delay is not None else ""),
            "Gründe: " + scoring.top_reasons(sc.reasons),
            f"Meldung: {url}",
        ])
        if _save_signal(con, sid=f"{chamber}:{report_id}:{ticker}", kind="congress", ticker=ticker,
                        name=lots[0]["asset"], score=sc.score, reasons=sc.reasons, summary=summary,
                        size_usd=low, price=None, url=url):
            n += 1
    return n


SHORT = {"HSZS": "China-Sonderausschuss", "HLIG": "Geheimdienstausschuss (House)",
         "SLIN": "Geheimdienstausschuss (Senat)", "HSIF": "Energy and Commerce", "SPAG": "Aging"}


def short_committee(name: str, cid: str) -> str:
    if cid in SHORT:
        return SHORT[cid]
    for prefix in ("House Committee on the ", "House Committee on ", "Senate Committee on the ",
                   "Senate Committee on ", "Senate Select Committee on ", "House Select Committee on "):
        if name.startswith(prefix):
            return name[len(prefix):] + (" (House)" if cid.startswith("H") else " (Senat)")
    return name


def _member(leg: Legislators | None, chamber: str, first: str, last: str, state: str = "") -> dict:
    m = leg.match(chamber, first, last, state) if leg else None
    base = {"name": f"{first} {last}".strip(), "state": state}
    if m:
        base.update(bioguide=m["bioguide"], name=m["full"], state=m["state"], party=m["party"],
                    committees=m["committees"], chairs=m["chairs"], leader=m["leader"],
                    committee_names=leg.names)
    return base


def poll_congress(con, cfg, client, leg: Legislators | None, companies: Companies) -> int:
    n = 0
    try:
        for f in house.fetch_new(client, lambda d: is_seen(con, "house", d), cfg.congress_lookback_days):
            if f.error:
                continue
            member = _member(leg, "house", f.first, f.last, f.state)
            if f.scanned:
                _save_signal(con, sid=f"house:{f.doc_id}:scan", kind="congress_paper", ticker="",
                             name=member["name"], score=0, reasons=[], url=f.url, size_usd=None, price=None,
                             summary=f"Papiermeldung (Scan) von {member['name']}, gemeldet {f.filed}: {f.url}")
            else:
                ingest_congress(con, "house", f.doc_id, member, f.filed, f.rows, f.url)
                n += evaluate_congress(con, cfg, companies, "house", f.doc_id, member, f.filed, f.rows, f.url)
            mark_seen(con, "house", f.doc_id)
        con.commit()
    except Exception as exc:
        log.error("House-Abruf fehlgeschlagen: %s", exc)
    try:
        for f in senate.fetch_new(client, lambda r: is_seen(con, "senate", r), cfg.congress_lookback_days):
            if f.error:
                continue
            member = _member(leg, "senate", f.first, f.last)
            if f.paper:
                _save_signal(con, sid=f"senate:{f.report_id}:paper", kind="congress_paper", ticker="",
                             name=member["name"], score=0, reasons=[], url=f.url, size_usd=None, price=None,
                             summary=f"Papiermeldung (Scan) von {member['name']}, gemeldet {f.filed}: {f.url}")
            else:
                ingest_congress(con, "senate", f.report_id, member, f.filed, f.rows, f.url)
                n += evaluate_congress(con, cfg, companies, "senate", f.report_id, member, f.filed, f.rows, f.url)
            mark_seen(con, "senate", f.report_id)
        con.commit()
    except Exception as exc:
        log.error("Senate-Abruf fehlgeschlagen: %s", exc)
    log.info("Kongress: %d Signale", n)
    return n
