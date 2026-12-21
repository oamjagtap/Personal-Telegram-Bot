# Personal Telegram Bot: Fyers login + intraday alerts

A private Telegram bot that logs in to the Fyers API every morning and sends
intraday alerts for a watchlist of NSE stocks and indices on the 5-minute chart.

## Features

**Login**
- `/start` logs in to Fyers and stores the day's access token.
- Optional one-tap automatic login (client ID + PIN + TOTP), plus an automatic
  login every weekday at 8:45 AM IST.
- Falls back to a login link + paste-back flow if automatic login isn't set up.
- Stops automatic retries after a rejected PIN/TOTP so the account can't get locked.

**Alerts** (checked at every 5-minute candle close, 9:15–15:30 IST)
- Supertrend (10, 3) turning green / red
- Close crossing the 20 EMA
- RSI (14) overbought / oversold
- Breaks of key levels: previous day high/low/close, pivots (P, R1, R2, S1, S2),
  previous week high/low, daily support/resistance zones
- Candlestick patterns (hammer, shooting star, engulfing, morning/evening star)
  at support/resistance or RSI extremes
- VWAP crosses, volume spikes, 15-min opening-range breakouts, gap up/down

Each alert includes a trend summary (Supertrend, EMA, VWAP, RSI) and the next
support/resistance. Alerts from one scan arrive as a single message.

## Setup

1. Python 3.11+.
2. `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill in your Fyers app and Telegram bot details.
4. `python bot.py`
5. Message your bot. The first chat to message it becomes the owner; everyone else is refused.

## Telegram commands

| Command | What it does |
|---|---|
| `/start`, `/login`, `/status` | Log in / force a fresh login / show status |
| `/watchlist`, `/add SBIN TCS`, `/remove SBIN` | Manage the watchlist (editing `WATCHLIST` in `.env` also works without a restart) |
| `/check SBIN` | Snapshot: Supertrend, EMA, VWAP, RSI, nearest support/resistance |
| `/levels SBIN` | Today's key levels |
| `/alerts`, `/alerts off ema volume`, `/alerts on ema` | Switch alert types on/off |
| `/pause`, `/resume` | Stop / restart all alerts |

## Replay a past day

```
python replay.py 2026-12-18 SBIN RELIANCE
```

Prints every alert the bot would have sent that day, which is useful for tuning
the settings in `.env`.

## Files

| File | Purpose |
|---|---|
| `bot.py` | Telegram bot, commands and schedules |
| `fyers_auth.py` | Fyers login (manual and automatic) and token storage |
| `scanner.py` | Fetches candles and runs the alert engine over the watchlist |
| `engine.py` | Alert rules and message formatting |
| `indicators.py` | EMA, RSI, ATR, Supertrend, VWAP, candlestick patterns |
| `levels.py` | Daily key levels and support/resistance zones |
| `symbols.py` | Maps names like `RELIANCE` or `NIFTY50` to Fyers symbols |
| `config.py` | Reads settings from `.env` |

`.env` (credentials) and `data/` (access token, alert state, logs) are never committed.

## Disclaimer

For personal use and education. The alerts are not investment advice.
