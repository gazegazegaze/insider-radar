"""Erzeugt site/index.html: eine statische Seite mit eingebetteten Daten (kein Server nötig)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import paper, planspiel
from .db import kv_get

TEMPLATE = r"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Insider-Radar</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1b1f24;--muted:#5b6470;--line:#e3e6ea;--accent:#2457c5;
--good:#1a7f37;--warn:#9a6700;--low:#6e7781;--pos:#1a7f37;--neg:#c62828}
@media (prefers-color-scheme:dark){:root{--bg:#0f1216;--card:#171b21;--ink:#e6e9ee;--muted:#9aa4b1;
--line:#2a3038;--accent:#7aa2ff;--good:#3fb950;--warn:#d29922;--low:#8b949e;--pos:#3fb950;--neg:#f47067}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
background:var(--bg);color:var(--ink)}
header{padding:20px 24px 8px}h1{margin:0;font-size:22px}header p{margin:4px 0 0;color:var(--muted)}
main{padding:8px 24px 40px;max-width:1300px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:12px 0 20px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile .v{font-size:24px;font-weight:650;font-variant-numeric:tabular-nums}.tile .l{color:var(--muted);font-size:12px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:18px}
h2{font-size:16px;margin:0 0 10px}
.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:10px}
.filters label{color:var(--muted);font-size:12px;display:flex;gap:6px;align-items:center}
select,input{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:5px 8px}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600;cursor:pointer;user-select:none;white-space:nowrap}
td.num,th.num{text-align:right;white-space:nowrap}td.d{white-space:nowrap}
.badge{display:inline-block;min-width:34px;text-align:center;border-radius:6px;padding:1px 6px;font-weight:650;color:#fff}
.b-hi{background:var(--good)}.b-mid{background:var(--warn)}.b-lo{background:var(--low)}
.why{color:var(--muted);font-size:12px}a{color:var(--accent)}
.pos{color:var(--pos)}.neg{color:var(--neg)}
.note{color:var(--muted);font-size:12px;margin-top:8px}
.wrap{overflow-x:auto}
@media (max-width:700px){
 header,main{padding-left:12px;padding-right:12px}
 .tiles{grid-template-columns:1fr 1fr}.tile .v{font-size:20px}
 #stats th:nth-child(5),#stats td:nth-child(5){display:none}
 #stats td,#stats th{white-space:nowrap;padding:6px 5px}
 #stats td.why{white-space:normal}
 #sig,#sig tbody{display:block;width:100%}
 #sig td{min-width:0;text-align:left}
 #sig td:nth-child(5){overflow-wrap:anywhere}
 #sig td:nth-child(3){white-space:nowrap}
 #sig thead{display:none}
 #sig tr{display:grid;grid-template-columns:auto auto 1fr auto;gap:4px 10px;align-items:center;
  padding:10px 0;border-bottom:1px solid var(--line)}
 #sig td{border:0;padding:0}
 #sig td:nth-child(1){order:4;color:var(--muted);font-size:12px;text-align:right}
 #sig td:nth-child(2){order:1}#sig td:nth-child(4){order:2}#sig td:nth-child(3){order:3;color:var(--muted)}
 #sig td:nth-child(5){order:5;grid-column:1/-1}
 #sig td:nth-child(6){order:6;text-align:left}#sig td:nth-child(7){order:7;text-align:left}
 #sig td:nth-child(7)::before{content:"20 T. über SPY: ";color:var(--muted)}
 #sig td:nth-child(8){order:8;grid-column:span 2;text-align:right}
}
</style></head><body>
<header><h1>Insider-Radar</h1>
<p>Form-4-Käufe (Code P) und Kongress-Meldungen · Stand __UPDATED__ · Paper-Trading, keine Anlageberatung</p></header>
<main>
<div class="tiles" id="tiles"></div>
<section id="ps"><h2>Planspiel: je Signal 1.000 € zum nächsten Eröffnungskurs</h2>
<div class="tiles" id="psTiles"></div>
<details><summary class="why" style="cursor:pointer">Einzelne Käufe anzeigen</summary>
<div class="wrap"><table id="psPos"><thead><tr><th>Ticker</th><th class="num">Score</th><th>Kauf am</th>
<th class="num">Kaufkurs</th><th class="num">Jetzt</th><th class="num">G/V €</th><th class="num">G/V %</th></tr></thead><tbody></tbody></table></div>
</details>
<p class="note" id="psNote"></p>
</section>
<section><h2>Paper-Trading: Ø Rendite über SPY</h2>
<div class="wrap"><table id="stats"><thead><tr><th>Art</th><th>Score</th><th class="num">Horizont</th>
<th class="num">Signale</th><th class="num">Ø Rendite</th><th class="num">Ø über SPY</th><th class="num">Trefferquote</th></tr></thead><tbody></tbody></table></div>
<p class="note">Einstieg zum Schlusskurs des ersten Handelstags nach dem Signal; Horizont in Handelstagen. Wenige Signale = wenig Aussagekraft.</p>
</section>
<section><h2>Signale</h2>
<div class="filters">
<label>Art <select id="fKind"><option value="">alle</option><option value="insider">Insider</option><option value="congress">Kongress</option></select></label>
<label>Score ab <input id="fScore" type="number" min="0" max="100" value="0" style="width:70px"></label>
<label>Ticker <input id="fTicker" placeholder="z. B. NVDA" style="width:110px"></label>
</div>
<div class="wrap"><table id="sig"><thead><tr>
<th data-k="created_at">Datum</th><th data-k="score" class="num">Score</th><th data-k="kind">Art</th>
<th data-k="ticker">Ticker</th><th>Details</th><th data-k="size_usd" class="num">Volumen</th>
<th data-k="r20" class="num">20 T. über SPY</th><th></th></tr></thead><tbody></tbody></table></div>
<p class="note" id="count"></p>
</section>
<p class="note">Quellen: SEC EDGAR (Form 4), House Clerk und Senate eFD (STOCK Act), unitedstates/congress-legislators. Kongress-Trades werden bis zu 45 Tage nach dem Trade gemeldet. __HIST__</p>
</main>
<script>
const D = __DATA__;
const $ = id => document.getElementById(id);
const fKind = $("fKind"), fScore = $("fScore"), fTicker = $("fTicker"), count = $("count");
const pct = v => v==null ? "–" : (v>=0?"+":"") + (v*100).toFixed(1).replace(".",",") + " %";
const usd = v => v==null ? "–" : v>=1e6 ? (v/1e6).toFixed(2).replace(".",",")+" Mio. $" : (v/1e3).toFixed(0)+" Tsd. $";
const esc = s => String(s??"").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const cls = v => v==null ? "" : v>=0 ? "pos" : "neg";
const kindName = {insider:"Insider", congress:"Kongress"};

const t = D.tiles;
document.getElementById("tiles").innerHTML = [
 [t.signals_7d, "Signale (7 Tage)"], [t.hi_7d, "davon Score ≥ "+D.push_min],
 [t.open, "offene Paper-Positionen"],
 [t.excess20==null ? "–" : pct(t.excess20), "Ø über SPY nach 20 T. (Score ≥ "+D.push_min+")"],
].map(([v,l]) => `<div class="tile"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("");

document.querySelector("#stats tbody").innerHTML = D.stats.length ? D.stats.map(s => `<tr>
<td>${s.kind==="alle"?"alle":kindName[s.kind]||s.kind}</td><td>${s.band}</td><td class="num">${s.horizon} T.</td>
<td class="num">${s.n}</td><td class="num ${cls(s.avg_ret)}">${pct(s.avg_ret)}</td>
<td class="num ${cls(s.avg_excess)}">${pct(s.avg_excess)}</td><td class="num">${Math.round(s.hit_rate*100)} %</td></tr>`).join("")
 : `<tr><td colspan="7" class="why">Noch keine abgeschlossenen Horizonte – die ersten Werte erscheinen 5 Handelstage nach dem ersten Signal.</td></tr>`;

const P = D.planspiel;
if (!P) { $("ps").style.display = "none"; } else {
 const eur = v => (v>=0?"+":"") + v.toLocaleString("de-DE",{minimumFractionDigits:2,maximumFractionDigits:2}) + " €";
 const eur0 = v => v.toLocaleString("de-DE",{maximumFractionDigits:0}) + " €";
 $("ps").querySelector("h2").textContent = "Planspiel: je Signal 1.000 € zum nächsten Eröffnungskurs"
  + (P.max_trade_age_days != null ? ` (nur Trades ≤ ${P.max_trade_age_days} Tage alt)` : "");
 $("psTiles").innerHTML = P.books.map(b => `<div class="tile"><div class="l">Score ab ${b.threshold} · ${b.n} Käufe · ${eur0(b.invested)}</div>
  <div class="v ${cls(b.pl)}">${b.n ? eur(b.pl) : "–"}</div>
  <div class="l">${b.n ? pct(b.pl_pct) + " · gleich viel in SPY: " + eur(b.spy_pl) : "noch kein Signal"}</div></div>`).join("");
 $("psPos").querySelector("tbody").innerHTML = P.positions.slice().sort((a,b)=>b.score-a.score||b.pl_pct-a.pl_pct).map(p => `<tr>
  <td><b>${esc(p.ticker)}</b><div class="why">${esc((p.name||"").slice(0,40))}</div></td><td class="num">${p.score}</td>
  <td class="d">${p.entry_date}</td><td class="num">${p.entry_usd.toFixed(2)} $</td><td class="num">${p.last_usd.toFixed(2)} $</td>
  <td class="num ${cls(p.pl_eur)}">${eur(p.pl_eur)}</td><td class="num ${cls(p.pl_pct)}">${pct(p.pl_pct)}</td></tr>`).join("");
 $("psNote").textContent = `Bewertet ${P.as_of.replace("T"," ").replace("Z"," UTC")}, EUR/USD ${P.eurusd.toFixed(4)}. `
  + "Mehrere Signale zum selben Ticker am selben Tag = ein Kauf. Ohne Gebühren, Spread und Steuern."
  + (P.max_trade_age_days != null ? ` Nur Trades, die beim Signal höchstens ${P.max_trade_age_days} Tage alt waren`
     + ((P.too_old||[]).length ? " – ausgelassen: " + P.too_old.map(o => `${o.ticker} (${o.age_days} Tage)`).join(", ") : "") + "." : "")
  + (P.waiting.length ? " Warten auf Börsenöffnung: " + P.waiting.join(", ") + "." : "")
  + (P.no_price.length ? " Ohne Kurs: " + P.no_price.join(", ") + "." : "");
}

let sortK = "created_at", sortDir = -1;
function render(){
 const k = fKind.value, min = +fScore.value||0, tk = fTicker.value.trim().toUpperCase();
 const rows = D.signals.filter(s => (!k||s.kind===k) && s.score>=min && (!tk||(s.ticker||"").startsWith(tk)))
  .sort((a,b) => { const x=a[sortK], y=b[sortK]; return (x==null)-(y==null) || (x>y?1:x<y?-1:0)*sortDir; });
 document.querySelector("#sig tbody").innerHTML = rows.map(s => {
  const lines = s.summary.split("\n");
  const b = s.score>=D.push_min ? "b-hi" : s.score>=50 ? "b-mid" : "b-lo";
  return `<tr><td class="d">${s.created_at.slice(0,10)}</td><td class="num"><span class="badge ${b}">${s.score}</span></td>
  <td>${kindName[s.kind]||s.kind}</td><td><b>${esc(s.ticker)}</b></td>
  <td>${esc(lines[1]||"")}${s.late?' <span class="why">(nachgeholt, nicht im Planspiel)</span>':""}<div class="why">${esc(s.reasons.join(" · "))}</div></td>
  <td class="num">${usd(s.size_usd)}</td><td class="num ${cls(s.r20)}">${pct(s.r20)}</td>
  <td><a href="${esc(s.url)}" target="_blank" rel="noopener">Meldung</a></td></tr>`; }).join("");
 count.textContent = rows.length + " von " + D.signals.length + " Signalen (letzte 180 Tage)";
}
[fKind,fScore,fTicker].forEach(e => e.addEventListener("input", render));
document.querySelectorAll("#sig th[data-k]").forEach(th => th.addEventListener("click", () => {
 const k = th.dataset.k; sortDir = (sortK===k) ? -sortDir : -1; sortK = k; render(); }));
render();
</script></body></html>
"""


