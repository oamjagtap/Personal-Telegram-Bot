"""Signal engine: closed 5-min candles + key levels -> alerts."""
from dataclasses import dataclass
from html import escape

import numpy as np
import pandas as pd

import config
import indicators as ind
from levels import Level, nearest


@dataclass
class Alert:
    key: str               # de-duplication key
    text: str
    bias: int              # +1 bullish, -1 bearish, 0 caution/neutral
    cooldown: int | None   # minutes before the same alert may repeat; None = once per day


# Alert types the user can switch on/off: name -> (key prefix, description)
ALERT_TYPES = {
    "supertrend": ("st_", "Supertrend turns green/red"),
    "ema": ("ema", f"Close crosses the {config.EMA_PERIOD} EMA"),
    "rsi": ("rsi_", "RSI overbought / oversold"),
    "vwap": ("vwap", "Close crosses VWAP (stocks)"),
    "levels": ("lvl_", "Breaks of key levels (prev day/week, pivots, S/R zones)"),
    "orb": ("orb_", "15-min opening range breakout/breakdown"),
    "gap": ("gap_", "Gap up/down at the open"),
    "volume": ("vol_", "Volume spikes (stocks)"),
    "patterns": ("pattern_", "Candlestick patterns at support/resistance"),
}


def alert_type(alert: "Alert") -> str:
    for name, (prefix, _) in ALERT_TYPES.items():
        if alert.key.startswith(prefix):
            return name
    return "other"


