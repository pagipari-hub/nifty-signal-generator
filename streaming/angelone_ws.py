"""Thin, testable adapter around Angel One SmartAPI WebSocket V2.

The SDK owns the socket loop. This adapter owns token validation, subscription
formatting, and forwarding decoded ticks to the platform callback. Keep
callbacks lightweight; enqueue ticks for downstream processing.
"""
from __future__ import annotations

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


class AngelOneMarketStream:
    """Angel One SmartWebSocketV2 wrapper; no strategy or order logic here."""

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
        correlation_id: str = "optstream01",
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
        if len(correlation_id) > 10 or not correlation_id.isalnum():
            raise ValueError("correlation_id must be at most 10 alphanumeric characters")

        if websocket_factory is None:
            from SmartApi.smartWebSocketV2 import SmartWebSocketV2
            websocket_factory = SmartWebSocketV2

        self._client: WebSocketClient = websocket_factory(
            auth_token, api_key, client_code, feed_token
        )
        self._on_tick = on_tick
        self._on_error_callback = on_error
        self._correlation_id = correlation_id
        self._token_list = self._build_token_list(self.subscriptions)
        self._client.on_open = self._handle_open
        self._client.on_data = self._handle_data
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

    def _handle_open(self, wsapp) -> None:
        self._client.subscribe(
            self._correlation_id, self.SNAP_QUOTE_MODE, self._token_list
        )

    def _handle_data(self, wsapp, tick: dict) -> None:
        # Keep the broker's decoded payload intact. Unit scaling and timestamp
        # interpretation belong in a separately tested normalization layer.
        self._on_tick(tick)

    def _handle_error(self, wsapp, error) -> None:
        if self._on_error_callback is not None:
            self._on_error_callback(wsapp, error)

    def _handle_close(self, wsapp) -> None:
        return None

    def connect(self) -> None:
        self._client.connect()

    def close(self) -> None:
        self._client.close_connection()
