"""HTTP-Hilfen mit Ratenbegrenzung und Wiederholungen.

SEC: max. 10 Anfragen/Sekunde und ein User-Agent mit Kontaktadresse.
Wir bleiben mit ~5/s deutlich darunter.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

_MIN_INTERVAL = {"sec.gov": 0.2, "efdsearch.senate.gov": 0.5, "disclosures-clerk.house.gov": 0.3}


class Client:
    def __init__(self, user_agent: str):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
        retry = Retry(total=4, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET", "POST"))
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self._last: dict[str, float] = {}

    def _throttle(self, url: str) -> None:
        host = urlparse(url).hostname or ""
        key = next((k for k in _MIN_INTERVAL if host.endswith(k)), None)
        if key is None:
            return
        wait = self._last.get(key, 0) + _MIN_INTERVAL[key] - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[key] = time.monotonic()

    @staticmethod
    def _explain(r: requests.Response) -> None:
        """Bei 403 die Begründung des Servers ins Log schreiben (die SEC erklärt dort den Grund)."""
        if r.status_code == 403:
            text = re.sub(r"<[^>]+>", " ", r.text or "")
            text = re.sub(r"\s+", " ", text).strip()[:400]
            log.warning("403 von %s – Antwort des Servers: %s", urlparse(r.url).hostname, text or "(leer)")

    def get(self, url: str, **kw) -> requests.Response:
        self._throttle(url)
        kw.setdefault("timeout", 30)
        r = self.session.get(url, **kw)
        self._explain(r)
        r.raise_for_status()
        return r

    def post(self, url: str, **kw) -> requests.Response:
        self._throttle(url)
        kw.setdefault("timeout", 30)
        r = self.session.post(url, **kw)
        self._explain(r)
        r.raise_for_status()
        return r
