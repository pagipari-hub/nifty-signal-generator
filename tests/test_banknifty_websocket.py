import time
import unittest

from banknifty_intraday.websocket_feed import (
    WEBSOCKET_MAX_TOKENS,
    build_snapshot_from_ticks,
    collect_banknifty_websocket_snapshot,
)


class BankNiftyWebSocketSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.index = {
            "symbol": "Nifty Bank", "token": "99926009", "exchange": "NSE",
        }
        self.options = [
            {"symbol": "BN47800PE", "token": "1002", "strike": 47800,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
            {"symbol": "BN48000PE", "token": "1001", "strike": 48000,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
        ]
        self.now = 1_800_000_000_000
        self.ticks = {
            (1, "99926009"): {
                "exchange_type": 1, "token": "99926009",
                "last_traded_price": 5_100_000,
                "exchange_timestamp": self.now - 500,
            },
            (2, "1002"): {
                "exchange_type": 2, "token": "1002",
                "last_traded_price": 13_000,
                "exchange_timestamp": self.now - 700,
            },
            (2, "1001"): {
                "exchange_type": 2, "token": "1001",
                "last_traded_price": 29_900,
                "exchange_timestamp": self.now - 900,
            },
        }

    def test_complete_fresh_cohort_becomes_one_quote_snapshot(self):
        result = build_snapshot_from_ticks(
            self.index, self.options, self.ticks,
            self.now, max_age_ms=2000, max_skew_ms=1000,
            snapshot_id="ws-snapshot-1",
        )
        self.assertEqual(result["event"], "QUOTE_SNAPSHOT_READY")
        self.assertEqual(result["request_mode"], "WEBSOCKET_LTP")
        self.assertEqual(result["index"]["ltp"], 51000)
        self.assertEqual({q["snapshot_id"] for q in result["option_quotes"]}, {"ws-snapshot-1"})
        self.assertEqual(result["timestamp_skew_ms"], 400)

    def test_missing_tick_fails_closed(self):
        partial = dict(self.ticks)
        partial.pop((2, "1001"))
        result = build_snapshot_from_ticks(
            self.index, self.options, partial, self.now, 2000, 1000,
        )
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "INCOMPLETE_WEBSOCKET_TICK_SET")

    def test_stale_tick_fails_closed(self):
        stale = dict(self.ticks)
        stale[(2, "1001")] = dict(stale[(2, "1001")], exchange_timestamp=self.now - 5000)
        result = build_snapshot_from_ticks(
            self.index, self.options, stale, self.now, 2000, 10000,
        )
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "STALE_OR_FUTURE_WEBSOCKET_TICK")

    def test_timestamp_skew_fails_closed(self):
        skewed = dict(self.ticks)
        skewed[(2, "1001")] = dict(skewed[(2, "1001")], exchange_timestamp=self.now - 1500)
        result = build_snapshot_from_ticks(
            self.index, self.options, skewed, self.now, 5000, 500,
        )
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "WEBSOCKET_SNAPSHOT_TIMESTAMP_SKEW_EXCEEDED")

    def test_websocket_collector_subscribes_nse_and_nfo_ltp_tokens(self):
        options = self.options
        index = self.index

        class FakeSocket:
            def __init__(self, auth, key, client, feed):
                self.credentials = (auth, key, client, feed)
                self.subscribed = None

            def subscribe(self, correlation_id, mode, token_list):
                self.subscribed = (correlation_id, mode, token_list)
                now = int(time.time() * 1000)
                ticks = [
                    {"exchange_type": 1, "token": "99926009",
                     "last_traded_price": 5_100_000, "exchange_timestamp": now},
                    {"exchange_type": 2, "token": "1002",
                     "last_traded_price": 13_000, "exchange_timestamp": now},
                    {"exchange_type": 2, "token": "1001",
                     "last_traded_price": 29_900, "exchange_timestamp": now},
                ]
                for tick in ticks:
                    self.on_data(self, tick)

            def connect(self):
                self.on_open(self)

            def close_connection(self):
                self.closed = True

        created = []
        def factory(*args):
            socket = FakeSocket(*args)
            created.append(socket)
            return socket

        result = collect_banknifty_websocket_snapshot(
            "jwt", "api-key", "client", "feed", index, options,
            timeout_seconds=2, max_age_ms=5000, max_skew_ms=1000,
            websocket_factory=factory,
        )
        self.assertEqual(result["event"], "QUOTE_SNAPSHOT_READY")
        self.assertEqual(result["request_mode"], "WEBSOCKET_LTP")
        self.assertEqual(created[0].subscribed[1], 1)
        self.assertEqual(created[0].subscribed[2][0]["exchangeType"], 1)
        self.assertEqual(created[0].subscribed[2][1]["exchangeType"], 2)
        self.assertTrue(created[0].closed)

    def test_subscription_limit_is_one_thousand_tokens(self):
        options = [
            {"symbol": f"BN{i}PE", "token": str(i), "strike": 40000+i*100,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30}
            for i in range(WEBSOCKET_MAX_TOKENS)
        ]
        result = build_snapshot_from_ticks(
            self.index, options, {}, self.now, 5000, 1000,
        )
        self.assertEqual(result["event"], "QUOTE_BATCH_LIMIT_EXCEEDED")
        self.assertEqual(result["requested_token_count"], WEBSOCKET_MAX_TOKENS + 1)


if __name__ == "__main__":
    unittest.main()
