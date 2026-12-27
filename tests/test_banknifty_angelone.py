import datetime as dt
import json
import os
import tempfile
import unittest

from banknifty_intraday.angelone import (
    MARKET_DATA_MAX_TOKENS,
    fetch_banknifty_quote_snapshot,
    fetch_banknifty_index_candles,
    normalize_option_contracts,
    resolve_banknifty_index_contract,
    scan_banknifty_credit_spread,
)


class FakeSmartAPI:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []
        self.candle_calls = []

    def getCandleData(self, params):
        self.candle_calls.append(params)
        if self.error:
            raise self.error
        return self.response

    def getMarketData(self, mode, exchange_tokens):
        self.calls.append((mode, exchange_tokens))
        if self.error:
            raise self.error
        return self.response


class BankNiftyAngelOneTests(unittest.TestCase):
    def setUp(self):
        self.index = {
            "name": "BANKNIFTY", "symbol": "Nifty Bank", "token": "99926009",
            "exch_seg": "NSE", "instrumenttype": "AMXIDX", "expiry": "",
        }
        self.contracts = [
            {
                "name": "BANKNIFTY", "symbol": "BANKNIFTY28JAN2748000PE",
                "token": "1001", "strike": "4800000", "lotsize": "30",
                "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "28JAN2027",
            },
            {
                "name": "BANKNIFTY", "symbol": "BANKNIFTY28JAN2747700PE",
                "token": "1002", "strike": "4770000", "lotsize": "30",
                "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "28JAN2027",
            },
        ]

    def test_resolves_index_from_master_without_token_fallback(self):
        found = resolve_banknifty_index_contract([self.index])
        self.assertEqual(found["token"], "99926009")
        self.assertIsNone(resolve_banknifty_index_contract([]))
        self.assertIsNone(resolve_banknifty_index_contract([self.index, dict(self.index)]))

    def test_normalizes_exact_expiry_and_option_family(self):
        found = normalize_option_contracts(self.contracts, "2027-01-28", "PE")
        self.assertEqual([item["strike"] for item in found], [47700.0, 48000.0])
        self.assertTrue(all(item["lot_size"] == 30 for item in found))
        self.assertEqual(normalize_option_contracts(self.contracts, "2027-01-28", "CE"), [])

    def test_fetches_index_candles_using_nse_not_nfo(self):
        api = FakeSmartAPI({
            "status": True,
            "data": [["2026-12-28 09:15", 50000, 50100, 49900, 50050, 0]],
        })
        result = fetch_banknifty_index_candles(
            api, self.index,
            dt.datetime(2026, 12, 28, 9, 15),
            dt.datetime(2026, 12, 28, 9, 20),
        )
        self.assertEqual(result["event"], "INDEX_CANDLES_READY")
        self.assertEqual(api.candle_calls[0]["exchange"], "NSE")
        self.assertEqual(api.candle_calls[0]["symboltoken"], "99926009")
        self.assertEqual(result["candles"][0]["close"], 50050)

    def test_index_candle_fetch_rejects_invalid_time_range(self):
        api = FakeSmartAPI({"status": True, "data": []})
        result = fetch_banknifty_index_candles(
            api, self.index,
            dt.datetime(2026, 12, 28, 9, 20),
            dt.datetime(2026, 12, 28, 9, 15),
        )
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "INVALID_IST_CANDLE_TIME_RANGE")
        self.assertEqual(api.candle_calls, [])

    def test_fetches_index_and_options_in_one_market_data_request(self):
        api = FakeSmartAPI({
            "status": True,
            "data": {"fetched": [
                {"symbolToken": "99926009", "ltp": 51000},
                {"symbolToken": "1001", "ltp": 250},
                {"symbolToken": "1002", "ltp": 80},
            ]},
        })
        contracts = normalize_option_contracts(self.contracts, "2027-01-28", "PE")
        result = fetch_banknifty_quote_snapshot(api, self.index, contracts, "snapshot-1")
        self.assertEqual(result["event"], "QUOTE_SNAPSHOT_READY")
        self.assertEqual(result["request_count"], 1)
        self.assertEqual(result["index"]["ltp"], 51000)
        self.assertEqual({q["snapshot_id"] for q in result["option_quotes"]}, {"snapshot-1"})
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(api.calls[0][0], "LTP")
        self.assertEqual(api.calls[0][1]["NSE"], ["99926009"])
        self.assertEqual(api.calls[0][1]["NFO"], ["1002", "1001"])

    def test_read_only_scanner_connects_quote_snapshot_to_spread_selection(self):
        contracts = [
            {"symbol": "BN47800PE", "token": "1002", "strike": 47800,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
            {"symbol": "BN47900PE", "token": "1003", "strike": 47900,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
            {"symbol": "BN48000PE", "token": "1001", "strike": 48000,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
        ]
        api = FakeSmartAPI({
            "status": True,
            "data": {"fetched": [
                {"symbolToken": "99926009", "ltp": 51000},
                {"symbolToken": "1002", "ltp": 130},
                {"symbolToken": "1003", "ltp": 180},
                {"symbolToken": "1001", "ltp": 299},
            ]},
        })
        result = scan_banknifty_credit_spread(
            api, self.index, contracts, "bullish", "2027-01-28",
            session_date="2026-12-28", signal_source="TEST", snapshot_id="snap-1",
        )
        self.assertEqual(result["event"], "BANKNIFTY_SPREAD_DECISION_READY")
        self.assertEqual(result["option_type"], "PE")
        self.assertEqual(result["index_spot_ltp"], 51000)
        self.assertEqual(result["selected_candidate"]["hedge_leg"]["symbol"], "BN47800PE")
        self.assertEqual(len(api.calls), 1)

    def test_scanner_appends_full_decision_to_jsonl_audit_log(self):
        contracts = [
            {"symbol": "BN47800PE", "token": "1002", "strike": 47800,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
            {"symbol": "BN47900PE", "token": "1003", "strike": 47900,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
            {"symbol": "BN48000PE", "token": "1001", "strike": 48000,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30},
        ]
        api = FakeSmartAPI({
            "status": True,
            "data": {"fetched": [
                {"symbolToken": "99926009", "ltp": 51000},
                {"symbolToken": "1002", "ltp": 130},
                {"symbolToken": "1003", "ltp": 180},
                {"symbolToken": "1001", "ltp": 299},
            ]},
        })
        with tempfile.TemporaryDirectory() as directory:
            log_path = os.path.join(directory, "banknifty-decisions.jsonl")
            result = scan_banknifty_credit_spread(
                api, self.index, contracts, "bullish", "2027-01-28",
                session_date="2026-12-28", snapshot_id="snap-log",
                audit_log_path=log_path,
            )
            self.assertEqual(result["decision_log"]["status"], "APPENDED")
            with open(log_path, encoding="utf-8") as handle:
                record = json.loads(handle.readline())
            self.assertEqual(record["event"], "BANKNIFTY_SPREAD_DECISION_READY")
            self.assertEqual(record["snapshot_id"], "snap-log")
            self.assertIn("search_audit", record)
            self.assertIn("selection_audit", record)

    def test_read_only_scanner_does_not_fetch_when_direction_is_missing(self):
        api = FakeSmartAPI({"status": True, "data": {"fetched": []}})
        result = scan_banknifty_credit_spread(
            api, self.index, self.contracts, None, "2027-01-28",
        )
        self.assertEqual(result["event"], "NO_DIRECTIONAL_SIGNAL")
        self.assertEqual(api.calls, [])

    def test_partial_response_fails_closed(self):
        api = FakeSmartAPI({
            "status": True,
            "data": {"fetched": [
                {"symbolToken": "99926009", "ltp": 51000},
                {"symbolToken": "1001", "ltp": 250},
            ]},
        })
        result = fetch_banknifty_quote_snapshot(api, self.index, self.contracts)
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "PARTIAL_ANGELONE_QUOTE_RESPONSE")
        self.assertIn("1002", result["missing_tokens"])

    def test_refuses_to_split_more_than_50_tokens_into_mixed_snapshots(self):
        contracts = [
            {"symbol": f"S{i}", "token": str(2000+i), "strike": 40000+i*100,
             "option_type": "PE", "expiry": "28JAN2027", "lot_size": 30}
            for i in range(MARKET_DATA_MAX_TOKENS)
        ]
        api = FakeSmartAPI({"status": True, "data": {"fetched": []}})
        result = fetch_banknifty_quote_snapshot(api, self.index, contracts)
        self.assertEqual(result["event"], "QUOTE_BATCH_LIMIT_EXCEEDED")
        self.assertEqual(api.calls, [])

    def test_api_exception_is_reported_as_missing_market_data(self):
        api = FakeSmartAPI(error=TimeoutError("timeout"))
        result = fetch_banknifty_quote_snapshot(api, self.index, self.contracts)
        self.assertEqual(result["event"], "NO_MARKET_DATA")
        self.assertEqual(result["reason"], "ANGELONE_MARKET_DATA_REQUEST_FAILED")
        self.assertEqual(result["error"], "TimeoutError")


if __name__ == "__main__":
    unittest.main()
