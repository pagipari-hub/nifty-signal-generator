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
        cases = [
            ("A_weighted_pressure", valid.weighted_pressure_pct > 0),
            ("B_equal_breadth", valid.breadth_pct > 50),
            ("C_pressure_and_breadth", (valid.weighted_pressure_pct > 0) & (valid.breadth_pct > 50)),
            ("D_pressure_breadth_acceleration", (valid.weighted_pressure_pct > 0) & (valid.breadth_pct > 50) & (valid.pressure_change_5m > 0)),
        ]
        for name, mask in cases:
            sample = valid[mask]
            if sample.empty:
                rows.append({"model": name, "horizon_min": horizon, "observations": 0,
                             "directional_accuracy_pct": None, "mean_forward_return_pct": None,
                             "median_forward_return_pct": None})
                continue
            rows.append({"model": name, "horizon_min": horizon, "observations": len(sample),
                         "directional_accuracy_pct": (sample[col] > 0).mean() * 100.0,
                         "mean_forward_return_pct": sample[col].mean(),
                         "median_forward_return_pct": sample[col].median()})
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
