"""Live Nifty 50 constituent capture using Angel One SmartAPI WebSocket V2.

Research only. Captures raw SNAP_QUOTE ticks and derives trade-tick one-minute OHLCV.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from .live_bias import LiveBias
except ImportError:  # direct script execution
    from live_bias import LiveBias

# When executed as `python vwap_research/live_collect.py`, Python puts the
# vwap_research directory (not the repository root) on sys.path. The shared
# Angel One client lives at the repository root, so add that root explicitly.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import angelone_client as ac
from SmartApi.smartWebSocketV2 import SmartWebSocketV2

IST = ZoneInfo("Asia/Kolkata")
INDEX_TOKEN = "99926000"
PRICE_DIVISOR = 100.0


def load_tokens(symbols):
    instruments = ac.download_instrument_master()
    wanted = {str(s).strip().upper() for s in symbols}
    found = {}
    for item in instruments:
        if item.get("exch_seg") != "NSE":
            continue
        raw = str(item.get("symbol", "")).upper()
        if raw.endswith("-EQ"):
            symbol = raw[:-3]
            if symbol in wanted and item.get("token"):
                found[symbol] = str(item["token"])
    missing = sorted(wanted - set(found))
    if missing:
        raise RuntimeError(f"Instrument master missing NSE cash tokens: {missing}")
    reverse = {token: symbol for symbol, token in found.items()}
    if INDEX_TOKEN in reverse:
        raise RuntimeError("Index token unexpectedly collides with a constituent token")
    reverse[INDEX_TOKEN] = "NIFTY50"
    if len(reverse) != 51:
        raise RuntimeError(f"Expected 51 unique tokens (50 shares + Nifty 50), got {len(reverse)}")
    return reverse


def wait_for_segment(start_hm: str, end_hm: str):
    now = dt.datetime.now(IST)
    start_t = dt.time.fromisoformat(start_hm)
    end_t = dt.time.fromisoformat(end_hm)
    start = dt.datetime.combine(now.date(), start_t, tzinfo=IST)
    end = dt.datetime.combine(now.date(), end_t, tzinfo=IST)
    if now < start:
        wait = (start - now).total_seconds()
        print(f"Waiting {wait:.0f}s until live capture starts at {start.isoformat()}", flush=True)
        time.sleep(wait)
        now = dt.datetime.now(IST)
    if now >= end:
        print(f"Capture segment already ended at {end.isoformat()}; no live connection opened.", flush=True)
        return None
    return end


def append_csv(path: Path, fieldnames, row):
    exists = path.exists() and path.stat().st_size > 0
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not exists:
            writer.writeheader()
        writer.writerow(row)
        f.flush()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--weights", required=True)
    p.add_argument("--out", default="vwap_research/live_output")
    p.add_argument("--start-time", default="09:15")
    p.add_argument("--end-time", default="12:15")
    args = p.parse_args()

    import pandas as pd
    weights = pd.read_csv(args.weights)
    if not {"symbol", "weight", "effective_date"}.issubset(weights.columns):
        raise SystemExit("Live run requires official dated weights: symbol,weight,effective_date")
    weights["symbol"] = weights.symbol.astype(str).str.strip().str.upper()
    weights["weight"] = pd.to_numeric(weights.weight, errors="raise")
    if len(weights) != 50 or weights.symbol.nunique() != 50:
        raise SystemExit("Expected exactly 50 unique Nifty 50 constituents in the selected snapshot")
    if (weights.weight <= 0).any():
        raise SystemExit("Weights must be positive")
    snapshot_dates = pd.to_datetime(weights.effective_date, errors="raise").dt.date.unique()
    if len(snapshot_dates) != 1:
        raise SystemExit("Live run must use one official effective-date snapshot")
    effective_date = snapshot_dates[0].isoformat()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    end = wait_for_segment(args.start_time, args.end_time)
    if end is None:
        return 0

    token_to_symbol = load_tokens(weights.symbol.tolist())
    session = ac._load_session_cache()
    if not session or not session.get("access_token") or not session.get("feed_token"):
        raise RuntimeError("Angel One login cache lacks access_token/feed_token after login_with_cache().")
    api_key = os.environ["ANGEL_API_KEY"]
    client_code = os.environ["ANGEL_CLIENT_CODE"]

    tick_path = out / "ticks.csv"
    bar_path = out / "candles_1m.csv"
    bias_path = out / "live_bias.csv"
    bias_engine = LiveBias(weights)
    bias_fields = ["timestamp", "constituents", "weight_coverage_pct", "weighted_pressure_pct", "breadth_pct", "weighted_breadth_pct", "pressure_change_5m_pct", "bias", "reason"]
    last_bias_snapshot = 0.0
    bias_snapshot_interval = 15.0
    tick_fields = ["exchange_timestamp", "timestamp_ist", "symbol", "token", "ltp", "volume_day", "volume_delta"]
    bar_fields = ["timestamp", "symbol", "open", "high", "low", "close", "volume", "weight_effective_date"]
    lock = threading.Lock()
    bars = {}
    previous_volume = {}
    # The afternoon job restores the morning artifact in the same output folder.
    # Seed cumulative VWAP and day-volume baselines so the session does not reset at 12:15.
    if tick_path.exists():
        with tick_path.open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                try:
                    seed_time = dt.datetime.fromisoformat(row["timestamp_ist"])
                    if seed_time.date() != dt.datetime.now(IST).date():
                        continue
                    seed_symbol = row["symbol"].strip().upper()
                    seed_token = row["token"]
                    bias_engine.update(
                        seed_symbol, seed_time, float(row["ltp"]),
                        int(row.get("volume_delta") or 0),
                    )
                    previous_volume[seed_token] = int(row.get("volume_day") or 0)
                except (KeyError, TypeError, ValueError):
                    continue
        print(f"Restored morning VWAP state from {tick_path}", flush=True)
    stats = {"ticks": 0, "last_log": 0.0, "symbols": set(), "errors": []}
    stopped = threading.Event()

    def flush_bar(key, bar):
        row = dict(bar)
        row["weight_effective_date"] = effective_date
        append_csv(bar_path, bar_fields, row)

    def on_data(wsapp, message):
        nonlocal last_bias_snapshot
        try:
            token = str(message.get("token", ""))
            symbol = token_to_symbol.get(token)
            if not symbol:
                return
            exchange_ms = int(message.get("exchange_timestamp") or 0)
            if not exchange_ms:
                return
            stamp = dt.datetime.fromtimestamp(exchange_ms / 1000, tz=dt.timezone.utc).astimezone(IST)
            if stamp.date() != dt.datetime.now(IST).date():
                return
            ltp = float(message.get("last_traded_price") or 0) / PRICE_DIVISOR
            if ltp <= 0:
                return
            volume_day = int(message.get("volume_trade_for_the_day") or 0)
            with lock:
                old_volume = previous_volume.get(token)
                delta = max(0, volume_day - old_volume) if old_volume is not None else 0
                previous_volume[token] = volume_day
                stats["ticks"] += 1
                stats["symbols"].add(symbol)
                bias_engine.update(symbol, stamp, ltp, delta)
                # Refresh bias repeatedly while the same WebSocket is streaming.
                # A single snapshot on the first tick of each minute can be incomplete
                # because constituent ticks arrive at different moments.
                now = time.time()
                if now - last_bias_snapshot >= bias_snapshot_interval:
                    bias = bias_engine.snapshot(stamp)
                    append_csv(bias_path, bias_fields, bias)
                    last_bias_snapshot = now
                    print(
                        "LIVE BIAS: "
                        f"{bias['bias']} | pressure={bias['weighted_pressure_pct']} "
                        f"| breadth={bias['breadth_pct']} "
                        f"| weighted_breadth={bias['weighted_breadth_pct']} "
                        f"| coverage={bias['constituents']}/50 "
                        f"({bias['weight_coverage_pct']:.1f}%) "
                        f"| 5m_change={bias['pressure_change_5m_pct']} "
                        f"| sampled={stamp.isoformat()}",
                        flush=True,
                    )
                append_csv(tick_path, tick_fields, {
                    "exchange_timestamp": exchange_ms,
                    "timestamp_ist": stamp.isoformat(),
                    "symbol": symbol,
                    "token": token,
                    "ltp": round(ltp, 4),
                    "volume_day": volume_day,
                    "volume_delta": delta,
                })
                minute = stamp.replace(second=0, microsecond=0).isoformat()
                key = (symbol, minute)
                if key not in bars:
                    bars[key] = {
                        "timestamp": minute, "symbol": symbol,
                        "open": ltp, "high": ltp, "low": ltp, "close": ltp,
                        "volume": delta,
                    }
                else:
                    b = bars[key]
                    b["high"] = max(b["high"], ltp)
                    b["low"] = min(b["low"], ltp)
                    b["close"] = ltp
                    b["volume"] += delta

                # Close older minutes for this symbol as soon as a later-minute tick arrives.
                stale = [k for k in bars if k[0] == symbol and k != key and k[1] < minute]
                for old_key in stale:
                    flush_bar(old_key, bars.pop(old_key))

                now = time.time()
                if now - stats["last_log"] >= 60:
                    stats["last_log"] = now
                    print(f"LIVE heartbeat: ticks={stats['ticks']} symbols_seen={len(stats['symbols'])}/51 last={symbol} {stamp.isoformat()}", flush=True)
        except Exception as exc:
            print(f"Tick processing error: {exc!r}", file=sys.stderr, flush=True)
            stats["errors"].append(repr(exc))

    sws = SmartWebSocketV2(
        session["access_token"], api_key, client_code, session["feed_token"],
        max_retry_attempt=10, retry_strategy=1, retry_delay=3,
        retry_multiplier=2, retry_duration=10,
    )

    def on_open(wsapp):
        print("Angel One WebSocket connected; subscribing to 50 NSE shares + Nifty 50 spot in SNAP_QUOTE mode.", flush=True)
        sws.subscribe("niftyvwap01", 3, [{"exchangeType": 1, "tokens": list(token_to_symbol.keys())}])

    def on_error(wsapp, error):
        print(f"WebSocket error: {error!r}", file=sys.stderr, flush=True)

    def on_close(wsapp):
        print("WebSocket closed.", flush=True)
        stopped.set()

    sws.on_open = on_open
    sws.on_data = on_data
    sws.on_error = on_error
    sws.on_close = on_close

    seconds = max(0, (end - dt.datetime.now(IST)).total_seconds())
    timer = threading.Timer(seconds, sws.close_connection)
    timer.daemon = True
    timer.start()
    print(f"Starting live capture until {end.isoformat()} | weights effective {effective_date}", flush=True)
    try:
        sws.connect()
    finally:
        timer.cancel()
        with lock:
            for key, bar in list(bars.items()):
                flush_bar(key, bar)
            bars.clear()
        summary = {
            "date_ist": dt.datetime.now(IST).date().isoformat(),
            "weights_effective_date": effective_date,
            "ticks": stats["ticks"],
            "symbols_seen": sorted(stats["symbols"]),
            "symbols_seen_count": len(stats["symbols"]),
            "tick_processing_errors": stats["errors"],
            "segment_end": end.isoformat(),
        }
        (out / f"live_status_{args.start_time.replace(':','')}_{args.end_time.replace(':','')}.json").write_text(
            json.dumps(summary, indent=2), encoding="utf-8"
        )
        print("LIVE CAPTURE SUMMARY: " + json.dumps(summary), flush=True)
        if stats["ticks"] == 0:
            raise RuntimeError("No live ticks received; refusing to report a successful capture.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
