"""Fetches candles from Fyers and runs the signal engine over the watchlist."""
import json
import logging
import time
from datetime import datetime
from datetime import time as dtime

import numpy as np
import pandas as pd

import config
import engine
import fyers_auth as fa
from levels import Level, key_levels
from symbols import BOOK, is_index

log = logging.getLogger("scanner")
STATE_FILE = config.DATA_DIR / "alert_state.json"
CANDLE_SEC = 300
SESSION_START = dtime(9, 15)
LAST_CANDLE = dtime(15, 25)       # the 15:25 candle closes at 15:30
AUTH_ERROR_CODES = {-8, -15, -16, -17}


class NotLoggedIn(Exception):
    pass


class DataError(Exception):
    pass


# ---------------------------------------------------------------- data
def client():
    saved = fa.load_token()
    if not saved or saved.get("date") != datetime.now(fa.IST).date().isoformat():
        raise NotLoggedIn("No Fyers login for today")
    return fa.fyers_client(saved["access_token"])


def history(f, symbol: str, resolution: str, start: int, end: int) -> list:
    r = f.history({"symbol": symbol, "resolution": resolution, "date_format": "0",
                   "range_from": str(start), "range_to": str(end), "cont_flag": "1"})
    if not isinstance(r, dict):
        raise DataError(f"{symbol}: unexpected response")
    if r.get("s") == "ok":
        return r.get("candles") or []
    if r.get("s") == "no_data":
        return []
    msg = str(r.get("message", r))
    if r.get("code") in AUTH_ERROR_CODES or "token" in msg.lower() or "authenticat" in msg.lower():
        raise NotLoggedIn(msg)
    raise DataError(f"{symbol}: {msg}")


def load_intraday(f, symbol: str, until: datetime, days: int = 10) -> pd.DataFrame:
    """Closed 5-min candles up to `until`."""
    end = int(until.timestamp())
    df = engine.candles_to_df(history(f, symbol, "5", end - days * 86400, end))
    if df.empty:
        return df
    t = df.index.time
    in_session = (t >= SESSION_START) & (t <= LAST_CANDLE)   # drops post-close candles
    return df[in_session & (df["ts"] + CANDLE_SEC <= end).values]


def load_levels(f, symbol: str, today) -> list[Level]:
    end = int(datetime.now(fa.IST).timestamp())
    daily = engine.candles_to_df(history(f, symbol, "D", end - 250 * 86400, end))
    return key_levels(daily, today) if not daily.empty else []


# ---------------------------------------------------------------- alert type switches
PREFS_FILE = config.DATA_DIR / "alert_prefs.json"


def disabled_types() -> set[str]:
    try:
        return set(json.loads(PREFS_FILE.read_text()).get("off", []))
    except (OSError, ValueError):
        return set()


def set_type(name: str, on: bool) -> None:
    off = disabled_types()
    (off.discard if on else off.add)(name)
    PREFS_FILE.write_text(json.dumps({"off": sorted(off)}))


# ---------------------------------------------------------------- de-duplication
class AlertMemory:
    def __init__(self, sent: dict | None = None):
        self.sent: dict[str, int] = sent or {}

    def allow(self, symbol: str, alert: engine.Alert, ts: int) -> bool:
        key = f"{symbol}|{alert.key}"
        last = self.sent.get(key)
        if alert.cooldown is None:
            ok = last is None
        else:
            ok = last is None or ts - last >= alert.cooldown * 60
        if ok:
            self.sent[key] = ts
        return ok


def evaluate_new(name: str, symbol: str, df: pd.DataFrame, levels: list[Level],
                 positions: list[int], memory: AlertMemory) -> list[str]:
    """Runs the engine at each row position of a prepared df; returns Telegram messages."""
    idx = is_index(symbol)
    off = disabled_types()
    messages = []
    for pos in positions:
        sub = df.iloc[:pos + 1]
        ts = int(sub["ts"].iloc[-1])
        alerts = [a for a in engine.evaluate(sub, levels, idx)
                  if engine.alert_type(a) not in off and memory.allow(symbol, a, ts)]
        if alerts:
            messages.append(engine.format_message(name, sub.iloc[-1], alerts, levels, idx))
    return messages


