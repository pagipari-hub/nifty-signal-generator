import datetime as dt
import unittest

from banknifty_intraday.strategy import (
    build_spread_candidates,
    build_spread_candidates_with_audit,
    build_directional_spread_decision,
    compute_squeeze_metrics,
    is_sell_squeeze_blocked,
    evaluate_previous_day_pdl,
    select_hedge_for_pending_entry,
    prepare_pending_signal,
    evaluate_bearish_direction_signal,
    can_fire_pdl,
    can_scan_for_new_signal,
    compute_pending_signal,
    compute_pending_signal_pdl,
    is_fresh_crossover_signal,
    is_fresh_pdl_breakdown_signal,
    nearest_available_strike,
    pending_signal_action,
    resolve_option_contract,
    should_exit_spread,
    select_best_spread_candidate,
    tighten_supertrend_stop,
)


class BankNiftyContractTests(unittest.TestCase):
    def setUp(self):
        self.expiry = dt.date(2027, 1, 28)
        self.master = [
            {
                "name": "BANKNIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX",
                "expiry": "28JAN2027", "symbol": "BANKNIFTY28JAN2748000PE",
                "strike": "4800000", "token": "1001", "lotsize": "30",
            },
            {
                "name": "BANKNIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX",
                "expiry": "28JAN2027", "symbol": "BANKNIFTY28JAN2747700PE",
                "strike": "4770000", "token": "1002", "lotsize": "30",
            },
        ]

    def test_resolves_exact_banknifty_contract_and_real_lot_size(self):
        contract = resolve_option_contract(self.master, dt.date(2027, 1, 28), 48000, "PE")
        self.assertEqual(contract["token"], "1001")
        self.assertEqual(contract["lot_size"], 30)

    def test_does_not_fall_back_to_nifty_or_guessed_lot_size(self):
        self.assertIsNone(resolve_option_contract(self.master, dt.date(2027, 1, 28), 48100, "PE"))
        self.assertIsNone(resolve_option_contract([], dt.date(2027, 1, 28), 48000, "PE"))

    def test_nearest_strike_uses_actual_ladder(self):
        self.assertEqual(nearest_available_strike(47940, [47800, 47900, 48000]), 47900)


