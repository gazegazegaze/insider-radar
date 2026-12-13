"""Benachrichtigungen über Apprise (ntfy, E-Mail, Telegram, Discord, Pushover, Signal, ...).

Beispiel-URLs:
  ntfys://ntfy.sh/mein-langes-zufallsthema
  mailtos://benutzer:app-passwort@gmail.com?to=ich@example.de
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import paper
from .scoring import fmt_usd

log = logging.getLogger(__name__)

DISCLAIMER = "Automatisch erzeugt aus öffentlichen Meldungen. Keine Anlageberatung."


def _send(urls: list[str], title: str, body: str, fmt: str = "text") -> bool:
    if not urls:
        log.info("Keine Alert-URLs konfiguriert – Nachricht nur im Log:\n%s\n%s", title, body)
        return False
    import apprise
    ap = apprise.Apprise()
    for u in urls:
        ap.add(u)
    ok = ap.notify(title=title, body=body, body_format=fmt)
    if not ok:
        log.error("Versand fehlgeschlagen: %s", title)
    return bool(ok)


def push_new(con, cfg) -> int:
    rows = con.execute(
        "SELECT * FROM signals WHERE pushed=0 AND score>=? ORDER BY score DESC", (cfg.push_min_score,)).fetchall()
    sent = 0
    for r in rows:
        lines = r["summary"].split("\n")
        if _send(cfg.push_urls, lines[0], "\n".join(lines[1:])):
            sent += 1
        con.execute("UPDATE signals SET pushed=1 WHERE id=?", (r["id"],))
    # Signale unter der Schwelle nie nachträglich pushen
    con.execute("UPDATE signals SET pushed=1 WHERE pushed=0 AND score<?", (cfg.push_min_score,))
    con.commit()
    return sent


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_digest(con, cfg) -> tuple[str, str] | None:
    sig = con.execute(
        "SELECT * FROM signals WHERE digested=0 AND score>=? ORDER BY score DESC, created_at DESC",
        (cfg.digest_min_score,)).fetchall()
    papers = con.execute(
        "SELECT * FROM signals WHERE digested=0 AND kind='congress_paper' ORDER BY created_at").fetchall()
    st = [s for s in paper.stats(con) if s["kind"] == "alle"]
    if not sig and not papers:
        return None
    day = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    h = [f"<h2>Insider-Radar · {day}</h2>",
         f"<p>{len(sig)} Signale mit Score ≥ {cfg.digest_min_score}.</p>"]
    for r in sig:
        lines = [_esc(x) for x in r["summary"].split("\n")]
        link = f'<a href="{_esc(r["url"])}">Originalmeldung</a>'
        h.append(f"<div style='margin:0 0 14px;padding:8px 10px;border-left:4px solid "
                 f"{'#1a7f37' if r['score'] >= cfg.push_min_score else '#9a6700'}'>"
                 f"<b>{lines[0]}</b><br>{'<br>'.join(lines[1:-1])}<br>{link}</div>")
    if papers:
        h.append("<h3>Nicht maschinenlesbare Kongressmeldungen (Scans)</h3><ul>")
        h += [f"<li><a href='{_esc(p['url'])}'>{_esc(p['name'])}</a></li>" for p in papers]
        h.append("</ul>")
    if st:
        h.append("<h3>Paper-Trading bisher (Überrendite vs. SPY)</h3><table cellpadding=4>"
                 "<tr><th>Score</th><th>Horizont</th><th>n</th><th>Ø Überrendite</th><th>Trefferquote</th></tr>")
        for s in st:
            h.append(f"<tr><td>{s['band']}</td><td>{s['horizon']} Tage</td><td>{s['n']}</td>"
                     f"<td>{s['avg_excess']:+.1%}</td><td>{s['hit_rate']:.0%}</td></tr>")
        h.append("</table>")
    h.append(f"<p style='color:#666;font-size:12px'>{DISCLAIMER}</p>")
    return f"Insider-Radar {day}: {len(sig)} Signale", "\n".join(h)


def send_digest(con, cfg) -> bool:
    d = build_digest(con, cfg)
    if d is None:
        log.info("Kein Digest nötig (keine neuen Signale)")
        return False
    ok = _send(cfg.digest_urls, d[0], d[1], fmt="html")
    if ok or not cfg.digest_urls:
        con.execute("UPDATE signals SET digested=1 WHERE digested=0")
        con.commit()
    return ok


def test(cfg) -> None:
    _send(cfg.push_urls, "Insider-Radar Test", "Push funktioniert. " + DISCLAIMER)
    _send(cfg.digest_urls, "Insider-Radar Test", f"<p>E-Mail funktioniert. {fmt_usd(1234567)}</p>", fmt="html")
