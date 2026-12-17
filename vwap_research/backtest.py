"""Run the constituent VWAP research backtest on local CSV datasets."""
from __future__ import annotations
import argparse
from pathlib import Path
import pandas as pd
try:
    from .engine import build_pressure_frame, add_forward_returns
except ImportError:  # direct script execution from the repository root
    from engine import build_pressure_frame, add_forward_returns


def summarize(frame: pd.DataFrame, horizons=(5, 10, 15, 30)) -> pd.DataFrame:
    rows = []
    for horizon in horizons:
        col = f"fwd_{horizon}m_pct"
        valid = frame.dropna(subset=["weighted_pressure_pct", "breadth_pct", col]).copy()
        pressure_dir = valid.weighted_pressure_pct.apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
        breadth_dir = (valid.breadth_pct - 50).apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
        acceleration_dir = valid.pressure_change_5m.apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
        cases = [
            ("A_weighted_pressure", pressure_dir),
            ("B_equal_breadth", breadth_dir),
            ("C_pressure_and_breadth_agree", pressure_dir.where(pressure_dir == breadth_dir, 0)),
            ("D_agreement_plus_acceleration", pressure_dir.where((pressure_dir == breadth_dir) & (pressure_dir == acceleration_dir), 0)),
        ]
        for name, direction in cases:
            sample = valid.loc[direction != 0].copy()
            signed_direction = direction.loc[direction != 0]
            if sample.empty:
                rows.append({"model": name, "horizon_min": horizon, "observations": 0,
                             "directional_accuracy_pct": None, "mean_signed_return_pct": None,
                             "median_signed_return_pct": None})
                continue
            signed_returns = sample[col] * signed_direction
            rows.append({"model": name, "horizon_min": horizon, "observations": len(sample),
                         "directional_accuracy_pct": (signed_returns > 0).mean() * 100.0,
                         "mean_signed_return_pct": signed_returns.mean(),
                         "median_signed_return_pct": signed_returns.median()})
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", required=True, help="Long-format one-minute constituent OHLCV CSV")
    parser.add_argument("--weights", required=True, help="CSV with symbol,weight for all 50 constituents")
    parser.add_argument("--nifty", required=True, help="Nifty spot one-minute CSV with timestamp,close")
    parser.add_argument("--out", default="vwap_research/results")
    args = parser.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    pressure = build_pressure_frame(pd.read_csv(args.candles), pd.read_csv(args.weights))
    if pressure.empty:
        raise SystemExit("No timestamps met constituent-count and weight-coverage requirements")
    enriched = add_forward_returns(pressure, pd.read_csv(args.nifty))
    report = summarize(enriched)
    enriched.to_csv(out / "minute_signals.csv", index=False)
    report.to_csv(out / "summary.csv", index=False)
    print(report.to_string(index=False))
    print(f"Saved minute signals and summary under {out}")

if __name__ == "__main__":
    main()
