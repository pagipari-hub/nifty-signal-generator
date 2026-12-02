from streaming.angelone_ws import AngelOneMarketStream, InstrumentSubscription


class FakeSocket:
    def __init__(self, *args):
        self.args = args
        self.subscriptions = []
        self.on_open = None
        self.on_data = None
        self.on_error = None
        self.on_close = None

    def subscribe(self, correlation_id, mode, token_list):
        self.subscriptions.append((correlation_id, mode, token_list))

    def connect(self):
        self.on_open(self)

    def close_connection(self):
        self.closed = True


def test_stream_groups_and_deduplicates_subscriptions():
    ticks = []
    clients = []

    def factory(*args):
        client = FakeSocket(*args)
        clients.append(client)
        return client

    stream = AngelOneMarketStream(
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
        websocket_factory=factory,
    )
    stream.connect()

    assert clients[0].subscriptions == [
        ("optstream01", 3, [
            {"exchangeType": 1, "tokens": ["26000"]},
            {"exchangeType": 2, "tokens": ["100", "200"]},
        ])
    ]
    payload = {"token": "100", "last_traded_price": 12345}
    clients[0].on_data(clients[0], payload)
    assert ticks == [payload]


def test_stream_requires_credentials_and_subscription():
    factory = lambda *args: FakeSocket(*args)
    try:
        AngelOneMarketStream(
            auth_token="", api_key="key", client_code="client", feed_token="feed",
            subscriptions=[InstrumentSubscription(2, "100")],
            on_tick=lambda tick: None, websocket_factory=factory,
        )
        assert False, "expected credential validation"
    except ValueError:
        pass

    try:
        AngelOneMarketStream(
            auth_token="jwt", api_key="key", client_code="client", feed_token="feed",
            subscriptions=[], on_tick=lambda tick: None, websocket_factory=factory,
        )
        assert False, "expected subscription validation"
    except ValueError:
        pass
