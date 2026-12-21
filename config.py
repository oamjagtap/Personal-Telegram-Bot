"""Loads settings from .env."""
import os
import re
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

load_dotenv(BASE_DIR / ".env")


def _get(name: str, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if required and not value:
        raise SystemExit(f"Missing {name} in .env")
    return value


FYERS_APP_ID = _get("FYERS_APP_ID")            # e.g. ABCD1234-100
FYERS_SECRET_KEY = _get("FYERS_SECRET_KEY")
FYERS_REDIRECT_URL = _get("FYERS_REDIRECT_URL")

TELEGRAM_BOT_TOKEN = _get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _get("TELEGRAM_CHAT_ID", required=False)

ENV_FILE = BASE_DIR / ".env"


def read_watchlist() -> list[str]:
    """Re-read from .env every time, so edits apply without restarting."""
    raw = dotenv_values(ENV_FILE).get("WATCHLIST") or ""
    out: list[str] = []
    for item in raw.split(","):
        item = item.strip().upper()
        if item and item not in out:
            out.append(item)
    return out


def write_watchlist(items: list[str]) -> None:
    text = ENV_FILE.read_text(encoding="utf-8")
    line = "WATCHLIST=" + ",".join(items)
    if re.search(r"(?m)^WATCHLIST=.*$", text):
        text = re.sub(r"(?m)^WATCHLIST=.*$", lambda _: line, text)
    else:
        text = text.rstrip("\n") + f"\n{line}\n"
    ENV_FILE.write_text(text, encoding="utf-8")


def _num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


# ---- Alert settings (optional overrides in .env) ----
SUPERTREND_PERIOD = int(_num("SUPERTREND_PERIOD", 10))
SUPERTREND_MULTIPLIER = _num("SUPERTREND_MULTIPLIER", 3)
EMA_PERIOD = int(_num("EMA_PERIOD", 20))
RSI_PERIOD = int(_num("RSI_PERIOD", 14))
RSI_OVERBOUGHT = _num("RSI_OVERBOUGHT", 70)
RSI_OVERSOLD = _num("RSI_OVERSOLD", 30)
VOLUME_SPIKE_MULTIPLIER = _num("VOLUME_SPIKE_MULTIPLIER", 2.5)
GAP_ALERT_PCT = _num("GAP_ALERT_PCT", 1.0)
PATTERN_LEVEL_PROXIMITY_PCT = _num("PATTERN_LEVEL_PROXIMITY_PCT", 0.3)
PATTERNS_NEAR_LEVELS_ONLY = os.getenv("PATTERNS_NEAR_LEVELS_ONLY", "true").strip().lower() != "false"
SIGNAL_COOLDOWN_MIN = int(_num("SIGNAL_COOLDOWN_MIN", 30))

# Optional automatic (TOTP) login
FYERS_CLIENT_ID = _get("FYERS_CLIENT_ID", required=False)
FYERS_PIN = _get("FYERS_PIN", required=False)
FYERS_TOTP_SECRET = _get("FYERS_TOTP_SECRET", required=False).replace(" ", "")

AUTO_LOGIN_ENABLED = all([FYERS_CLIENT_ID, FYERS_PIN, FYERS_TOTP_SECRET])