class BankNiftySpreadTests(unittest.TestCase):
    def quote(self, symbol, strike, option_type, ltp, snapshot="s1"):
        return {
            "symbol": symbol, "token": symbol, "strike": strike,
            "option_type": option_type, "expiry": "2027-01-28",
            "lot_size": 30, "ltp": ltp, "snapshot_id": snapshot,
        }

    def test_only_strictly_eligible_put_credit_spread_passes(self):
        shorts = [self.quote("S", 48000, "PE", 299.5)]
        hedges = [self.quote("H", 47700, "PE", 139.0)]
        found = build_spread_candidates(shorts, hedges)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["net_credit"], 160.5)
        self.assertEqual(found[0]["max_loss_per_unit"], 139.5)

    def test_moves_hedge_farther_until_credit_clears_then_stops(self):
        short = self.quote("S", 48000, "PE", 299)
        hedges = [
            self.quote("H_NEAR", 47900, "PE", 180),  # credit 119: retry
            self.quote("H_PASS", 47800, "PE", 130),  # credit 169: select
            self.quote("H_FAR", 47700, "PE", 100),   # must not be reached
        ]
        audit = build_spread_candidates_with_audit([short], hedges)
        self.assertEqual(audit["event"], "SPREAD_CANDIDATES_FOUND")
        self.assertEqual(audit["valid_candidate_count"], 1)
        candidate = audit["candidates"][0]
        self.assertEqual(candidate["hedge_leg"]["symbol"], "H_PASS")
        self.assertEqual(candidate["net_credit"], 169)
        self.assertEqual(candidate["hedge_strikes_examined"], 2)
        self.assertEqual(audit["counts"]["hedges_tried_credit_at_or_below_160"], 1)
        self.assertEqual(audit["short_option_audits"][0]["credit_threshold_retries"], 1)

    def test_pending_entry_rechecks_credit_and_moves_to_farther_hedge(self):
        short = self.quote("S", 48000, "PE", 299)
        hedges = [
            self.quote("H_NEAR", 47900, "PE", 100),
            self.quote("H_FAR", 47800, "PE", 50),
        ]
        candle = {"low": 200, "high": 240, "vwap": 230, "close": 210}
        result = select_hedge_for_pending_entry(candle, short, hedges, "EMA_VWAP")
        self.assertEqual(result["event"], "PENDING_ENTRY_HEDGE_SELECTED")
        self.assertEqual(result["selected"]["entry_limit"], 216)
        self.assertEqual(result["selected"]["hedge_leg"]["symbol"], "H_FAR")
        self.assertEqual(result["selected"]["net_credit"], 166)
        pending = compute_pending_signal(
            candle, short, result["selected"]["hedge_leg"],
            result["selected"]["hedge_entry_price"],
        )
        self.assertEqual(pending["net_credit"], 166)

    def test_prepare_pending_signal_uses_selected_farther_hedge(self):
        short = self.quote("S", 48000, "PE", 299)
        hedges = [
            self.quote("H_NEAR", 47900, "PE", 100),
            self.quote("H_FAR", 47800, "PE", 50),
        ]
        candle = {"low": 200, "high": 240, "vwap": 230, "close": 210}
        result = prepare_pending_signal(candle, short, hedges, "EMA_VWAP")
        self.assertEqual(result["event"], "BANKNIFTY_PENDING_SIGNAL_READY")
        self.assertEqual(result["pending_signal"]["hedge_leg"]["symbol"], "H_FAR")
        self.assertEqual(result["pending_signal"]["net_credit"], 166)
        self.assertEqual(result["pending_signal"]["signal_source"], "EMA_VWAP")

    def test_prepare_pdl_pending_signal_uses_close_and_quality_level(self):
        short = self.quote("S", 48000, "PE", 299)
        hedge = self.quote("H", 47800, "PE", 40)
        candle = {"low": 180, "high": 220, "vwap": 210, "close": 205}
        result = prepare_pending_signal(candle, short, [hedge], "PDL", pdl=210)
        self.assertEqual(result["event"], "BANKNIFTY_PENDING_SIGNAL_READY")
        self.assertEqual(result["pending_signal"]["entry_limit"], 205)
        self.assertEqual(result["pending_signal"]["net_credit"], 165)
        self.assertEqual(result["pending_signal"]["signal_source"], "PDL")

    def test_pending_entry_reports_exhausted_ladder_using_actual_entry_price(self):
        short = self.quote("S", 48000, "PE", 299)
        hedges = [
            self.quote("H1", 47900, "PE", 100),
            self.quote("H2", 47800, "PE", 70),
        ]
        candle = {"low": 200, "high": 240, "vwap": 230, "close": 210}
        result = select_hedge_for_pending_entry(candle, short, hedges, "EMA_VWAP")
        self.assertEqual(result["event"], "NO_VALID_SPREAD_PAIR")
        self.assertEqual(result["counts"]["credit_retries_at_or_below_160"], 2)

    def test_exhausted_hedge_ladder_logs_no_valid_pair_not_a_premium_rejection(self):
        short = self.quote("S", 48000, "PE", 299)
        hedges = [
            self.quote("H1", 47900, "PE", 180),
            self.quote("H2", 47800, "PE", 150),
        ]
        audit = build_spread_candidates_with_audit([short], hedges)
        self.assertEqual(audit["event"], "NO_VALID_SPREAD_PAIR")
        self.assertEqual(audit["valid_candidate_count"], 0)
        self.assertEqual(audit["counts"]["hedges_tried_credit_at_or_below_160"], 2)
        self.assertEqual(audit["counts"]["short_options_exhausted_without_pair"], 1)
        self.assertEqual(audit["short_option_audits"][0]["reason"], "HEDGE_LADDER_EXHAUSTED")

    def test_directional_decision_maps_bullish_to_put_spread(self):
        shorts = [
            self.quote("PE_SHORT", 48000, "PE", 299),
            self.quote("CE_SHORT", 48000, "CE", 299),
        ]
        hedges = [
            self.quote("PE_HEDGE_NEAR", 47900, "PE", 180),
            self.quote("PE_HEDGE_VALID", 47800, "PE", 130),
            self.quote("CE_HEDGE", 48300, "CE", 100),
        ]
        decision = build_directional_spread_decision(
            "bullish", dt.date(2027, 1, 28), "s1", shorts, hedges,
            session_date=dt.date(2027, 1, 4), signal_source="EMA_VWAP",
        )
        self.assertEqual(decision["event"], "BANKNIFTY_SPREAD_DECISION_READY")
        self.assertEqual(decision["option_type"], "PE")
        self.assertEqual(decision["selected_candidate"]["hedge_leg"]["symbol"], "PE_HEDGE_VALID")
        self.assertEqual(decision["session_date"], "2027-01-04")

    def test_directional_decision_maps_bearish_to_call_spread(self):
        shorts = [self.quote("CE_SHORT", 48000, "CE", 299)]
        hedges = [self.quote("CE_HEDGE", 48300, "CE", 100)]
        decision = build_directional_spread_decision(
            "bearish", dt.date(2027, 1, 28), "s1", shorts, hedges,
        )
        self.assertEqual(decision["event"], "BANKNIFTY_SPREAD_DECISION_READY")
        self.assertEqual(decision["option_type"], "CE")

    def test_directional_decision_distinguishes_no_signal_and_missing_snapshot(self):
        no_signal = build_directional_spread_decision(
            None, dt.date(2027, 1, 28), "s1", [], [],
        )
        self.assertEqual(no_signal["event"], "NO_DIRECTIONAL_SIGNAL")
        no_snapshot = build_directional_spread_decision(
            "bullish", dt.date(2027, 1, 28), None, [], [],
        )
        self.assertEqual(no_snapshot["event"], "NO_MARKET_DATA")

    def test_squeeze_gate_uses_atr14_ratio_and_fails_open_without_atr(self):
        row = {"ema5": 99, "ema25": 102, "vwap": 100, "atr": 10}
        metrics = compute_squeeze_metrics(row)
        self.assertEqual(metrics["spread"], 3)
        self.assertEqual(metrics["spread_atr_ratio"], 0.3)
        blocked, _ = is_sell_squeeze_blocked(row)
        self.assertTrue(blocked)
        blocked_missing_atr, missing_metrics = is_sell_squeeze_blocked(
            {"ema5": 99, "ema25": 102, "vwap": 100, "atr": 0}
        )
        self.assertFalse(blocked_missing_atr)
        self.assertIsNone(missing_metrics["spread_atr_ratio"])

    def test_pdl_quality_gate_requires_50000_previous_day_volume(self):
        candles = [
            {"low": 101, "volume": 25000},
            {"low": 98, "volume": 25000},
        ]
        result = evaluate_previous_day_pdl(candles)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["pdl"], 98)
        self.assertEqual(result["total_volume"], 50000)
        thin = evaluate_previous_day_pdl([{"low": 98, "volume": 49999}])
        self.assertFalse(thin["eligible"])
        self.assertIsNone(thin["pdl"])
        self.assertEqual(thin["reason"], "PREVIOUS_DAY_VOLUME_BELOW_MINIMUM")
        missing = evaluate_previous_day_pdl([])
        self.assertEqual(missing["reason"], "NO_PREVIOUS_DAY_CANDLES")

    def test_empty_quote_batch_is_no_market_data(self):
        audit = build_spread_candidates_with_audit([], [])
        self.assertEqual(audit["event"], "NO_MARKET_DATA")

    def test_rejects_boundary_and_wrong_side_and_stale_snapshot(self):
        self.assertEqual(build_spread_candidates(
            [self.quote("S", 48000, "PE", 300)],
            [self.quote("H", 47700, "PE", 100)],
        ), [])
        self.assertEqual(build_spread_candidates(
            [self.quote("S", 48000, "PE", 299)],
            [self.quote("H", 47700, "PE", 139)],
        ), [])
        self.assertEqual(build_spread_candidates(
            [self.quote("S", 48000, "PE", 299)],
            [self.quote("H", 48100, "PE", 100)],
        ), [])
        self.assertEqual(build_spread_candidates(
            [self.quote("S", 48000, "PE", 299)],
            [self.quote("H", 47700, "PE", 100, snapshot="s2")],
        ), [])


    def test_selects_lowest_max_loss_per_lot_and_returns_audit_log(self):
        shorts = [
            self.quote("S1", 48000, "PE", 299.5),
            self.quote("S2", 48100, "PE", 280.0),
        ]
        hedges = [
            self.quote("H1", 47700, "PE", 139.0),
            self.quote("H2", 47800, "PE", 110.0),
        ]
        candidates = build_spread_candidates(shorts, hedges)
        decision = select_best_spread_candidate(candidates)
        self.assertIsNotNone(decision)
        self.assertEqual(decision["event"], "BANKNIFTY_SPREAD_PAIR_SELECTED")
        self.assertEqual(decision["selection_rule"], "minimum_max_loss_per_lot")
        self.assertEqual(decision["valid_candidate_count"], len(candidates))
        self.assertEqual(
            decision["selected"]["max_loss_per_lot"],
            min(c["max_loss_per_unit"] * c["lot_size"] for c in candidates),
        )
        self.assertEqual(decision["selected"]["net_credit"], decision["candidate"]["net_credit"])
        self.assertIsNone(select_best_spread_candidate([]))


