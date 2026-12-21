"""Technical indicators and candlestick patterns (TradingView-compatible formulas)."""
import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI (same as TradingView)."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return 100 - 100 / (1 + gain / loss)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0):
    """Returns (trend, line). trend: 1 = green/up, -1 = red/down, 0 = not enough data."""
    a = atr(df, period).values
    hl2 = ((df["high"] + df["low"]) / 2).values
    close = df["close"].values
    n = len(df)
    up = np.full(n, np.nan)
    dn = np.full(n, np.nan)
    trend = np.zeros(n, dtype=int)

    for i in range(n):
        if np.isnan(a[i]):
            continue
        basic_up = hl2[i] - multiplier * a[i]
        basic_dn = hl2[i] + multiplier * a[i]
        if i == 0 or np.isnan(up[i - 1]):
            up[i], dn[i], trend[i] = basic_up, basic_dn, 1
            continue
        up[i] = max(basic_up, up[i - 1]) if close[i - 1] > up[i - 1] else basic_up
        dn[i] = min(basic_dn, dn[i - 1]) if close[i - 1] < dn[i - 1] else basic_dn
        if trend[i - 1] == -1 and close[i] > dn[i - 1]:
            trend[i] = 1
        elif trend[i - 1] == 1 and close[i] < up[i - 1]:
            trend[i] = -1
        else:
            trend[i] = trend[i - 1]

    line = np.where(trend == 1, up, dn)
    return pd.Series(trend, index=df.index), pd.Series(line, index=df.index)


def vwap(df: pd.DataFrame) -> pd.Series:
    """Intraday VWAP, reset every day. NaN when there is no volume (indices)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv = (tp * df["volume"]).groupby(df["date"]).cumsum()
    vol = df["volume"].groupby(df["date"]).cumsum()
    return (pv / vol.replace(0, np.nan))


def candle_patterns(df: pd.DataFrame, candles_today: int) -> list[tuple[str, int]]:
    """Patterns completed by the LAST candle. Returns [(name, +1 bullish / -1 bearish)].
    Multi-candle patterns only use today's candles (an overnight gap is not a pattern)."""
    if len(df) < 12 or candles_today < 2:
        return []
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    atr_now = df["atr"].iloc[-1]
    if np.isnan(atr_now) or atr_now <= 0:
        return []

    body = abs(c[-1] - o[-1])
    rng = h[-1] - l[-1]
    if rng <= 0:
        return []
    upper = h[-1] - max(o[-1], c[-1])
    lower = min(o[-1], c[-1]) - l[-1]
    avg_body = np.mean(np.abs(c[-11:-1] - o[-11:-1]))
    prior_down = c[-2] < c[-5]
    prior_up = c[-2] > c[-5]
    out = []

    # Hammer / Shooting star: long wick, small body at the other end, full-size candle
    if rng >= 1.0 * atr_now:
        if prior_down and lower >= 2 * body and lower >= 0.6 * rng and upper <= 0.15 * rng:
            out.append(("Hammer", 1))
        if prior_up and upper >= 2 * body and upper >= 0.6 * rng and lower <= 0.15 * rng:
            out.append(("Shooting Star", -1))

    # Engulfing
    prev_body = abs(c[-2] - o[-2])
    if body > prev_body and body >= avg_body:
        if prior_down and c[-2] < o[-2] and c[-1] > o[-1] and c[-1] >= o[-2] and o[-1] <= c[-2]:
            out.append(("Bullish Engulfing", 1))
        if prior_up and c[-2] > o[-2] and c[-1] < o[-1] and c[-1] <= o[-2] and o[-1] >= c[-2]:
            out.append(("Bearish Engulfing", -1))

    # Morning / Evening star (3 candles)
    b1 = c[-3] - o[-3]
    b2 = abs(c[-2] - o[-2])
    if candles_today >= 3 and abs(b1) >= avg_body and b2 <= 0.3 * abs(b1) and body >= 0.5 * abs(b1):
        mid1 = (o[-3] + c[-3]) / 2
        if b1 < 0 and c[-1] > o[-1] and c[-1] > mid1:
            out.append(("Morning Star", 1))
        if b1 > 0 and c[-1] < o[-1] and c[-1] < mid1:
            out.append(("Evening Star", -1))
    return out
