"""Live Nifty 50 constituent capture using Angel One SmartAPI WebSocket V2.

Research only. Captures raw SNAP_QUOTE ticks and derives trade-tick one-minute OHLCV.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
    p.add_argument("--drive-sync-interval-seconds", type=int, default=300,
                   help="Periodic Google Drive snapshot interval (default: 300 seconds)")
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
    bias_fields = ["timestamp", "nifty50_spot_ltp", "nifty50_spot_timestamp", "constituents", "weight_coverage_pct", "weighted_pressure_pct", "breadth_pct", "weighted_breadth_pct", "pressure_change_5m_pct", "bias", "reason"]
    last_bias_snapshot = 0.0
    bias_snapshot_interval = 60.0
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
    index_quote = {"ltp": None, "timestamp": None}
    stopped = threading.Event()

    def periodic_drive_sync():
        """Upload consistent file snapshots every five minutes without blocking ticks."""
        if not (os.environ.get("GOOGLE_OAUTH_CLIENT_JSON") and os.environ.get("GOOGLE_DRIVE_TOKEN_JSON")):
            print("Periodic Drive sync disabled: OAuth secrets are not configured; final workflow upload remains enabled.", flush=True)
            return
        interval = max(60, int(args.drive_sync_interval_seconds))
        uploader = REPO_ROOT / "vwap_research" / "drive_upload.py"
        while not stopped.wait(interval):
            try:
                with tempfile.TemporaryDirectory(prefix=".vwap_drive_sync_", dir=str(out.parent)) as temp_dir:
                    snapshot_dir = Path(temp_dir) / "capture"
                    snapshot_dir.mkdir()
                    # Every writer uses this lock, so the copied CSVs are internally consistent.
                    with lock:
                        for source in (tick_path, bar_path, bias_path):
                            if source.exists():
                                shutil.copy2(source, snapshot_dir / source.name)
                    if not any(snapshot_dir.iterdir()):
                        continue
                    result = subprocess.run(
                        [sys.executable, str(uploader), str(snapshot_dir)],
                        cwd=str(REPO_ROOT), env=os.environ.copy(),
                        text=True, capture_output=True, check=True,
                        timeout=90,
                    )
                    print("PERIODIC DRIVE SYNC OK: " + result.stdout.strip(), flush=True)
            except Exception as exc:
                print(f"PERIODIC DRIVE SYNC FAILED (capture continues): {exc!r}", file=sys.stderr, flush=True)

    def flush_bar(key, bar):
        row = dict(bar)
        row["weight_effective_date"] = effective_date
        append_csv(bar_path, bar_fields, row)

    def on_data(wsapp, message):
        nonlocal last_bias_snapshot
        if stopped.is_set():
            return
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
                if symbol == "NIFTY50":
                    index_quote["ltp"] = round(ltp, 2)
                    index_quote["timestamp"] = stamp.isoformat()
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
                    index_time = dt.datetime.fromisoformat(index_quote["timestamp"]) if index_quote["timestamp"] else None
                    index_age = (stamp - index_time).total_seconds() if index_time else None
                    bias["nifty50_spot_ltp"] = index_quote["ltp"] if index_age is not None and 0 <= index_age <= 120 else None
                    bias["nifty50_spot_timestamp"] = index_quote["timestamp"] if bias["nifty50_spot_ltp"] is not None else None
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

    def stop_capture():
        """Stop accepting ticks and close the socket at the configured session end."""
        stopped.set()
        print(f"Capture deadline reached ({end.isoformat()}); closing WebSocket.", flush=True)
        try:
            sws.close_connection()
        except Exception as exc:
            print(f"WebSocket close request raised: {exc!r}", file=sys.stderr, flush=True)

    seconds = max(0, (end - dt.datetime.now(IST)).total_seconds())
    timer = threading.Timer(seconds, stop_capture)
    timer.daemon = True
    timer.start()
    sync_thread = threading.Thread(target=periodic_drive_sync, name="periodic-drive-sync", daemon=True)
    sync_thread.start()
    print(f"Starting live capture until {end.isoformat()} | weights effective {effective_date} | Drive sync every {args.drive_sync_interval_seconds}s", flush=True)
    try:
        sws.connect()
    finally:
        timer.cancel()
        stopped.set()
        # Drive sync subprocesses have a 90s hard timeout. Do not let a stuck
        # uploader hold the collector/job open indefinitely after market close.
        sync_thread.join(timeout=100)
        if sync_thread.is_alive():
            print("WARNING: Drive sync thread did not stop within 100s; continuing finalization.", file=sys.stderr, flush=True)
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
