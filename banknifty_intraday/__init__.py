"""Bank Nifty intraday credit-spread research module. No order placement."""

from .strategy import (
    BANKNIFTY_NAME,
    MAX_SHORT_PREMIUM,
    MIN_NET_CREDIT,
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
    tighten_supertrend_stop,
)

__all__ = [
    "BANKNIFTY_NAME",
    "MAX_SHORT_PREMIUM",
    "MIN_NET_CREDIT",
    "build_spread_candidates",
    "build_spread_candidates_with_audit",
    "build_directional_spread_decision",
    "compute_squeeze_metrics",
    "is_sell_squeeze_blocked",
    "evaluate_previous_day_pdl",
    "select_hedge_for_pending_entry",
    "prepare_pending_signal",
    "evaluate_bearish_direction_signal",
    "can_fire_pdl",
    "can_scan_for_new_signal",
    "compute_pending_signal",
    "compute_pending_signal_pdl",
    "is_fresh_crossover_signal",
    "is_fresh_pdl_breakdown_signal",
    "nearest_available_strike",
    "pending_signal_action",
    "resolve_option_contract",
    "should_exit_spread",
    "tighten_supertrend_stop",
]

from .angelone import (
    fetch_banknifty_quote_snapshot,
    fetch_banknifty_index_candles,
    scan_banknifty_credit_spread,
    normalize_option_contracts,
    resolve_banknifty_index_contract,
)

__all__ += [
    "fetch_banknifty_quote_snapshot",
    "fetch_banknifty_index_candles",
    "scan_banknifty_credit_spread",
    "normalize_option_contracts",
    "resolve_banknifty_index_contract",
]

from .decision_log import append_decision_event

__all__ += ["append_decision_event"]

from .state_machine import advance_open_position_state, advance_pending_state

__all__ += ["advance_open_position_state", "advance_pending_state"]


from .websocket_feed import (
    WEBSOCKET_MAX_TOKENS,
    build_snapshot_from_ticks,
    collect_banknifty_websocket_snapshot,
    scan_banknifty_credit_spread_websocket,
)

__all__ += [
    "WEBSOCKET_MAX_TOKENS",
    "build_snapshot_from_ticks",
    "collect_banknifty_websocket_snapshot",
    "scan_banknifty_credit_spread_websocket",
]
