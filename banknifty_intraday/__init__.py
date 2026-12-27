"""Bank Nifty intraday credit-spread research module. No order placement."""

from .strategy import (
    BANKNIFTY_NAME,
    MAX_SHORT_PREMIUM,
    MIN_NET_CREDIT,
    build_spread_candidates,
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
