"""Reliable, testable adapter around Angel One SmartAPI WebSocket V2.

The SDK owns one socket connection at a time. This module owns bounded
reconnection, subscription replay on every open, tick freshness tracking,
and an optional bounded handoff buffer. It contains no strategy/order logic.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol


@dataclass(frozen=True)
class InstrumentSubscription:
    exchange_type: int
    token: str


class WebSocketClient(Protocol):
    on_open: Callable | None
    on_data: Callable | None
    on_error: Callable | None
    on_close: Callable | None

    def subscribe(self, correlation_id: str, mode: int, token_list: list[dict]) -> None: ...
    def connect(self) -> None: ...
    def close_connection(self) -> None: ...


class BoundedTickBuffer:
    """Thread-safe bounded tick handoff; overflow rejects the newest tick.

    Rejected ticks are counted, never silently overwritten. The consumer must
    monitor dropped_count and treat any non-zero value as a data-quality event.
    """

    def __init__(self, maxsize: int = 10_000) -> None:
        if not isinstance(maxsize, int) or maxsize <= 0:
            raise ValueError("maxsize must be a positive integer")
        self._queue: queue.Queue[dict] = queue.Queue(maxsize=maxsize)
        self.dropped_count = 0

    def put(self, tick: dict) -> bool:
        try:
            self._queue.put_nowait(tick)
            return True
        except queue.Full:
            self.dropped_count += 1
            return False

    def get(self, timeout: float | None = None) -> dict:
        return self._queue.get(timeout=timeout)

    def qsize(self) -> int:
        return self._queue.qsize()


class AngelOneMarketStream:
    """Angel One SmartWebSocketV2 wrapper with bounded lifecycle controls."""

    SNAP_QUOTE_MODE = 3

    def __init__(
        self,
        *,
        auth_token: str,
        api_key: str,
        client_code: str,
        feed_token: str,
        subscriptions: Iterable[InstrumentSubscription],
        on_tick: Callable[[dict], None],
        on_error: Callable[[object, object], None] | None = None,
        websocket_factory: Callable | None = None,
        correlation_id: str = "optstrm01",
        max_reconnect_attempts: int = 5,
        reconnect_base_delay: float = 1.0,
        reconnect_max_delay: float = 30.0,
        reconnect_multiplier: float = 2.0,
        jitter_fraction: float = 0.0,
        max_tick_age_seconds: float = 15.0,
        heartbeat_timeout_seconds: float = 35.0,
        heartbeat_check_interval_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        credentials = (auth_token, api_key, client_code, feed_token)
        if not all(isinstance(value, str) and value.strip() for value in credentials):
            raise ValueError("All Angel One WebSocket credentials are required")
        self.subscriptions = tuple(subscriptions)
        if not self.subscriptions:
            raise ValueError("At least one instrument subscription is required")
        for item in self.subscriptions:
            if not isinstance(item.exchange_type, int) or item.exchange_type <= 0:
                raise ValueError("exchange_type must be a positive integer")
            if not item.token or not str(item.token).strip():
                raise ValueError("instrument token is required")
        if not isinstance(correlation_id, str) or len(correlation_id) > 10 or not correlation_id.isalnum():
            raise ValueError("correlation_id must be at most 10 alphanumeric characters")
        if not isinstance(max_reconnect_attempts, int) or max_reconnect_attempts < 0:
            raise ValueError("max_reconnect_attempts must be a non-negative integer")
        if reconnect_base_delay < 0 or reconnect_max_delay < 0 or reconnect_multiplier < 1:
            raise ValueError("reconnect delays must be non-negative and multiplier >= 1")
        if max_tick_age_seconds <= 0:
            raise ValueError("max_tick_age_seconds must be positive")
        if heartbeat_timeout_seconds <= 0 or heartbeat_check_interval_seconds <= 0:
            raise ValueError("heartbeat timeout and check interval must be positive")
        if heartbeat_check_interval_seconds >= heartbeat_timeout_seconds:
            raise ValueError("heartbeat check interval must be shorter than timeout")
        if not 0 <= jitter_fraction <= 1:
            raise ValueError("jitter_fraction must be between 0 and 1")

        if websocket_factory is None:
            from SmartApi.smartWebSocketV2 import SmartWebSocketV2
            websocket_factory = SmartWebSocketV2

        # Disable the SDK's own retry loop. This class is the single owner of
        # reconnect policy, making attempts bounded and deterministic.
        self._client: WebSocketClient = websocket_factory(
            auth_token, api_key, client_code, feed_token, max_retry_attempt=0
        )
        self._on_tick = on_tick
        self._on_error_callback = on_error
        self._correlation_id = correlation_id
        self._token_list = self._build_token_list(self.subscriptions)
        self._max_reconnect_attempts = max_reconnect_attempts
        self._reconnect_base_delay = reconnect_base_delay
        self._reconnect_max_delay = reconnect_max_delay
        self._reconnect_multiplier = reconnect_multiplier
        self._jitter_fraction = jitter_fraction
        self._max_tick_age_seconds = max_tick_age_seconds
        self._heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self._heartbeat_check_interval_seconds = heartbeat_check_interval_seconds
        self._last_heartbeat_monotonic: float | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self._heartbeat_stop = threading.Event()
        self.heartbeat_timeout_count = 0
        self.heartbeat_pong_count = 0
        self.connection_open_count = 0
        self._sleep = sleep
        self._monotonic = monotonic
        self._jitter = jitter or (lambda upper: 0.0)
        self._stop = threading.Event()
        self._connected = False
        self._last_tick_monotonic: float | None = None
        self._last_error: object | None = None
        self.reconnect_count = 0
        self._client.on_open = self._handle_open
        self._client.on_data = self._handle_data
        # SmartWebSocketV2 passes websocket-client's transport-level pong
        # callback into WebSocketApp.run_forever(). Override the SDK callback
        # so ANY received WebSocket pong refreshes our watchdog; decoded
        # market-data packets are not heartbeat evidence.
        self._client._on_pong = self._handle_transport_pong
        self._client.on_error = self._handle_error
        self._client.on_close = self._handle_close

    @staticmethod
    def _build_token_list(items: Iterable[InstrumentSubscription]) -> list[dict]:
        grouped: dict[int, list[str]] = {}
        seen: set[tuple[int, str]] = set()
        for item in items:
            key = (item.exchange_type, str(item.token))
            if key in seen:
                continue
            seen.add(key)
            grouped.setdefault(item.exchange_type, []).append(str(item.token))
        return [
            {"exchangeType": exchange_type, "tokens": tokens}
            for exchange_type, tokens in sorted(grouped.items())
        ]

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def last_tick_age_seconds(self) -> float | None:
        if self._last_tick_monotonic is None:
            return None
        return max(0.0, self._monotonic() - self._last_tick_monotonic)

    def is_stale(self) -> bool:
        """True until the first tick, or when the latest tick exceeds its SLA."""
        age = self.last_tick_age_seconds
        return age is None or age > self._max_tick_age_seconds

    def _report_error(self, wsapp, error) -> None:
        if self._on_error_callback is not None:
            self._on_error_callback(wsapp, error)

    def _handle_open(self, wsapp) -> None:
        # Subscribe every time a socket opens; never rely on SDK-global
        # RESUBSCRIBE_FLAG/input_request_dict state surviving reconnects.
        try:
            self._client.subscribe(
                self._correlation_id, self.SNAP_QUOTE_MODE, self._token_list
            )
            self._connected = True
            self.connection_open_count += 1
            self._last_error = None
            self._last_heartbeat_monotonic = self._monotonic()
        except Exception as exc:
            self._connected = False
            self._last_error = exc
            self._report_error(wsapp, exc)
            raise

    def _handle_transport_pong(self, wsapp, payload) -> None:
        self.heartbeat_pong_count += 1
        self._last_heartbeat_monotonic = self._monotonic()

    def _check_heartbeat(self) -> bool:
        """Close a connected socket when protocol pong packets stop arriving."""
        if not self._connected or self._last_heartbeat_monotonic is None:
            return False
        age = self._monotonic() - self._last_heartbeat_monotonic
        if age <= self._heartbeat_timeout_seconds:
            return False
        self.heartbeat_timeout_count += 1
        self._connected = False
        self._last_error = TimeoutError(
            f"Angel One heartbeat timed out after {age:.1f}s"
        )
        self._report_error(self._client, self._last_error)
        self._client.close_connection()
        return True

    def _heartbeat_watchdog(self) -> None:
        while not self._heartbeat_stop.wait(self._heartbeat_check_interval_seconds):
            if self._stop.is_set():
                return
            self._check_heartbeat()

    def _start_heartbeat_watchdog(self) -> None:
        self._heartbeat_stop.clear()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_watchdog,
            name="angelone-ws-heartbeat",
            daemon=True,
        )
        self._heartbeat_thread.start()

    def _stop_heartbeat_watchdog(self) -> None:
        self._heartbeat_stop.set()
        thread = self._heartbeat_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self._heartbeat_check_interval_seconds * 2))
        self._heartbeat_thread = None

    def _handle_data(self, wsapp, tick: dict) -> None:
        self._last_tick_monotonic = self._monotonic()
        self._on_tick(tick)

    def _handle_error(self, wsapp, error) -> None:
        self._connected = False
        self._last_error = error
        self._report_error(wsapp, error)

    def _handle_close(self, wsapp, *args) -> None:
        self._connected = False

    def connect(self) -> None:
        """Run the socket and reconnect at most max_reconnect_attempts times.

        SmartWebSocketV2.connect() blocks until its socket exits. A normal
        unexpected close is retried too; close() stops the supervisor.
        """
        self._stop.clear()
        self._start_heartbeat_watchdog()
        retries = 0
        try:
            while not self._stop.is_set():
                try:
                    self._client.connect()
                except Exception as exc:
                    self._connected = False
                    self._last_error = exc
                    self._report_error(self._client, exc)

                if self._stop.is_set():
                    break
                if retries >= self._max_reconnect_attempts:
                    break

                retries += 1
                self.reconnect_count += 1
                delay = min(
                    self._reconnect_base_delay * (self._reconnect_multiplier ** (retries - 1)),
                    self._reconnect_max_delay,
                )
                if self._jitter_fraction:
                    delay += self._jitter(delay * self._jitter_fraction)
                self._sleep(max(0.0, delay))
        finally:
            self._stop_heartbeat_watchdog()

    def close(self) -> None:
        """Stop reconnecting and close the active SDK socket, if any."""
        self._stop.set()
        self._heartbeat_stop.set()
        self._connected = False
        self._client.close_connection()