def build(con, cfg) -> Path:
    sigs = con.execute(
        """SELECT s.id, s.kind, s.ticker, s.name, s.created_at, s.score, s.reasons, s.summary, s.size_usd, s.url, s.late,
                  m.excess AS r20
           FROM signals s LEFT JOIN paper_marks m ON m.signal_id = s.id AND m.horizon = 20
           WHERE s.kind IN ('insider', 'congress') AND s.created_at >= datetime('now', '-180 days')
           ORDER BY s.created_at DESC""").fetchall()
    signals = [dict(r) | {"reasons": json.loads(r["reasons"])} for r in sigs]
    stats = paper.stats(con)
    hi20 = con.execute("""SELECT AVG(m.excess) FROM paper_marks m JOIN signals s ON s.id = m.signal_id
                          WHERE m.horizon = 20 AND m.excess IS NOT NULL AND s.score >= ?""",
                       (cfg.push_min_score,)).fetchone()[0]
    tiles = {
        "signals_7d": con.execute("SELECT COUNT(*) FROM signals WHERE kind IN ('insider','congress') "
                                  "AND created_at >= datetime('now','-7 days')").fetchone()[0],
        "hi_7d": con.execute("SELECT COUNT(*) FROM signals WHERE score>=? AND created_at >= datetime('now','-7 days')",
                             (cfg.push_min_score,)).fetchone()[0],
        "open": con.execute("SELECT COUNT(*) FROM paper WHERE status='open'").fetchone()[0],
        "excess20": hi20,
    }
    data = {"signals": signals, "stats": stats, "tiles": tiles, "push_min": cfg.push_min_score,
            "planspiel": planspiel.load(con)}
    hist = kv_get(con, "insider_history_loaded")
    html = (TEMPLATE
            .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
            .replace("__UPDATED__", datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC"))
            .replace("__HIST__", f"Insider-Historie: {hist}." if hist else
                     "Insider-Historie noch nicht geladen – Routine-Status oft „unbekannt“."))
    cfg.site_dir.mkdir(parents=True, exist_ok=True)
    out = cfg.site_dir / "index.html"
    out.write_text(html, encoding="utf-8")
    return out
