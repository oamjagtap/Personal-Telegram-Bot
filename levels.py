"""Daily key levels: previous day/week, pivots, and swing support/resistance zones."""
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class Level:
    price: float
    label: str


def _swing_zones(d: pd.DataFrame, ref: float, window: int = 3, tol: float = 0.006,
                 per_side: int = 3) -> list[Level]:
    """Clusters daily swing highs/lows touched 2+ times; nearest few above and below price."""
    highs, lows = d["high"].values, d["low"].values
    points = []
    for i in range(window, len(d) - window):
        if highs[i] == highs[i - window:i + window + 1].max():
            points.append(highs[i])
        if lows[i] == lows[i - window:i + window + 1].min():
            points.append(lows[i])
    points.sort()

    clusters: list[list[float]] = []
    for p in points:
        if clusters and p <= np.mean(clusters[-1]) * (1 + tol):
            clusters[-1].append(p)
        else:
            clusters.append([p])
    zones = [(float(np.mean(c)), len(c)) for c in clusters if len(c) >= 2]

    above = sorted((z for z in zones if z[0] > ref), key=lambda z: z[0])[:per_side]
    below = sorted((z for z in zones if z[0] < ref), key=lambda z: -z[0])[:per_side]
    return [Level(p, f"Daily S/R zone ({n} touches)") for p, n in above + below]


def _merge(levels: list[Level], tol: float = 0.0015) -> list[Level]:
    """Combines levels closer than 0.15% into one (e.g. 'PDH / R1')."""
    merged: list[Level] = []
    for lv in sorted(levels, key=lambda x: x.price):
        if merged and abs(lv.price - merged[-1].price) <= merged[-1].price * tol:
            last = merged[-1]
            merged[-1] = Level((last.price + lv.price) / 2, f"{last.label} / {lv.label}")
        else:
            merged.append(Level(lv.price, lv.label))
    return merged


def key_levels(daily: pd.DataFrame, today) -> list[Level]:
    """daily: columns open/high/low/close/date. Uses only days before `today`."""
    d = daily[daily["date"] < today]
    if len(d) < 2:
        return []
    last = d.iloc[-1]
    H, L, C = float(last["high"]), float(last["low"]), float(last["close"])
    P = (H + L + C) / 3
    levels = [
        Level(H, "Prev day high"), Level(L, "Prev day low"), Level(C, "Prev day close"),
        Level(P, "Pivot"), Level(2 * P - L, "R1"), Level(2 * P - H, "S1"),
        Level(P + (H - L), "R2"), Level(P - (H - L), "S2"),
    ]

    # Previous week high / low
    iso = pd.to_datetime(d["date"]).dt.isocalendar()
    weeks = (iso["year"] * 100 + iso["week"]).values
    t = pd.Timestamp(today).isocalendar()
    this_week = t[0] * 100 + t[1]
    if (weeks < this_week).any():
        last_week = d[weeks == weeks[weeks < this_week].max()]
        levels += [Level(float(last_week["high"].max()), "Prev week high"),
                   Level(float(last_week["low"].min()), "Prev week low")]

    levels += _swing_zones(d.tail(120), C)
    return _merge(levels)


def nearest(levels: list[Level], price: float) -> tuple[Level | None, Level | None]:
    """(next level above, next level below)."""
    above = [lv for lv in levels if lv.price > price]
    below = [lv for lv in levels if lv.price < price]
    return (min(above, key=lambda x: x.price) if above else None,
            max(below, key=lambda x: x.price) if below else None)
