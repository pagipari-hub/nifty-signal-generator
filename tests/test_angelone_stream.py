import pytest

from streaming.angelone_ws import (
    AngelOneMarketStream,
    BoundedTickBuffer,
    InstrumentSubscription,
)


class FakeSocket:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.subscriptions = []
        self.on_open = None
        self.on_data = None
        self.on_error = None
        self.on_close = None
        self.connect_calls = 0
        self.closed = False
        self.connect_hook = None

    def subscribe(self, correlation_id, mode, token_list):
        self.subscriptions.append((correlation_id, mode, token_list))

    def connect(self):
        self.connect_calls += 1
        self.on_open(self)
        if self.connect_hook:
            self.connect_hook(self)

    def close_connection(self):
        self.closed = True


def make_stream(**overrides):
    ticks, clients, errors = [], [], []

    def factory(*args, **kwargs):
        client = FakeSocket(*args, **kwargs)
        clients.append(client)
        return client

    options = dict(
        auth_token="jwt",
        api_key="key",
        client_code="client",
        feed_token="feed",
        subscriptions=[
            InstrumentSubscription(2, "100"),
            InstrumentSubscription(2, "100"),
            InstrumentSubscription(2, "200"),
            InstrumentSubscription(1, "26000"),
        ],
        on_tick=ticks.append,
        on_error=lambda ws, error: errors.append(error),
        websocket_factory=factory,
        sleep=lambda delay: None,
        max_reconnect_attempts=0,
    )
    options.update(overrides)
    stream = AngelOneMarketStream(**options)
    return stream, ticks, clients, errors


def test_stream_groups_deduplicates_and_subscribes_on_open():
    stream, ticks, clients, _ = make_stream()
    stream.connect()

    assert clients[0].subscriptions == [
        ("optstrm01", 3, [
            {"exchangeType": 1, "tokens": ["26000"]},
            {"exchangeType": 2, "tokens": ["100", "200"]},
        ])
    ]
    payload = {"token": "100", "last_traded_price": 12345}
    clients[0].on_data(clients[0], payload)
    assert ticks == [payload]
    assert clients[0].kwargs["max_retry_attempt"] == 0


def test_unexpected_close_reconnects_and_replays_subscriptions():
    stream, _, clients, _ = make_stream(max_reconnect_attempts=2)

    def close_after_first_open(client):
        if client.connect_calls == 1:
            client.on_close(client)
        else:
            stream.close()

    clients_hook = []
    # The factory is invoked once; emulate successive socket lifecycles.
    stream._client.connect_hook = close_after_first_open
    stream.connect()

    assert stream.reconnect_count == 1
    assert len(stream._client.subscriptions) == 2
    assert stream._client.connect_calls == 2


def test_reconnect_attempts_are_bounded_and_backoff_is_capped():
    delays = []
    stream, _, clients, _ = make_stream(
        max_reconnect_attempts=3,
        reconnect_base_delay=2,
        reconnect_multiplier=3,
        reconnect_max_delay=5,
        sleep=delays.append,
    )
    stream.connect()
    assert clients[0].connect_calls == 4
    assert delays == [2, 5, 5]
    assert stream.reconnect_count == 3


def test_tick_freshness_uses_monotonic_clock():
    now = [100.0]
    stream, _, clients, _ = make_stream(
        monotonic=lambda: now[0], max_tick_age_seconds=10
    )
    assert stream.is_stale()
    stream._client.on_data(stream._client, {"token": "100"})
    assert not stream.is_stale()
    now[0] = 110.1
    assert stream.is_stale()
    assert stream.last_tick_age_seconds == pytest.approx(10.1)


def test_close_stops_reconnect_supervisor():
    stream, _, clients, _ = make_stream(max_reconnect_attempts=5)

    def stop_on_first_open(client):
        stream.close()

    stream._client.connect_hook = stop_on_first_open
    stream.connect()
    assert clients[0].connect_calls == 1
    assert clients[0].closed


def test_stream_requires_credentials_and_subscription():
    factory = lambda *args, **kwargs: FakeSocket(*args, **kwargs)
    base = dict(
        auth_token="jwt", api_key="key", client_code="client", feed_token="feed",
        subscriptions=[InstrumentSubscription(2, "100")],
        on_tick=lambda tick: None, websocket_factory=factory,
    )
    with pytest.raises(ValueError):
        AngelOneMarketStream(**{**base, "auth_token": ""})
    with pytest.raises(ValueError):
        AngelOneMarketStream(**{**base, "subscriptions": []})