# ---------------------------------------------------------------- live scanner
class Scanner:
    def __init__(self):
        self._levels: dict[tuple[str, object], list[Level]] = {}
        self.state = self._load_state()
        self.memory = AlertMemory(self.state["sent"])

    @staticmethod
    def _fresh_state(today: str) -> dict:
        return {"date": today, "sent": {}, "last_candle": {}, "warned": []}

    def _load_state(self) -> dict:
        today = datetime.now(fa.IST).date().isoformat()
        try:
            st = json.loads(STATE_FILE.read_text())
            if st.get("date") == today:
                return {**self._fresh_state(today), **st}
        except (OSError, ValueError):
            pass
        return self._fresh_state(today)

    def _save_state(self) -> None:
        STATE_FILE.write_text(json.dumps(self.state))

    def _roll_day(self, today: str) -> None:
        if self.state["date"] != today:
            self.state = self._fresh_state(today)
            self.memory = AlertMemory(self.state["sent"])
            self._levels.clear()

    def levels(self, f, symbol: str, today) -> list[Level]:
        key = (symbol, today)
        if key not in self._levels:
            self._levels[key] = load_levels(f, symbol, today)
            time.sleep(0.12)
        return self._levels[key]

    @staticmethod
    def resolve_watchlist() -> tuple[list[tuple[str, str]], list[tuple[str, list[str]]]]:
        ok, bad = [], []
        for name in config.read_watchlist():
            fy = BOOK.resolve(name)
            if fy:
                ok.append((name, fy))
            else:
                bad.append((name, BOOK.suggest(name)))
        return ok, bad

    def scan(self, now: datetime) -> tuple[list[str], list[str]]:
        """Returns (alert messages, notices). Raises NotLoggedIn."""
        today = now.date()
        self._roll_day(today.isoformat())
        f = client()
        resolved, unresolved = self.resolve_watchlist()

        notices = []
        for name, sugg in unresolved:
            if name not in self.state["warned"]:
                self.state["warned"].append(name)
                hint = f" Did you mean: {', '.join(sugg)}?" if sugg else ""
                notices.append(f"⚠️ <b>{name}</b> isn't a valid NSE symbol, skipping it.{hint}\n"
                               f"Fix it in .env or use /remove {name}")

        messages = []
        for name, fy in resolved:
            try:
                df = load_intraday(f, fy, now)
                time.sleep(0.12)  # stay well under Fyers' 10 requests/second
                today_rows = df[df["date"] == today]
                last_done = self.state["last_candle"].get(fy)
                new = today_rows[today_rows["ts"] > (last_done or 0)]
                if new.empty:
                    continue
                if last_done is None:
                    new = new.tail(1)        # just started: don't alert on old candles
                new = new.tail(3)
                lv = self.levels(f, fy, today)
                prepared = engine.prepare(df)
                positions = list(np.flatnonzero(prepared["ts"].isin(new["ts"]).values))
                messages += evaluate_new(name, fy, prepared, lv, positions, self.memory)
                self.state["last_candle"][fy] = int(new["ts"].iloc[-1])
            except NotLoggedIn:
                raise
            except Exception:
                log.exception("Scan failed for %s", fy)
        self._save_state()
        return messages, notices


# ---------------------------------------------------------------- on-demand
def snapshot(name: str) -> str:
    fy = BOOK.resolve(name)
    if not fy:
        sugg = BOOK.suggest(name)
        return f"❓ {name} not found." + (f" Did you mean: {', '.join(sugg)}?" if sugg else "")
    f = client()
    now = datetime.now(fa.IST)
    df = load_intraday(f, fy, now)
    if df.empty:
        return f"No candles for {name}."
    lv = load_levels(f, fy, now.date())
    return engine.snapshot(name, engine.prepare(df), lv, is_index(fy))


def levels_report(name: str) -> str:
    fy = BOOK.resolve(name)
    if not fy:
        return f"❓ {name} not found."
    f = client()
    now = datetime.now(fa.IST)
    lv = load_levels(f, fy, now.date())
    df = load_intraday(f, fy, now, days=5)
    price = float(df["close"].iloc[-1]) if not df.empty else None
    return engine.levels_message(name, lv, price)
