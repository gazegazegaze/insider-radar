"""Befehle:
  python -m radar poll          neue Meldungen holen, bewerten, Push-Alerts senden, Dashboard bauen
  python -m radar daily         SEC-Abgleich, Paper-Trading aktualisieren, E-Mail-Brief senden, Dashboard bauen
  python -m radar backfill      Insider-Historie der letzten 3 Jahre laden (einmalig, ~15 Min.)
  python -m radar planspiel     Planspiel-Portfolios neu bewerten
  python -m radar site          nur das Dashboard neu bauen
  python -m radar test-alert    Testnachricht an alle konfigurierten Kanäle
"""
from __future__ import annotations

import argparse
import logging
import sys

from . import backfill, config, dashboard, db, notify, paper, pipeline, planspiel
from .http import Client
from .reference import Companies, load_legislators


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="radar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["poll", "daily", "backfill", "site", "planspiel", "test-alert"])
    ap.add_argument("--only", choices=["form4", "congress"], help="nur eine Quelle abfragen")
    ap.add_argument("--years", type=int, default=3, help="Jahre für backfill")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    ua = cfg.sec_user_agent
    if args.command in ("poll", "backfill"):
        # Nur die Form prüfen und loggen – nie die Adresse selbst
        if "@" not in ua or "example." in ua or len(ua.split()) < 2:
            logging.error("SEC_USER_AGENT hat nicht die Form 'Name email@domain.de' – die SEC antwortet "
                          "dann mit 403. Bitte das Secret prüfen.")
        else:
            logging.info("SEC_USER_AGENT gesetzt (%d Wörter, enthält E-Mail)", len(ua.split()))
    con = db.connect(cfg.db_path)
    client = Client(cfg.sec_user_agent)

    if args.command == "test-alert":
        notify.test(cfg)
        return 0
    if args.command == "backfill":
        backfill.run(con, client, args.years)
        return 0
    if args.command in ("poll", "daily", "planspiel"):
        pipeline.fixup_tickers(con)
    if args.command in ("poll", "daily"):
        try:
            pipeline.rescore(con, cfg, client)
        except Exception as exc:
            logging.error("Neubewertung fehlgeschlagen: %s", exc)
    if args.command == "poll":
        companies = Companies(con, client)
        if args.only != "form4":
            companies.refresh_tickers()
        if args.only in (None, "form4"):
            try:
                pipeline.poll_form4(con, cfg, client)
            except Exception as exc:
                logging.error("Form-4-Abruf fehlgeschlagen: %s", exc)
        if args.only in (None, "congress"):
            try:
                leg = load_legislators(con, client)
            except Exception as exc:
                logging.error("Abgeordnetendaten fehlen (%s) – Ausschuss-Abgleich entfällt", exc)
                leg = None
            pipeline.poll_congress(con, cfg, client, leg, companies)
        notify.push_new(con, cfg)
    if args.command == "daily":
        try:
            pipeline.reconcile_form4(con, cfg, client)
        except Exception as exc:
            logging.error("SEC-Abgleich fehlgeschlagen: %s", exc)
        paper.update(con, client, cfg.benchmark, cfg.horizons_days)
        notify.send_digest(con, cfg)
    if args.command in ("poll", "daily", "planspiel"):
        try:
            planspiel.compute(con, cfg.planspiel_max_trade_age_days)
        except Exception as exc:
            logging.error("Planspiel nicht berechnet: %s", exc)
    dashboard.build(con, cfg)
    con.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
