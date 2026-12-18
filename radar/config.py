"""Konfiguration: liest config.yaml und Umgebungsvariablen."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    # SEC verlangt einen User-Agent mit Kontakt-E-Mail (Fair-Access-Regeln)
    sec_user_agent: str = "insider-radar contact@example.com"
    db_path: Path = ROOT / "data" / "radar.db"
    site_dir: Path = ROOT / "site"

    # Form 4
    form4_min_value_usd: float = 250_000
    form4_max_pages: int = 10          # Atom-Feed-Seiten à 100 Einträge pro Lauf
    cluster_window_days: int = 14

    # Kongress
    congress_lookback_days: int = 7    # wie weit zurück neue Meldungen gesucht werden
    congress_min_amount_usd: float = 15_001  # Untergrenze der gemeldeten Spanne

    # Alerts
    push_min_score: int = 75
    digest_min_score: int = 50
    push_urls: list[str] = field(default_factory=list)    # Apprise-URLs, z. B. ntfys://ntfy.sh/topic
    digest_urls: list[str] = field(default_factory=list)  # Apprise-URLs, z. B. mailtos://...

    # Planspiel: nur Trades kaufen, die beim Signal höchstens so viele Tage alt sind (leer = aus)
    planspiel_max_trade_age_days: int | None = 7

    # Paper-Trading
    benchmark: str = "SPY"
    horizons_days: tuple[int, ...] = (5, 20, 60)


def _split(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.replace("\n", ",").split(",") if v.strip()]


def load(path: Path | None = None) -> Config:
    cfg = Config()
    path = path or ROOT / "config.yaml"
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key, value in data.items():
            if not hasattr(cfg, key):
                raise ValueError(f"Unbekannter Schlüssel in config.yaml: {key}")
            if key in ("db_path", "site_dir"):
                value = ROOT / value
            if key == "horizons_days":
                value = tuple(value)
            setattr(cfg, key, value)
    # Geheimnisse kommen aus der Umgebung (GitHub Secrets), nie aus der Datei
    if os.getenv("SEC_USER_AGENT"):
        # versehentlich mitkopierte Anführungszeichen/Leerzeichen entfernen
        cfg.sec_user_agent = os.environ["SEC_USER_AGENT"].strip().strip("\"'“”„").strip()
    cfg.push_urls = _split(os.getenv("APPRISE_PUSH_URLS")) or cfg.push_urls
    cfg.digest_urls = _split(os.getenv("APPRISE_DIGEST_URLS")) or cfg.digest_urls
    return cfg