def candles_to_df(candles: list) -> pd.DataFrame:
    df = pd.DataFrame(candles, columns=["ts", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = df["time"].dt.date
    return df.set_index("time")


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Adds indicator columns. All are causal, so row i only uses rows <= i."""
    df = df.copy()
    df["ema"] = ind.ema(df["close"], config.EMA_PERIOD)
    df["rsi"] = ind.rsi(df["close"], config.RSI_PERIOD)
    df["atr"] = ind.atr(df, 14)
    df["st_trend"], df["st_line"] = ind.supertrend(
        df, config.SUPERTREND_PERIOD, config.SUPERTREND_MULTIPLIER)
    df["vwap"] = ind.vwap(df)
    return df


def px(x: float) -> str:
    return f"{x:,.2f}"


def _crossed_up(prev_val, prev_ref, val, ref) -> bool:
    return prev_val <= prev_ref and val > ref


def _crossed_down(prev_val, prev_ref, val, ref) -> bool:
    return prev_val >= prev_ref and val < ref


def opening_range(today: pd.DataFrame) -> tuple[float, float] | None:
    """High/low of the first 15 minutes (three 5-min candles)."""
    if len(today) < 3:
        return None
    first = today.iloc[:3]
    return float(first["high"].max()), float(first["low"].min())


def evaluate(df: pd.DataFrame, levels: list[Level], index: bool) -> list[Alert]:
    """Alerts triggered by the last (just closed) candle of a prepared df."""
    if len(df) < 30:
        return []
    c, p = df.iloc[-1], df.iloc[-2]
    today = df[df["date"] == c["date"]]
    first_candle = len(today) == 1
    cd = config.SIGNAL_COOLDOWN_MIN
    out: list[Alert] = []

    # 1. Supertrend flip
    if p["st_trend"] != 0 and c["st_trend"] != 0 and c["st_trend"] != p["st_trend"]:
        if c["st_trend"] == 1:
            out.append(Alert("st_up", f"🟢 Supertrend turned <b>GREEN</b> (trail SL {px(c['st_line'])})", 1, 0))
        else:
            out.append(Alert("st_dn", f"🔴 Supertrend turned <b>RED</b> (trail SL {px(c['st_line'])})", -1, 0))

    # A cross only counts if the close is clearly through the line (0.1 ATR),
    # and one key per indicator means a whipsaw back can't re-alert inside the cooldown.
    margin = 0.1 * c["atr"] if not np.isnan(c["atr"]) else 0

    # 2. 20 EMA crossover
    if _crossed_up(p["close"], p["ema"], c["close"], c["ema"] + margin):
        out.append(Alert("ema", f"📈 Closed above {config.EMA_PERIOD} EMA ({px(c['ema'])})", 1, cd))
    elif _crossed_down(p["close"], p["ema"], c["close"], c["ema"] - margin):
        out.append(Alert("ema", f"📉 Closed below {config.EMA_PERIOD} EMA ({px(c['ema'])})", -1, cd))

    # 3. RSI overbought / oversold
    ob, os_ = config.RSI_OVERBOUGHT, config.RSI_OVERSOLD
    if not np.isnan(p["rsi"]):
        if p["rsi"] < ob <= c["rsi"]:
            out.append(Alert("rsi_ob", f"⚠️ RSI overbought ({c['rsi']:.1f})", 0, cd))
        elif p["rsi"] > os_ >= c["rsi"]:
            out.append(Alert("rsi_os", f"⚠️ RSI oversold ({c['rsi']:.1f})", 0, cd))

    # 4. VWAP cross (stocks only, not on the first candle)
    if not index and not first_candle and not np.isnan(p["vwap"]) and not np.isnan(c["vwap"]):
        if _crossed_up(p["close"], p["vwap"], c["close"], c["vwap"] + margin):
            out.append(Alert("vwap", f"📈 Closed above VWAP ({px(c['vwap'])})", 1, cd))
        elif _crossed_down(p["close"], p["vwap"], c["close"], c["vwap"] - margin):
            out.append(Alert("vwap", f"📉 Closed below VWAP ({px(c['vwap'])})", -1, cd))

    # 5. Volume spike (stocks only; the opening candle is always heavy, so skip it)
    if not index and not first_candle:
        avg = df["volume"].iloc[-21:-1].mean()
        if avg > 0 and c["volume"] >= config.VOLUME_SPIKE_MULTIPLIER * avg:
            side = 1 if c["close"] > c["open"] else -1 if c["close"] < c["open"] else 0
            colour = {1: "green", -1: "red", 0: "doji"}[side]
            out.append(Alert(f"vol_{side}", f"🔊 Volume spike {c['volume'] / avg:.1f}× average ({colour} candle)",
                             side, 15))

    # 6. Gap up / down at the open
    prev_days = df[df["date"] < c["date"]]
    if first_candle and len(prev_days):
        pdc = prev_days["close"].iloc[-1]
        gap = (c["open"] - pdc) / pdc * 100
        if abs(gap) >= config.GAP_ALERT_PCT:
            word = "up" if gap > 0 else "down"
            out.append(Alert(f"gap_{word}", f"{'⏫' if gap > 0 else '⏬'} Gap {word} {gap:+.2f}% "
                             f"(open {px(c['open'])} vs prev close {px(pdc)})", 1 if gap > 0 else -1, None))

    # 7. 15-min opening range breakout
    orng = opening_range(today) if len(today) > 3 else None
    if orng:
        orh, orl = orng
        if _crossed_up(p["close"], orh, c["close"], orh):
            out.append(Alert("orb_up", f"🚀 Opening-range breakout above 15-min high {px(orh)}", 1, None))
        elif _crossed_down(p["close"], orl, c["close"], orl):
            out.append(Alert("orb_dn", f"🔻 Opening-range breakdown below 15-min low {px(orl)}", -1, None))

    # 8. Key level breaks (candle close through the level)
    for lv in levels:
        if p["close"] < lv.price <= c["close"]:
            out.append(Alert(f"lvl_up_{lv.price:.2f}", f"⬆️ Broke above <b>{escape(lv.label)}</b> {px(lv.price)}", 1, None))
        elif p["close"] > lv.price >= c["close"]:
            out.append(Alert(f"lvl_dn_{lv.price:.2f}", f"⬇️ Broke below <b>{escape(lv.label)}</b> {px(lv.price)}", -1, None))

    # 9. Candlestick patterns, only where they matter:
    #    bullish ones holding a support, bearish ones rejected at a resistance (or at an RSI extreme)
    zones = list(levels)
    if orng:
        zones += [Level(orng[0], "15-min high"), Level(orng[1], "15-min low")]
    if not np.isnan(c["vwap"]):
        zones.append(Level(float(c["vwap"]), "VWAP"))
    # "At a level" = the wick got within a quarter of a typical 5-min move (capped by the % setting)
    tol = min(c["close"] * config.PATTERN_LEVEL_PROXIMITY_PCT / 100, 0.25 * c["atr"])
    for name, bias in ind.candle_patterns(df, len(today)):
        if bias > 0:   # wick reached down to the level, close held above it
            near = [z for z in zones if z.price <= c["close"] and c["low"] <= z.price + tol]
            tip = c["low"]
        else:          # wick reached up to the level, close stayed below it
            near = [z for z in zones if z.price >= c["close"] and c["high"] >= z.price - tol]
            tip = c["high"]
        rsi_extreme = (bias > 0 and c["rsi"] <= 35) or (bias < 0 and c["rsi"] >= 65)
        if config.PATTERNS_NEAR_LEVELS_ONLY and not near and not rsi_extreme:
            continue
        if near:
            z = min(near, key=lambda z: abs(tip - z.price))
            where = f" at {'support' if bias > 0 else 'resistance'} {escape(z.label)} {px(z.price)}"
            key = f"pattern_{bias}_{z.label}"
        else:
            where = f" (RSI {c['rsi']:.0f})"
            key = f"pattern_{bias}_rsi"
        out.append(Alert(key, f"🕯️ <b>{name}</b>{where}", bias, 90))

    return out


def context_lines(c: pd.Series, levels: list[Level], index: bool, bias: int) -> list[str]:
    st_green = c["st_trend"] == 1
    above_ema = c["close"] > c["ema"]
    has_vwap = not index and not np.isnan(c["vwap"])
    above_vwap = has_vwap and c["close"] > c["vwap"]
    parts = [f"ST {'🟢' if st_green else '🔴'}",
             f"{'above' if above_ema else 'below'} {config.EMA_PERIOD}EMA"]
    if has_vwap:
        parts.append(f"{'above' if above_vwap else 'below'} VWAP")
    parts.append(f"RSI {c['rsi']:.0f}")
    lines = ["<i>" + " · ".join(parts) + "</i>"]

    up, dn = nearest(levels, c["close"])
    sr = []
    if up:
        sr.append(f"R: {px(up.price)} ({escape(up.label)})")
    if dn:
        sr.append(f"S: {px(dn.price)} ({escape(dn.label)})")
    if sr:
        lines.append("<i>Next " + " | ".join(sr) + "</i>")

    bull = st_green and above_ema and (above_vwap or not has_vwap) and c["rsi"] < config.RSI_OVERBOUGHT
    bear = (not st_green) and (not above_ema) and (not above_vwap or not has_vwap) and c["rsi"] > config.RSI_OVERSOLD
    if bias > 0 and bull:
        lines.append("⭐ <b>Trend aligned bullish</b> (Supertrend, EMA" + (", VWAP" if has_vwap else "") + ")")
    elif bias < 0 and bear:
        lines.append("⭐ <b>Trend aligned bearish</b> (Supertrend, EMA" + (", VWAP" if has_vwap else "") + ")")
    return lines


def format_message(name: str, c: pd.Series, alerts: list[Alert], levels: list[Level], index: bool) -> str:
    bias = sum(a.bias for a in alerts)
    head = "🟢" if bias > 0 else "🔴" if bias < 0 else "🟡"
    t = c.name.strftime("%H:%M")
    lines = [f"{head} <b>{escape(name)}</b>  {px(c['close'])}  <i>(5m candle {t})</i>"]
    lines += [f"• {a.text}" for a in alerts]
    lines += context_lines(c, levels, index, bias)
    return "\n".join(lines)


def snapshot(name: str, df: pd.DataFrame, levels: list[Level], index: bool) -> str:
    c = df.iloc[-1]
    st = "🟢 GREEN" if c["st_trend"] == 1 else "🔴 RED"
    lines = [f"<b>{escape(name)}</b>  {px(c['close'])}  <i>(5m candle {c.name.strftime('%d %b %H:%M')})</i>",
             f"Supertrend: {st} (SL {px(c['st_line'])})",
             f"{config.EMA_PERIOD} EMA: {px(c['ema'])} ({'above' if c['close'] > c['ema'] else 'below'})",
             f"RSI: {c['rsi']:.1f}"]
    if not index and not np.isnan(c["vwap"]):
        lines.append(f"VWAP: {px(c['vwap'])} ({'above' if c['close'] > c['vwap'] else 'below'})")
    today = df[df["date"] == c["date"]]
    orng = opening_range(today)
    if orng:
        lines.append(f"15-min range: {px(orng[1])} – {px(orng[0])}")
    up, dn = nearest(levels, c["close"])
    if up:
        lines.append(f"Next resistance: {px(up.price)} ({escape(up.label)})")
    if dn:
        lines.append(f"Next support: {px(dn.price)} ({escape(dn.label)})")
    return "\n".join(lines)


def levels_message(name: str, levels: list[Level], price: float | None) -> str:
    lines = [f"<b>Key levels: {escape(name)}</b>"]
    marked = price is None
    for lv in sorted(levels, key=lambda x: -x.price):
        if not marked and lv.price < price:
            lines.append(f"<b>▶ {px(price)}  (now)</b>")
            marked = True
        lines.append(f"{px(lv.price)}  {escape(lv.label)}")
    if not marked:
        lines.append(f"<b>▶ {px(price)}  (now)</b>")
    return "\n".join(lines)
