"""Live, tick-driven Nifty 50 constituent VWAP bias calculation.

VWAP is estimated from Angel One SNAP_QUOTE last-traded-price and day-volume
increments. It is a live trade-volume proxy, not the exchange's official VWAP.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
import pandas as pd


class LiveBias:
    def __init__(self, weights: pd.DataFrame, min_constituents: int = 45,
                 min_weight_coverage: float = 0.90, max_quote_age_seconds: int = 120):
        required = {"symbol", "weight"}
        if not required.issubset(weights.columns):
            raise ValueError("weights must contain symbol,weight")
        w = weights[["symbol", "weight"]].copy()
        w["symbol"] = w.symbol.astype(str).str.strip().str.upper()
        w["weight"] = pd.to_numeric(w.weight, errors="raise")
        if len(w) != 50 or w.symbol.nunique() != 50 or (w.weight <= 0).any():
            raise ValueError("Live bias requires exactly 50 unique constituents with positive weights")
        self.weights = (w.set_index("symbol").weight / w.weight.sum()).to_dict()
        self.min_constituents = min_constituents
        self.min_weight_coverage = min_weight_coverage
        self.max_quote_age = max_quote_age_seconds
        self.volume = {s: 0.0 for s in self.weights}
        self.price_volume = {s: 0.0 for s in self.weights}
        self.latest = {}
        self.history = OrderedDict()

    def update(self, symbol: str, timestamp: datetime, ltp: float,
               volume_delta: int) -> None:
        symbol = symbol.strip().upper()
        if symbol not in self.weights or ltp <= 0:
            return
        self.latest[symbol] = (timestamp, float(ltp))
        delta = max(0, int(volume_delta))
        if delta:
            self.volume[symbol] += delta
            self.price_volume[symbol] += float(ltp) * delta

    def snapshot(self, timestamp: datetime) -> dict:
        observed = []
        for symbol, weight in self.weights.items():
            quote = self.latest.get(symbol)
            if not quote:
                continue
            quote_time, price = quote
            age = (timestamp - quote_time).total_seconds()
            if age < 0 or age > self.max_quote_age:
                continue
            volume = self.volume[symbol]
            if volume <= 0:
                continue
            vwap = self.price_volume[symbol] / volume
            if vwap <= 0:
                continue
            distance = (price / vwap - 1.0) * 100.0
            observed.append((symbol, weight, distance, price > vwap))

        coverage = sum(row[1] for row in observed)
        count = len(observed)
        result = {
            "timestamp": timestamp.isoformat(),
            "constituents": count,
            "weight_coverage_pct": coverage * 100.0,
            "weighted_pressure_pct": None,
            "breadth_pct": None,
            "weighted_breadth_pct": None,
            "pressure_change_5m_pct": None,
            "bias": "UNAVAILABLE",
            "reason": "Insufficient fresh, volume-qualified constituent coverage",
        }
        if count < self.min_constituents or coverage < self.min_weight_coverage:
            return result

        pressure = sum(w * distance for _, w, distance, _ in observed) / coverage
        breadth = sum(above for _, _, _, above in observed) / count * 100.0
        weighted_breadth = sum(w for _, w, _, above in observed if above) / coverage * 100.0
        result.update({
            "weighted_pressure_pct": pressure,
            "breadth_pct": breadth,
            "weighted_breadth_pct": weighted_breadth,
            "reason": "",
        })

        minute = timestamp.replace(second=0, microsecond=0)
        self.history[minute] = pressure
        while len(self.history) > 20:
            self.history.popitem(last=False)
        prior = self.history.get(minute - timedelta(minutes=5))
        if prior is not None:
            result["pressure_change_5m_pct"] = pressure - prior

        if pressure > 0 and breadth > 50 and weighted_breadth > 50:
            result["bias"] = "BULLISH"
        elif pressure < 0 and breadth < 50 and weighted_breadth < 50:
            result["bias"] = "BEARISH"
        else:
            result["bias"] = "MIXED"
        return result
