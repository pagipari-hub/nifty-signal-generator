"""Market-data-only Angel One WebSocket soak runner.

Credentials are read from the same environment variables as angelone_client.py.
No order APIs are imported or called.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from angelone_client import login_with_cache
from streaming.angelone_ws import (
    AngelOneMarketStream,
    BoundedTickBuffer,
    InstrumentSubscription,
)


def parse_subscriptions(raw: str):
    values = json.loads(raw)
    if not isinstance(values, list) or not values:
        raise ValueError("ANGEL_WS_SUBSCRIPTIONS must be a non-empty JSON list")
    subscriptions = []
    symbols = []
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("Each subscription must be a JSON object")
        exchange_type = int(item["exchange_type"])
        token = str(item["token"]).strip()
        symbol = str(item["symbol"]).strip()
        if not token or not symbol:
            raise ValueError("Each subscription requires token and symbol")
        subscriptions.append(InstrumentSubscription(exchange_type, token))
        symbols.append(symbol)
    return subscriptions, sorted(set(symbols))


def main() -> int:
    duration = int(os.environ.get("ANGEL_WS_SOAK_SECONDS", "5400"))
    capacity = int(os.environ.get("ANGEL_WS_BUFFER_CAPACITY", "50000"))
    max_reconnects = int(os.environ.get("ANGEL_WS_MAX_RECONNECTS", "5"))
    min_ticks = int(os.environ.get("ANGEL_WS_MIN_TICKS", "100"))
    if duration <= 0 or capacity <= 0 or max_reconnects < 0 or min_ticks < 1:
        raise ValueError("Duration/capacity/minimum ticks must be positive and reconnects non-negative")

    subscriptions, symbols = parse_subscriptions(os.environ["ANGEL_WS_SUBSCRIPTIONS"])
    # Authentication uses the repository's established session flow. Tokens
    # are never printed or included in the report.
    smart_api = login_with_cache()
    auth_token = getattr(smart_api, "access_token", None)
    feed_token = smart_api.getfeedToken()
    api_key = os.environ["ANGEL_API_KEY"]
    client_code = os.environ["ANGEL_CLIENT_CODE"]
    if not auth_token or not feed_token:
        raise RuntimeError("Angel One session did not provide WebSocket tokens")

    buffer = BoundedTickBuffer(maxsize=capacity)
    stop_consumer = threading.Event()
    metrics = {"ticks_received": 0, "ticks_consumed": 0, "buffer_high_water": 0}
    metrics_lock = threading.Lock()
    monotonic_started = time.monotonic()

    def receive_tick(tick):
        if not buffer.put(tick):
            return
        with metrics_lock:
            metrics["ticks_received"] += 1
            metrics["buffer_high_water"] = max(
                metrics["buffer_high_water"], buffer.qsize()
            )

    def consume():
        while not stop_consumer.is_set() or buffer.qsize():
            try:
                buffer.get(timeout=0.25)
                with metrics_lock:
                    metrics["ticks_consumed"] += 1
            except queue.Empty:
                continue

    stream = AngelOneMarketStream(
        auth_token=auth_token,
        api_key=api_key,
        client_code=client_code,
        feed_token=feed_token,
        subscriptions=subscriptions,
        on_tick=receive_tick,
        max_reconnect_attempts=max_reconnects,
    )

    started_at = datetime.now(timezone.utc)
    stop_requested = threading.Event()

    def request_stop(signum, frame):
        stop_requested.set()
        stream.close()

    previous_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[sig] = signal.signal(sig, request_stop)

    consumer = threading.Thread(target=consume, name="soak-buffer-consumer", daemon=True)
    connector = threading.Thread(target=stream.connect, name="angelone-soak-stream", daemon=True)
    consumer.start()
    connector.start()
    deadline = time.monotonic() + duration
    try:
        while time.monotonic() < deadline and connector.is_alive() and not stop_requested.is_set():
            time.sleep(1)
    finally:
        stream.close()
        connector.join(timeout=10)
        stop_consumer.set()
        consumer.join(timeout=5)
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)

    ended_at = datetime.now(timezone.utc)
    report = {
        "started_at_utc": started_at.isoformat(),
        "ended_at_utc": ended_at.isoformat(),
        "requested_duration_seconds": duration,
        "actual_duration_seconds": round(time.monotonic() - monotonic_started, 2),
        "sdk_version": "smartapi-python==1.5.5",
        "symbols": symbols,
        "ticks_received_into_buffer": metrics["ticks_received"],
        "ticks_consumed_from_buffer": metrics["ticks_consumed"],
        "ticks_per_minute": round(metrics["ticks_received"] / max(1.0, report_duration := (time.monotonic() - monotonic_started)) * 60, 2),
        "minimum_required_ticks": min_ticks,
        "websocket_pong_count": stream.heartbeat_pong_count,
        "connection_open_count": stream.connection_open_count,
        "reconnect_count": stream.reconnect_count,
        "heartbeat_timeout_count": stream.heartbeat_timeout_count,
        "buffer_capacity": capacity,
        "buffer_high_water_mark": metrics["buffer_high_water"],
        "dropped_tick_count": buffer.dropped_count,
        "connector_thread_stopped": not connector.is_alive(),
        "consumer_thread_stopped": not consumer.is_alive(),
        "market_data_only": True,
    }
    output = Path(os.environ.get("ANGEL_WS_SOAK_REPORT", "angelone_ws_soak_report.json"))
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    # A successful run requires full duration, at least one connection,
    # protocol heartbeat evidence, no drops, and clean thread shutdown.
    passed = (
        report["actual_duration_seconds"] >= duration * 0.95
        and report["connection_open_count"] >= 1
        and report["websocket_pong_count"] > 0
        and report["ticks_received_into_buffer"] >= min_ticks
        and report["ticks_consumed_from_buffer"] == report["ticks_received_into_buffer"]
        and report["dropped_tick_count"] == 0
        and report["connector_thread_stopped"]
        and report["consumer_thread_stopped"]
    )
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
