# Nifty 50 constituent VWAP research

This is a research-only path. It is not imported by `main.py`, does not call the webhook, and cannot place orders.

## Inputs

1. `constituent_1m.csv`: long format, columns `timestamp,symbol,open,high,low,close,volume`.
2. `weights.csv`: either a 50-row single snapshot (`symbol,weight`) or date-effective snapshots (`symbol,weight,effective_date`) with exactly 50 unique symbols on every effective date. Date-effective snapshots must cover every candle session being tested. Source weights from official NSE Indices/Nifty Indices constituent files; do not hardcode Reliance or any other weight. A single snapshot is a proxy only and must not be presented as historical truth.
3. `nifty_1m.csv`: Nifty 50 spot one-minute candles, columns `timestamp,close`.

All timestamps must use a consistent timezone (prefer ISO-8601 with +05:30). Candle rows must represent completed one-minute bars. Volume-weighted typical price is used to approximate intraday VWAP from OHLCV; this is not exchange tick-level VWAP.

## Run

From the repository root:

```bash
python vwap_research/backtest.py --candles data/constituent_1m.csv --weights data/weights.csv --nifty data/nifty_1m.csv --out vwap_research/results
```

The engine resets VWAP per symbol and trading session. It calculates weight-normalized pressure, equal-weight breadth, weight-adjusted breadth and five-minute pressure change. It evaluates subsequent Nifty spot returns at 5/10/15/30 minutes. Rows with fewer than 45 constituents or less than 90% observed index weight are excluded.

The four comparisons are weighted pressure, equal-weight breadth, pressure plus breadth, and pressure plus breadth plus acceleration. Results are descriptive signal tests, not option P&L or a deployable trading rule. No thresholds are optimized on the 15-session sample.

## Data integrity gates

- Validate exactly 50 unique symbols and positive weights.
- Preserve official effective weights by date. The engine fails closed if a candle session has no matching dated snapshot. Static 50-row weights are allowed only as an explicitly labelled proxy.
- Reject duplicate symbol/timestamp candles and inspect missing-minute coverage before interpreting results.
- Do not forward-fill missing constituent candles into a live signal.
- Exclude the final horizon minutes of each session so forward returns never cross the close.
