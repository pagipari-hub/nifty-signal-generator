"""Pure calculations for Nifty 50 constituent VWAP pressure research.

Input candles are one-minute OHLCV rows. VWAP resets at each NSE session.
No live-trading or webhook dependencies are imported here.
"""
from __future__ import annotations

import pandas as pd

REQUIRED_CANDLE_COLUMNS = {"timestamp", "symbol", "high", "low", "close", "volume"}


def build_pressure_frame(candles: pd.DataFrame, weights: pd.DataFrame,
                         min_constituents: int = 45,
                         min_weight_coverage: float = 0.90) -> pd.DataFrame:
    """Return one row per minute with weighted pressure and breadth.

    weights columns: symbol, weight (percentage or any positive scale).
    VWAP uses cumulative typical-price * volume within each symbol/session.
    Pressure is the weighted mean of percentage distance from VWAP,
    renormalized over constituents observed at that timestamp.
    """
    missing = REQUIRED_CANDLE_COLUMNS - set(candles.columns)
    if missing:
        raise ValueError(f"Candle data missing columns: {sorted(missing)}")
    if not {"symbol", "weight"}.issubset(weights.columns):
        raise ValueError("Weights must contain symbol,weight columns")
    w = weights[["symbol", "weight"]].copy()
    w["symbol"] = w["symbol"].astype(str).str.strip().str.upper()
    w["weight"] = pd.to_numeric(w["weight"], errors="raise")
    if w.symbol.duplicated().any() or (w.weight <= 0).any() or len(w) != 50:
        raise ValueError("Expected exactly 50 unique constituents with positive weights")
    w["normalized_weight"] = w.weight / w.weight.sum()

    df = candles.copy()
    df["symbol"] = df.symbol.astype(str).str.strip().str.upper()
    df["timestamp"] = pd.to_datetime(df.timestamp, errors="raise")
    for col in ("high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="raise")
    df = df[df.symbol.isin(set(w.symbol))].copy()
    if df.duplicated(["symbol", "timestamp"]).any():
        raise ValueError("Duplicate symbol/timestamp candle rows detected")
    if df.empty:
        raise ValueError("No candle symbols match the 50-constituent weights file")
    df["session"] = df.timestamp.dt.date
    df = df.sort_values(["symbol", "timestamp"])
    typical = (df.high + df.low + df.close) / 3.0
    group = df.groupby(["symbol", "session"], sort=False)
    df["cum_volume"] = group.volume.cumsum()
    df["cum_tp_volume"] = (typical * df.volume).groupby([df.symbol, df.session]).cumsum()
    df["vwap"] = df.cum_tp_volume / df.cum_volume.where(df.cum_volume > 0)
    df["distance_pct"] = (df.close / df.vwap - 1.0) * 100.0
    df = df.merge(w[["symbol", "normalized_weight"]], on="symbol", how="left", validate="many_to_one")
    df["weighted_distance"] = df.distance_pct * df.normalized_weight
    df["above_vwap"] = (df.close > df.vwap).astype(float)
    df["weighted_above"] = df.above_vwap * df.normalized_weight

    rows = []
    for timestamp, part in df.groupby("timestamp", sort=True):
        valid = part.dropna(subset=["distance_pct", "normalized_weight"])
        observed_weight = valid.normalized_weight.sum()
        count = valid.symbol.nunique()
        if count < min_constituents or observed_weight < min_weight_coverage:
            continue
        pressure = valid.weighted_distance.sum() / observed_weight
        breadth = valid.above_vwap.mean() * 100.0
        weighted_breadth = valid.weighted_above.sum() / observed_weight * 100.0
        rows.append({"timestamp": timestamp, "session": timestamp.date(),
                     "constituents": count, "weight_coverage": observed_weight,
                     "weighted_pressure_pct": pressure,
                     "breadth_pct": breadth,
                     "weighted_breadth_pct": weighted_breadth})
    result = pd.DataFrame(rows)
    if result.empty:
        return result
    result = result.sort_values("timestamp").reset_index(drop=True)
    pressure_lookup = result.set_index("timestamp")["weighted_pressure_pct"]
    prior = result["timestamp"] - pd.Timedelta(minutes=5)
    result["pressure_change_5m"] = prior.map(pressure_lookup)
    result["pressure_change_5m"] = result["weighted_pressure_pct"] - result["pressure_change_5m"]
    return result


def add_forward_returns(pressure: pd.DataFrame, nifty: pd.DataFrame,
                        horizons=(5, 10, 15, 30)) -> pd.DataFrame:
    """Attach same-session forward Nifty spot returns at minute horizons."""
    if not {"timestamp", "close"}.issubset(nifty.columns):
        raise ValueError("Nifty data must contain timestamp,close columns")
    idx = nifty[["timestamp", "close"]].copy()
    idx["timestamp"] = pd.to_datetime(idx.timestamp, errors="raise")
    idx["session"] = idx.timestamp.dt.date
    idx = idx.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
    out = pressure.copy()
    out["timestamp"] = pd.to_datetime(out.timestamp)
    out["session"] = pd.to_datetime(out.timestamp).dt.date
    base = idx.set_index("timestamp")["close"]
    out["nifty_close"] = out.timestamp.map(base)
    for horizon in horizons:
        future = idx.copy()
        future["timestamp"] = future.timestamp - pd.Timedelta(minutes=horizon)
        lookup = future.set_index("timestamp")["close"]
        out[f"fwd_{horizon}m_pct"] = (out.timestamp.map(lookup) / out.nifty_close - 1.0) * 100.0
    return out
