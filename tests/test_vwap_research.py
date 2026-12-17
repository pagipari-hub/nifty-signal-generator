import unittest
from datetime import datetime, timedelta, timezone
import pandas as pd
from vwap_research.engine import build_pressure_frame, add_forward_returns
from vwap_research.live_bias import LiveBias

class VWAPResearchTests(unittest.TestCase):
    def setUp(self):
        self.weights = pd.DataFrame({"symbol": [f"S{i:02d}" for i in range(50)], "weight": [2.0] * 50})

    def test_pressure_and_breadth_from_fifty_constituents(self):
        rows = []
        for minute, price in [(0, 101.0), (1, 102.0), (2, 103.0), (3, 104.0), (4, 105.0), (5, 106.0)]:
            for i in range(50):
                rows.append({"timestamp": pd.Timestamp("2026-12-01 09:15") + pd.Timedelta(minutes=minute),
                             "symbol": f"S{i:02d}", "high": price, "low": price,
                             "close": price, "volume": 100})
        result = build_pressure_frame(pd.DataFrame(rows), self.weights)
        self.assertEqual(len(result), 6)
        self.assertEqual(result.iloc[0].constituents, 50)
        self.assertAlmostEqual(result.iloc[0].breadth_pct, 0.0)
        self.assertAlmostEqual(result.iloc[-1].breadth_pct, 100.0)
        self.assertGreater(result.iloc[-1].weighted_pressure_pct, 0.0)

    def test_requires_fifty_unique_weight_rows(self):
        with self.assertRaises(ValueError):
            build_pressure_frame(pd.DataFrame(), self.weights.iloc[:-1])

    def test_forward_return_horizon(self):
        times = pd.date_range("2026-12-01 09:15", periods=10, freq="min")
        pressure = pd.DataFrame({"timestamp": times[:5], "session": [times[0].date()] * 5})
        nifty = pd.DataFrame({"timestamp": times, "close": [100 + i for i in range(10)]})
        result = add_forward_returns(pressure, nifty, horizons=(5,))
        self.assertAlmostEqual(result.iloc[0]["fwd_5m_pct"], 5.0)

    def test_date_effective_weights_are_required_for_each_session(self):
        rows = []
        for day in ["2026-12-01", "2026-12-02"]:
            for i in range(50):
                rows.append({"timestamp": pd.Timestamp(day + " 09:15"),
                             "symbol": f"S{i:02d}", "high": 101, "low": 99,
                             "close": 100, "volume": 100})
        dated = self.weights.copy()
        dated["effective_date"] = "2026-12-01"
        with self.assertRaisesRegex(ValueError, "Missing date-effective"):
            build_pressure_frame(pd.DataFrame(rows), dated)

    def test_date_effective_weight_snapshots_validate_each_date(self):
        dated = self.weights.copy()
        dated["effective_date"] = "2026-12-01"
        doubled = dated.copy()
        doubled["effective_date"] = "2026-12-02"
        combined = pd.concat([dated, doubled], ignore_index=True)
        self.assertEqual(len(combined), 100)
        bad = combined.drop(combined.index[-1])
        with self.assertRaisesRegex(ValueError, "exactly 50"):
            build_pressure_frame(pd.DataFrame(columns=["timestamp", "symbol", "high", "low", "close", "volume"]), bad)

    def test_live_bias_reports_bullish_when_pressure_and_breadth_agree(self):
        engine = LiveBias(self.weights)
        start = datetime(2026, 12, 17, 9, 15, tzinfo=timezone.utc)
        for i in range(50):
            symbol = f"S{i:02d}"
            engine.update(symbol, start, 100.0, 100)
            engine.update(symbol, start + timedelta(minutes=1), 101.0, 0)
        result = engine.snapshot(start + timedelta(minutes=1))
        self.assertEqual(result["bias"], "BULLISH")
        self.assertEqual(result["constituents"], 50)
        self.assertAlmostEqual(result["breadth_pct"], 100.0)
        self.assertGreater(result["weighted_pressure_pct"], 0.0)

    def test_live_bias_fails_closed_below_coverage_gate(self):
        engine = LiveBias(self.weights)
        stamp = datetime(2026, 12, 17, 9, 15, tzinfo=timezone.utc)
        for i in range(20):
            engine.update(f"S{i:02d}", stamp, 100.0, 100)
        result = engine.snapshot(stamp)
        self.assertEqual(result["bias"], "UNAVAILABLE")
        self.assertLess(result["constituents"], 45)

    def test_live_bias_reports_five_minute_pressure_change(self):
        engine = LiveBias(self.weights)
        start = datetime(2026, 12, 17, 9, 15, tzinfo=timezone.utc)
        for i in range(50):
            engine.update(f"S{i:02d}", start, 100.0, 100)
        engine.snapshot(start)
        later = start + timedelta(minutes=5)
        for i in range(50):
            engine.update(f"S{i:02d}", later, 102.0, 100)
        result = engine.snapshot(later)
        self.assertIsNotNone(result["pressure_change_5m_pct"])
        self.assertGreater(result["pressure_change_5m_pct"], 0.0)

if __name__ == "__main__":
    unittest.main()
