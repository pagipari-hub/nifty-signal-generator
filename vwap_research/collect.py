"""Collect one-minute NSE cash/index candles for offline VWAP research.

Requires the repository's existing Angel One secrets. Research-only: no orders/webhooks.
"""
from __future__ import annotations
import argparse
import datetime as dt
import sys
from pathlib import Path
import pandas as pd
import angelone_client as ac

INDEX_TOKEN = "99926000"  # Nifty 50 spot token already used by this repository


def _instrument_tokens(instruments, symbols):
    by_symbol = {}
    wanted = {str(s).strip().upper() for s in symbols}
    for item in instruments:
        symbol = str(item.get("symbol", "")).upper()
        if item.get("exch_seg") == "NSE" and symbol.endswith("-EQ"):
            base = symbol[:-3]
            if base in wanted and item.get("token"):
                by_symbol[base] = str(item["token"])
    missing = sorted(wanted - set(by_symbol))
    if missing:
        raise ValueError(f"No NSE cash instrument token found for: {missing}")
    return by_symbol


def _fetch_one_minute(smart_api, exchange, token, start, end, label):
    params = {"exchange": exchange, "symboltoken": str(token),
              "interval": "ONE_MINUTE",
              "fromdate": start.strftime("%Y-%m-%d %H:%M"),
              "todate": end.strftime("%Y-%m-%d %H:%M")}
    import time
    time.sleep(ac.PRE_CALL_DELAY_SECONDS)
    response = ac._call_with_retry(label, lambda: smart_api.getCandleData(params))
    if not response or response.get("status") is not True:
        raise RuntimeError(f"Angel One returned unsuccessful response for {label}: {response}")
    rows = response.get("data") or []
    return [{"timestamp": row[0], "open": row[1], "high": row[2],
             "low": row[3], "close": row[4], "volume": row[5]}
            for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", required=True, help="CSV: symbol,weight (exactly 50 current constituents)")
    parser.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="End date YYYY-MM-DD; range must be <= 30 calendar days")
    parser.add_argument("--out", default="vwap_research/data")
    args = parser.parse_args()
    start_date = dt.date.fromisoformat(args.start); end_date = dt.date.fromisoformat(args.end)
    if end_date < start_date or (end_date - start_date).days > 29:
        raise SystemExit("Angel One ONE_MINUTE history window must be chronological and <=30 calendar days")
    weights = pd.read_csv(args.weights)
    if not {"symbol", "weight"}.issubset(weights.columns):
        raise SystemExit("Weights file must contain symbol,weight columns")
    weights["symbol"] = weights.symbol.astype(str).str.strip().str.upper()
    weights["weight"] = pd.to_numeric(weights.weight, errors="raise")
    if "effective_date" in weights.columns:
        weights["effective_date"] = pd.to_datetime(weights.effective_date, errors="raise").dt.date.astype(str)
        if weights.duplicated(["effective_date", "symbol"]).any():
            raise SystemExit("Weights file contains duplicate symbols within an effective_date")
        counts = weights.groupby("effective_date").symbol.nunique()
        if not counts.eq(50).all():
            raise SystemExit("Every effective_date snapshot must contain exactly 50 unique symbols")
    elif len(weights) != 50 or weights.symbol.nunique() != 50:
        raise SystemExit("Static weights file must contain exactly 50 unique symbols")
    symbols = sorted(weights.symbol.unique().tolist())
    start = dt.datetime.combine(start_date, dt.time(9, 15))
    end = dt.datetime.combine(end_date, dt.time(15, 30))
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)

    smart_api = ac.login_with_cache()
    instruments = ac.download_instrument_master()
    tokens = _instrument_tokens(instruments, symbols)
    all_rows = []
    for number, symbol in enumerate(symbols, 1):
        print(f"[{number}/50] Fetching {symbol} one-minute candles...")
        rows = _fetch_one_minute(smart_api, "NSE", tokens[symbol], start, end, symbol)
        for row in rows:
            row["symbol"] = symbol
        all_rows.extend(rows)
        if not rows:
            print(f"WARNING: no candles returned for {symbol}", file=sys.stderr)
    if not all_rows:
        raise SystemExit("No constituent candles returned; refusing to write an empty dataset")
    candles = pd.DataFrame(all_rows)
    candles.to_csv(out / "constituent_1m.csv", index=False)

    print("Fetching Nifty 50 spot one-minute candles...")
    index_rows = _fetch_one_minute(smart_api, "NSE", INDEX_TOKEN, start, end, "NIFTY50")
    if not index_rows:
        raise SystemExit("No Nifty 50 spot candles returned")
    pd.DataFrame(index_rows)[["timestamp", "close"]].to_csv(out / "nifty_1m.csv", index=False)
    weights.to_csv(out / "weights_used.csv", index=False)
    print(f"Collected {len(candles):,} constituent rows and {len(index_rows):,} Nifty rows in {out}")

if __name__ == "__main__":
    main()