def test_bounded_tick_buffer_rejects_newest_and_counts_overflow():
    buffer = BoundedTickBuffer(maxsize=1)
    first, second = {"token": "1"}, {"token": "2"}
    assert buffer.put(first)
    assert not buffer.put(second)
    assert buffer.dropped_count == 1
    assert buffer.qsize() == 1
    assert buffer.get() == first


def test_bounded_tick_buffer_validates_capacity():
    with pytest.raises(ValueError):
        BoundedTickBuffer(maxsize=0)


def test_protocol_pong_refreshes_heartbeat_and_market_ticks_do_not():
    now = [100.0]
    stream, _, clients, _ = make_stream(
        monotonic=lambda: now[0],
        heartbeat_timeout_seconds=20,
        heartbeat_check_interval_seconds=1,
    )
    stream._client.on_open(stream._client)
    now[0] = 119.0
    # A market tick is not a heartbeat acknowledgement.
    stream._client.on_data(stream._client, {"token": "100"})
    assert not stream._check_heartbeat()
    now[0] = 121.0
    assert stream._check_heartbeat()
    assert stream.heartbeat_timeout_count == 1
    assert clients[0].closed


def test_protocol_pong_keeps_quiet_instrument_connection_healthy():
    now = [100.0]
    stream, _, clients, _ = make_stream(
        monotonic=lambda: now[0],
        heartbeat_timeout_seconds=20,
        heartbeat_check_interval_seconds=1,
    )
    stream._client.on_open(stream._client)
    now[0] = 115.0
    stream._client._on_pong(stream._client, b"")
    now[0] = 130.0
    assert not stream._check_heartbeat()
    assert stream.heartbeat_timeout_count == 0
    assert not clients[0].closed

def test_pinned_smartapi_sdk_uses_websocket_client_pong_callback():
    from SmartApi.smartWebSocketV2 import SmartWebSocketV2

    stream, _, _, _ = make_stream(websocket_factory=SmartWebSocketV2)
    now = [100.0]
    stream._monotonic = lambda: now[0]
    stream._connected = True
    stream._last_heartbeat_monotonic = 100.0
    now[0] = 115.0

    # The pinned SDK passes its _on_pong callback to websocket-client's
    # WebSocketApp. The wrapper replaces it with the watchdog callback.
    stream._client._on_pong(stream._client, b"")
    assert stream.heartbeat_pong_count == 1
    assert stream._last_heartbeat_monotonic == 115.0


def test_heartbeat_timeout_enters_bounded_reconnect_and_replays_subscriptions():
    now = [100.0]
    stream, _, clients, _ = make_stream(
        monotonic=lambda: now[0],
        heartbeat_timeout_seconds=20,
        heartbeat_check_interval_seconds=1,
        max_reconnect_attempts=1,
    )

    def lose_heartbeat_then_recover(client):
        if client.connect_calls == 1:
            now[0] = 121.0
            assert stream._check_heartbeat()
        else:
            stream.close()

    stream._client.connect_hook = lose_heartbeat_then_recover
    stream.connect()

    assert clients[0].connect_calls == 2
    assert stream.heartbeat_timeout_count == 1
    assert stream.reconnect_count == 1
    assert len(clients[0].subscriptions) == 2


def test_pinned_sdk_connect_passes_wrapper_pong_callback_to_websocket_app(monkeypatch):
    from SmartApi import smartWebSocketV2

    captured = {}

    class FakeWebSocketApp:
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)

        def run_forever(self, **kwargs):
            captured["run_forever"] = kwargs

    monkeypatch.setattr(smartWebSocketV2.websocket, "WebSocketApp", FakeWebSocketApp)
    stream, _, _, _ = make_stream(websocket_factory=smartWebSocketV2.SmartWebSocketV2)

    stream._client.connect()

    assert captured["on_pong"] == stream._handle_transport_pong
    assert captured["run_forever"]["ping_interval"] == stream._client.HEART_BEAT_INTERVAL
