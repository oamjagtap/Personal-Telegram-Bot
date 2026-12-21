"""Replay a past trading day: shows every alert the bot would have sent.

Usage:
  python replay.py                     # last trading day, whole watchlist
  python replay.py 2026-12-18          # that day, whole watchlist
  python replay.py 2026-12-18 SBIN TCS # that day, these symbols
  add --send to also send the alerts to your Telegram
"""
import html
import re
import sys
from datetime import date, datetime, time, timedelta

import requests

import config
import engine
import scanner
from symbols import BOOK


def main(argv: list[str]) -> None:
    send = "--send" in argv
    args = [a for a in argv if a != "--send"]
    day = None
    if args and re.fullmatch(r"\d{4}-\d{2}-\d{2}", args[0]):
        day = date.fromisoformat(args.pop(0))
    names = [a.upper() for a in args] or config.read_watchlist()

    f = scanner.client()
    total = 0
    for name in names:
        fy = BOOK.resolve(name)
        if not fy:
            print(f"\n{name}: not found. Suggestions: {', '.join(BOOK.suggest(name)) or '-'}")
            continue
        target = day
        if target is None:  # last day that has candles
            probe = scanner.load_intraday(f, fy, datetime.now(scanner.fa.IST), days=7)
            target = probe["date"].iloc[-1]
        until = datetime.combine(target + timedelta(days=1), time(0), tzinfo=scanner.fa.IST)
        df = scanner.load_intraday(f, fy, until, days=12)
        if df.empty or target not in set(df["date"]):
            print(f"\n{name}: no candles on {target}")
            continue
        prepared = engine.prepare(df)
        levels = scanner.load_levels(f, fy, target)
        positions = [i for i, d in enumerate(prepared["date"]) if d == target]
        msgs = scanner.evaluate_new(name, fy, prepared, levels, positions, scanner.AlertMemory())
        total += len(msgs)
        print(f"\n===== {name} ({fy}) on {target}: {len(msgs)} alert messages, {len(levels)} key levels =====")
        for m in msgs:
            print(html.unescape(re.sub(r"<[^>]+>", "", m)), end="\n\n")
            if send:
                send_telegram(m)
    print(f"Total alert messages: {total}")


def send_telegram(text: str) -> None:
    import json
    owner = json.loads((config.DATA_DIR / "owner.json").read_text())["chat_id"]
    requests.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                  json={"chat_id": owner, "text": "[REPLAY] " + text, "parse_mode": "HTML"}, timeout=15)


if __name__ == "__main__":
    main(sys.argv[1:])
