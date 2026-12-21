"""Turns watchlist names (RELIANCE, NIFTY50, BANKNIFTY…) into Fyers symbols."""
import csv
import difflib
import logging
from datetime import date

import requests

import config

log = logging.getLogger("symbols")
MASTER_URL = "https://public.fyers.in/sym_details/NSE_CM.csv"
MASTER_FILE = config.DATA_DIR / "NSE_CM.csv"
EXTRA = {"SENSEX": "BSE:SENSEX-INDEX", "BANKEX": "BSE:BANKEX-INDEX"}
SERIES_PRIORITY = {"EQ": 0, "BE": 1, "INDEX": 2}


class SymbolBook:
    def __init__(self):
        self._day = None
        self._map: dict[str, str] = {}
        self._names: dict[str, str] = {}   # fyers symbol -> company name

    def _ensure(self) -> None:
        if self._day == date.today() and self._map:
            return
        fresh = MASTER_FILE.exists() and date.fromtimestamp(MASTER_FILE.stat().st_mtime) == date.today()
        if not fresh:
            try:
                r = requests.get(MASTER_URL, timeout=30)
                r.raise_for_status()
                MASTER_FILE.write_bytes(r.content)
            except requests.RequestException as e:
                log.warning("Symbol master download failed (%s); using cached copy", e)
        if not MASTER_FILE.exists():
            raise RuntimeError("Could not download the Fyers symbol list")

        mapping: dict[str, tuple[int, str]] = {}
        names = {}
        with MASTER_FILE.open(newline="", encoding="utf-8", errors="ignore") as fh:
            for row in csv.reader(fh):
                if len(row) < 14 or ":" not in row[9] or "-" not in row[9]:
                    continue
                fy = row[9]
                bare, _, series = fy.split(":", 1)[1].rpartition("-")
                if series not in SERIES_PRIORITY:
                    continue
                names[fy] = row[1]
                for key in {bare, row[13].strip().upper()}:
                    if key and (key not in mapping or SERIES_PRIORITY[series] < mapping[key][0]):
                        mapping[key] = (SERIES_PRIORITY[series], fy)
        self._map = {k: v for k, (_, v) in mapping.items()}
        self._map.update(EXTRA)
        self._names = names
        self._day = date.today()

    @staticmethod
    def _clean(raw: str) -> str:
        return raw.strip().upper().replace(" ", "")

    def resolve(self, raw: str) -> str | None:
        name = self._clean(raw)
        if ":" in name:                      # already a Fyers symbol
            return name
        self._ensure()
        return self._map.get(name)

    def suggest(self, raw: str) -> list[str]:
        self._ensure()
        name = self._clean(raw)
        eq = {fy.split(":")[1].rsplit("-", 1)[0]: n for fy, n in self._names.items() if fy.endswith("-EQ")}
        by_name = [s for s, n in eq.items() if n.replace(" ", "").upper().startswith(name)]
        close = difflib.get_close_matches(name, list(eq), n=3, cutoff=0.75)
        out = []
        for s in by_name[:3] + close:
            if s not in out:
                out.append(s)
        return [f"{s} ({eq[s].title()})" for s in out[:4]]


BOOK = SymbolBook()


def is_index(fyers_symbol: str) -> bool:
    return fyers_symbol.endswith("-INDEX")
