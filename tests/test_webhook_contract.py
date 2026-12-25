"""Tests for the signal-generator/webhook delivery contract."""

import unittest
from unittest.mock import patch

import webhook


class WebhookContractTests(unittest.TestCase):
    def test_entry_event_id_is_stable_across_transport_time_changes(self):
        first = {
            "action": "ENTRY_SPREAD",
            "sell_symbol": "NIFTY07DEC2626000CE",
            "hedge_symbol": "NIFTY07DEC2626100CE",
            "qty": 75,
            "entry_price": 102.5,
            "trigger_time": "2026-12-07T10:15:00+05:30",
            "time": "2026-12-07T10:20:00+05:30",
        }
        retry = {**first, "time": "2026-12-07T10:25:00+05:30"}
        self.assertEqual(webhook._stable_request_id(first), webhook._stable_request_id(retry))

    def test_manage_event_id_changes_for_a_new_candle(self):
        base = {
            "action": "MANAGE_SPREAD",
            "sell_symbol": "NIFTY07DEC2626000CE",
            "hedge_symbol": "NIFTY07DEC2626100CE",
            "qty": 75,
            "candle_time": "2026-12-07T10:15:00+05:30",
            "candle_high": 105.0,
            "candle_low": 98.0,
            "sl_price": 104.0,
        }
        next_candle = {**base, "candle_time": "2026-12-07T10:20:00+05:30"}
        self.assertNotEqual(webhook._stable_request_id(base), webhook._stable_request_id(next_candle))

    def test_missing_shared_secret_fails_without_network_call(self):
        with patch.object(webhook, "WEBHOOK_URL", "https://example.invalid/webhook"), \
             patch.object(webhook, "WEBHOOK_SECRET", None), \
             patch.object(webhook.requests, "post") as post:
            result = webhook.send_to_webhook({"action": "HEARTBEAT"})
        self.assertIsNone(result)
        post.assert_not_called()

    def test_retries_reuse_one_request_id(self):
        response = type("Response", (), {"status_code": 200, "text": "ok"})()
        with patch.object(webhook, "WEBHOOK_URL", "https://example.invalid/webhook"), \
             patch.object(webhook, "WEBHOOK_SECRET", "test-secret"), \
             patch.object(webhook, "WEBHOOK_RETRY_ATTEMPTS", 2), \
             patch.object(webhook.time, "sleep"), \
             patch.object(webhook.requests, "post",
                          side_effect=[webhook.requests.Timeout("temporary timeout"), response]) as post:
            webhook.send_to_webhook({
                "action": "ENTRY_SPREAD",
                "sell_symbol": "SELL",
                "hedge_symbol": "HEDGE",
                "qty": 75,
                "entry_price": 100,
                "trigger_time": "2026-12-07T10:15:00+05:30",
            })
        ids = [call.kwargs["json"]["request_id"] for call in post.call_args_list]
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], ids[1])


if __name__ == "__main__":
    unittest.main()
