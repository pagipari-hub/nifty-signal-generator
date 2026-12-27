import datetime as dt
import unittest

from banknifty_intraday.state_machine import (
    advance_open_position_state,
    advance_pending_state,
)


class BankNiftyStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.pending = {
            "short_leg": {
                "symbol": "BN48000PE", "token": "1", "strike": 48000,
                "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30,
                "snapshot_id": "s1",
            },
            "hedge_leg": {
                "symbol": "BN47800PE", "token": "2", "strike": 47800,
                "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30,
                "snapshot_id": "s1",
            },
            "option_type": "PE",
            "entry_limit": 216.0,
            "hedge_entry_price": 50.0,
            "net_credit": 166.0,
            "pending_sl": 240.0,
            "target_metadata_only": 168.0,
            "signal_source": "EMA_VWAP",
            "candles_waited": 0,
        }
        self.state = {"pending_signal": dict(self.pending), "open_position": None}

    def test_pending_fill_trigger_waits_for_external_confirmation(self):
        result = advance_pending_state(
            self.state, {"high": 220}, [{"ema5": 99, "vwap": 100, "ema25": 102}],
            0, dt.time(10, 0), fill_confirmed=False,
        )
        self.assertEqual(result["event"], "PENDING_FILL_TRIGGERED_AWAITING_CONFIRMATION")
        self.assertIsNotNone(result["state"]["pending_signal"])
        self.assertIsNone(result["state"]["open_position"])

    def test_confirmed_fill_seeds_stop_from_fill_candle_supertrend(self):
        result = advance_pending_state(
            self.state, {"high": 220}, [{"ema5": 99, "vwap": 100, "ema25": 102}],
            0, dt.time(10, 0), fill_confirmed=True,
            supertrend_upper=231.24, event_time="2026-12-28T10:00:00+05:30",
        )
        self.assertEqual(result["event"], "BANKNIFTY_SPREAD_FILL_CONFIRMED")
        position = result["state"]["open_position"]
        self.assertEqual(position["sl_price"], 231.0)
        self.assertEqual(position["qty"], 30)
        self.assertEqual(position["entry_price"], 216)
        self.assertIsNone(result["state"]["pending_signal"])

    def test_fill_is_checked_before_ema_setup_invalidation(self):
        invalid_rows = [{"ema5": 101, "vwap": 100, "ema25": 102}]
        result = advance_pending_state(
            self.state, {"high": 220}, invalid_rows, 0, dt.time(10, 0),
            fill_confirmed=True, supertrend_upper=230,
        )
        self.assertEqual(result["event"], "BANKNIFTY_SPREAD_FILL_CONFIRMED")

    def test_pending_is_cancelled_at_eod_before_fill(self):
        result = advance_pending_state(
            self.state, {"high": 250}, [], 0, dt.time(15, 20),
        )
        self.assertEqual(result["event"], "PENDING_CANCELLED_EOD")
        self.assertIsNone(result["state"]["pending_signal"])

    def test_pending_expires_after_fifth_subsequent_candle(self):
        result = advance_pending_state(
            self.state, {"high": 200}, [{"ema5": 99, "vwap": 100, "ema25": 102}],
            4, dt.time(10, 0),
        )
        self.assertEqual(result["event"], "PENDING_EXPIRED")
        self.assertIsNone(result["state"]["pending_signal"])

    def test_open_stop_tightens_only_and_target_is_not_an_exit(self):
        state = {
            "pending_signal": None,
            "open_position": {
                "sl_price": 240.0,
                "target_price": 100.0,
                "sell_leg": {"symbol": "BN48000PE"},
            },
        }
        result = advance_open_position_state(
            state, {"high": 230, "low": 90}, 235.2, dt.time(14, 0),
        )
        self.assertEqual(result["event"], "POSITION_MONITORED")
        self.assertEqual(result["state"]["open_position"]["sl_price"], 235.0)

    def test_stop_touch_waits_for_exit_confirmation_then_closes(self):
        state = {
            "pending_signal": None,
            "open_position": {"sl_price": 240.0, "target_price": 100.0},
        }
        waiting = advance_open_position_state(
            state, {"high": 241}, 238, dt.time(14, 0), exit_confirmed=False,
        )
        self.assertEqual(waiting["event"], "SPREAD_EXIT_TRIGGERED_AWAITING_CONFIRMATION")
        self.assertIsNotNone(waiting["state"]["open_position"])
        closed = advance_open_position_state(
            state, {"high": 241}, 238, dt.time(14, 0), exit_confirmed=True,
        )
        self.assertEqual(closed["event"], "BANKNIFTY_SPREAD_EXIT_CONFIRMED")
        self.assertIsNone(closed["state"]["open_position"])

    def test_eod_exit_has_priority_over_stop_touch(self):
        state = {"pending_signal": None, "open_position": {"sl_price": 240.0}}
        result = advance_open_position_state(
            state, {"high": 250}, 230, dt.time(15, 20), exit_confirmed=True,
        )
        self.assertEqual(result["event"], "BANKNIFTY_SPREAD_EXIT_CONFIRMED")
        self.assertEqual(result["reason"], "EOD")
        self.assertIsNone(result["state"]["open_position"])


if __name__ == "__main__":
    unittest.main()