class BankNiftySignalAndExitTests(unittest.TestCase):
    def setUp(self):
        self.short = {"symbol": "SHORT", "token": "1", "strike": 48000, "option_type": "PE",
                      "expiry": "2027-01-28", "lot_size": 30}
        self.hedge = {"symbol": "HEDGE", "token": "2", "strike": 47700, "option_type": "PE",
                      "expiry": "2027-01-28", "lot_size": 30}

    def test_bearish_direction_signal_prioritizes_ema_then_pdl_fallback(self):
        old = {"ema5": 101, "vwap": 100, "ema25": 102, "close": 101}
        new = {"ema5": 99, "vwap": 100, "ema25": 102, "close": 99}
        ema_signal = evaluate_bearish_direction_signal([old, new], pdl=100)
        self.assertEqual(ema_signal["direction"], "bearish")
        self.assertEqual(ema_signal["option_type"], "CE")
        self.assertEqual(ema_signal["signal_source"], "EMA_VWAP")

        pdl_signal = evaluate_bearish_direction_signal(
            [{"close": 101}, {"close": 99}], pdl=100,
        )
        self.assertEqual(pdl_signal["signal_source"], "PDL")
        self.assertEqual(pdl_signal["signal_priority"], 2)
        already_used = evaluate_bearish_direction_signal(
            [{"close": 101}, {"close": 99}], pdl=100,
            pdl_fired_today={"CE": True},
        )
        self.assertEqual(already_used["event"], "NO_DIRECTIONAL_SIGNAL")

    def test_fresh_ema_vwap_transition(self):
        old = {"ema5": 101, "vwap": 100, "ema25": 102}
        new = {"ema5": 99, "vwap": 100, "ema25": 102}
        self.assertTrue(is_fresh_crossover_signal([old, new]))
        self.assertFalse(is_fresh_crossover_signal([new, new]))

    def test_pdl_requires_confirmed_cross_below(self):
        self.assertTrue(is_fresh_pdl_breakdown_signal([{"close": 101}, {"close": 99}], 100))
        self.assertFalse(is_fresh_pdl_breakdown_signal([{"close": 99}, {"close": 98}], 100))

    def test_entry_filter_is_applied_to_actual_proposed_entry(self):
        candle = {"low": 200, "high": 240, "vwap": 230, "close": 210}
        with self.assertRaisesRegex(ValueError, "Net credit"):
            compute_pending_signal(candle, self.short, self.hedge, 70)

        signal = compute_pending_signal(candle, self.short, self.hedge, 50)
        self.assertEqual(signal["entry_limit"], 216.0)
        self.assertEqual(signal["net_credit"], 166.0)
        self.assertEqual(signal["signal_source"], "EMA_VWAP")

    def test_pdl_entry_uses_close_and_applies_same_credit_gate(self):
        candle = {"low": 180, "high": 220, "vwap": 210, "close": 205}
        signal = compute_pending_signal_pdl(candle, self.short, self.hedge, 40, 210)
        self.assertEqual(signal["entry_limit"], 205.0)
        self.assertEqual(signal["net_credit"], 165.0)
        self.assertEqual(signal["signal_source"], "PDL")

    def test_nifty_pending_order_precedence_and_cutoffs_are_preserved(self):
        active = {"signal_source": "EMA_VWAP", "entry_limit": 210}
        invalid_setup = [{"ema5": 101, "vwap": 100, "ema25": 102}]
        latest = {"high": 211}
        # Fill wins over an invalidated EMA/VWAP setup.
        self.assertEqual(
            pending_signal_action(active, latest, invalid_setup, 0, dt.time(10, 0))["action"],
            "FILL",
        )
        # PDL pending orders do not have the EMA/VWAP cancellation check.
        pdl = {"signal_source": "PDL", "entry_limit": 210}
        self.assertEqual(
            pending_signal_action(pdl, {"high": 200}, invalid_setup, 0, dt.time(10, 0))["action"],
            "REST",
        )
        self.assertEqual(
            pending_signal_action(active, {"high": 200}, invalid_setup, 0, dt.time(10, 0))["action"],
            "CANCEL_SETUP",
        )
        self.assertEqual(
            pending_signal_action(pdl, {"high": 200}, [], 4, dt.time(10, 0))["action"],
            "EXPIRE",
        )
        self.assertEqual(
            pending_signal_action(pdl, {"high": 250}, [], 0, dt.time(15, 20))["action"],
            "CANCEL_EOD",
        )
        self.assertTrue(can_scan_for_new_signal(dt.time(14, 54)))
        self.assertFalse(can_scan_for_new_signal(dt.time(14, 55)))
        self.assertTrue(can_fire_pdl("PE", {}))
        self.assertFalse(can_fire_pdl("PE", {"PE": True}))

    def test_supertrend_stop_only_tightens_and_eod_has_priority(self):
        self.assertEqual(tighten_supertrend_stop(250, 240), 240)
        self.assertEqual(tighten_supertrend_stop(240, 255), 240)
        self.assertEqual(
            should_exit_spread(260, 250, dt.time(14, 55)),
            "SUPERTREND_SL",
        )
        self.assertEqual(
            should_exit_spread(260, 250, dt.time(15, 20)),
            "EOD",
        )
        self.assertIsNone(should_exit_spread(240, 250, dt.time(15, 0)))
