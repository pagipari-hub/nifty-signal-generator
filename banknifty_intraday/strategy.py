"""Bank Nifty intraday credit-spread rules.

This module deliberately contains no broker order-placement code. It reuses
verified Nifty sell-side signal/exit mathematics while keeping Bank Nifty
contract discovery and spread screening separate from the Nifty runner.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Iterable, Mapping, Sequence

BANKNIFTY_NAME = "BANKNIFTY"
OPTION_EXCHANGE = "NFO"
OPTION_INSTRUMENT_TYPE = "OPTIDX"

# User-approved screening limits. Both comparisons are intentionally strict.
MAX_SHORT_PREMIUM = 300.0       # short option premium must be < ₹300
MIN_NET_CREDIT = 160.0           # short premium less hedge premium must be > ₹160

# Exact carryover from the existing Nifty sell-side implementation.
ENTRY_PULLBACK_FRACTION = 0.40
LOW_PREMIUM_SL_THRESHOLD = 99.0
LOW_PREMIUM_SL_MIN_PCT = 0.10
TARGET_RISK_REWARD = 2           # retained as metadata; NOT an open-position exit
SUPERTREND_ATR_PERIOD = 10
SUPERTREND_MULTIPLIER = 2.0
SELL_SCAN_CUTOFF = dt.time(14, 55)
EOD_SQUARE_OFF = dt.time(15, 20)
PENDING_MAX_CANDLES = 5
TICK_SIZE = 0.50


def _expiry_code(expiry: dt.date | str) -> str:
    if isinstance(expiry, dt.datetime):
        expiry = expiry.date()
    if isinstance(expiry, dt.date):
        return expiry.strftime("%d%b%Y").upper()
    parsed = dt.date.fromisoformat(str(expiry)[:10])
    return parsed.strftime("%d%b%Y").upper()


def resolve_option_contract(
    instruments: Iterable[Mapping[str, Any]],
    expiry: dt.date | str,
    strike: float,
    option_type: str,
) -> dict[str, Any] | None:
    """Resolve an exact BANKNIFTY OPTIDX contract from Angel One's master.

    No guessed symbol, token, or lot-size fallback is permitted. Angel One's
    instrument-master strike field is stored in paise-style units (÷100),
    matching the existing NIFTY resolver.
    """
    option_type = option_type.upper()
    if option_type not in {"CE", "PE"}:
        raise ValueError("option_type must be CE or PE")

    expiry_code = _expiry_code(expiry)
    for inst in instruments:
        if (
            inst.get("name") != BANKNIFTY_NAME
            or inst.get("exch_seg") != OPTION_EXCHANGE
            or inst.get("instrumenttype") != OPTION_INSTRUMENT_TYPE
            or inst.get("expiry") != expiry_code
            or not str(inst.get("symbol", "")).endswith(option_type)
        ):
            continue
        try:
            master_strike = float(inst["strike"]) / 100.0
            lot_size = int(inst["lotsize"])
            token = str(inst["token"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isclose(master_strike, float(strike), abs_tol=0.001) and lot_size > 0 and token:
            return {
                "name": BANKNIFTY_NAME,
                "symbol": inst["symbol"],
                "token": token,
                "strike": master_strike,
                "option_type": option_type,
                "expiry": expiry_code,
                "lot_size": lot_size,
                "exchange": OPTION_EXCHANGE,
            }
    return None


def available_strikes(
    instruments: Iterable[Mapping[str, Any]],
    expiry: dt.date | str,
    option_type: str,
) -> list[float]:
    """Return strikes actually present in the master; no fixed step is assumed."""
    expiry_code = _expiry_code(expiry)
    option_type = option_type.upper()
    values: set[float] = set()
    for inst in instruments:
        if (
            inst.get("name") == BANKNIFTY_NAME
            and inst.get("exch_seg") == OPTION_EXCHANGE
            and inst.get("instrumenttype") == OPTION_INSTRUMENT_TYPE
            and inst.get("expiry") == expiry_code
            and str(inst.get("symbol", "")).endswith(option_type)
        ):
            try:
                values.add(float(inst["strike"]) / 100.0)
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(values)


def nearest_available_strike(spot_price: float, strikes: Sequence[float]) -> float:
    """Choose the nearest listed strike, using the real master strike ladder."""
    if not strikes:
        raise ValueError("No listed strikes supplied")
    return min((float(s) for s in strikes), key=lambda s: (abs(s - spot_price), s))


def _quote_value(quote: Mapping[str, Any], key: str) -> float:
    value = float(quote[key])
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{key} must be a finite positive number")
    return value


def build_spread_candidates(
    short_quotes: Iterable[Mapping[str, Any]],
    hedge_quotes: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Enumerate all user-eligible defined-risk vertical credit spreads.

    Quote records must include: symbol, token, strike, option_type, expiry,
    lot_size, ltp and snapshot_id. A matching snapshot_id is required so the
    two legs are not silently paired across unrelated quote batches.

    The long leg must be further OTM, same expiry/type and same lot size.
    No wing width, strike offset, or preferred candidate ranking is invented.
    """
    hedges = list(hedge_quotes)
    candidates: list[dict[str, Any]] = []
    for short in short_quotes:
        try:
            short_ltp = _quote_value(short, "ltp")
            short_strike = float(short["strike"])
            short_lot = int(short["lot_size"])
            option_type = str(short["option_type"]).upper()
            if option_type not in {"CE", "PE"} or short_ltp >= MAX_SHORT_PREMIUM:
                continue
            if not short.get("snapshot_id"):
                continue
        except (KeyError, TypeError, ValueError):
            continue

        for hedge in hedges:
            try:
                hedge_ltp = _quote_value(hedge, "ltp")
                hedge_strike = float(hedge["strike"])
                hedge_lot = int(hedge["lot_size"])
                net_credit = short_ltp - hedge_ltp
                same_contract_family = (
                    str(hedge["option_type"]).upper() == option_type
                    and str(hedge["expiry"]) == str(short["expiry"])
                    and hedge_lot == short_lot
                    and hedge.get("snapshot_id") == short.get("snapshot_id")
                )
                protective = (
                    hedge_strike < short_strike if option_type == "PE"
                    else hedge_strike > short_strike
                )
                spread_width = abs(short_strike - hedge_strike)
                # A debit/credit larger than the defined strike width is
                # inconsistent with a conventional vertical spread quote.
                if (
                    not same_contract_family
                    or not protective
                    or net_credit <= MIN_NET_CREDIT
                    or net_credit >= spread_width
                ):
                    continue
                candidates.append({
                    "underlying": BANKNIFTY_NAME,
                    "option_type": option_type,
                    "expiry": str(short["expiry"]),
                    "short_leg": dict(short),
                    "hedge_leg": dict(hedge),
                    "short_premium": short_ltp,
                    "hedge_premium": hedge_ltp,
                    "net_credit": net_credit,
                    "lot_size": short_lot,
                    "max_loss_per_unit": (spread_width - net_credit),
                    "spread_width": spread_width,
                    "snapshot_id": short["snapshot_id"],
                })
            except (KeyError, TypeError, ValueError):
                continue
    return candidates



def select_best_spread_candidate(candidates: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Select the valid pair with the lowest maximum loss per lot.

    Ties are resolved deterministically: higher net credit first, then
    lexicographically by short and hedge symbols. The returned audit record
    is intended for the strategy decision log, including the complete ranked
    valid-candidate list and the selected pair's exact inputs.
    """
    valid = [dict(candidate) for candidate in candidates]
    if not valid:
        return None

    def rank(candidate: Mapping[str, Any]) -> tuple[float, float, str, str]:
        max_loss_per_lot = float(candidate["max_loss_per_unit"]) * int(candidate["lot_size"])
        return (
            max_loss_per_lot,
            -float(candidate["net_credit"]),
            str(candidate["short_leg"].get("symbol", "")),
            str(candidate["hedge_leg"].get("symbol", "")),
        )

    ranked = sorted(valid, key=rank)
    selected = ranked[0]
    selected_max_loss_per_lot = float(selected["max_loss_per_unit"]) * int(selected["lot_size"])
    return {
        "event": "BANKNIFTY_SPREAD_PAIR_SELECTED",
        "selection_rule": "minimum_max_loss_per_lot",
        "tie_breakers": ["higher_net_credit", "short_symbol_ascending", "hedge_symbol_ascending"],
        "thresholds": {
            "short_premium_strictly_below": MAX_SHORT_PREMIUM,
            "net_credit_strictly_above": MIN_NET_CREDIT,
        },
        "valid_candidate_count": len(ranked),
        "ranked_candidates": [
            {
                "short_symbol": item["short_leg"].get("symbol"),
                "hedge_symbol": item["hedge_leg"].get("symbol"),
                "short_strike": item["short_leg"].get("strike"),
                "hedge_strike": item["hedge_leg"].get("strike"),
                "short_premium": item["short_premium"],
                "hedge_premium": item["hedge_premium"],
                "net_credit": item["net_credit"],
                "spread_width": item["spread_width"],
                "lot_size": item["lot_size"],
                "max_loss_per_unit": item["max_loss_per_unit"],
                "max_loss_per_lot": float(item["max_loss_per_unit"]) * int(item["lot_size"]),
                "snapshot_id": item["snapshot_id"],
            }
            for item in ranked
        ],
        "selected": {
            "short_symbol": selected["short_leg"].get("symbol"),
            "hedge_symbol": selected["hedge_leg"].get("symbol"),
            "short_strike": selected["short_leg"].get("strike"),
            "hedge_strike": selected["hedge_leg"].get("strike"),
            "short_premium": selected["short_premium"],
            "hedge_premium": selected["hedge_premium"],
            "net_credit": selected["net_credit"],
            "spread_width": selected["spread_width"],
            "lot_size": selected["lot_size"],
            "max_loss_per_unit": selected["max_loss_per_unit"],
            "max_loss_per_lot": selected_max_loss_per_lot,
            "snapshot_id": selected["snapshot_id"],
        },
        "candidate": selected,
    }

def _condition_holds(row: Mapping[str, Any]) -> bool:
    try:
        return (
            float(row["ema5"]) < float(row["vwap"])
            and float(row["ema25"]) > float(row["ema5"])
            and float(row["ema25"]) > float(row["vwap"])
        )
    except (KeyError, TypeError, ValueError):
        return False


def is_fresh_crossover_signal(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Nifty's fresh transition rule: current condition true, previous false."""
    return len(rows) >= 2 and _condition_holds(rows[-1]) and not _condition_holds(rows[-2])


def is_fresh_pdl_breakdown_signal(rows: Sequence[Mapping[str, Any]], pdl: float | None) -> bool:
    """Nifty's fallback: latest closed premium candle crosses below its PDL."""
    if len(rows) < 2 or pdl is None:
        return False
    try:
        return float(rows[-1]["close"]) < pdl <= float(rows[-2]["close"])
    except (KeyError, TypeError, ValueError):
        return False


def round_to_tick(price: float) -> float:
    return round(float(price) / TICK_SIZE) * TICK_SIZE


def _risk_levels(entry_limit: float, stop_reference: float) -> tuple[float, float]:
    stop = float(stop_reference)
    if entry_limit < LOW_PREMIUM_SL_THRESHOLD:
        stop = max(stop, entry_limit * (1 + LOW_PREMIUM_SL_MIN_PCT))
    stop = round_to_tick(stop)
    risk = stop - entry_limit
    target_metadata = round_to_tick(entry_limit - TARGET_RISK_REWARD * risk)
    return stop, target_metadata


def _validate_vertical_legs(short_leg: Mapping[str, Any], hedge_leg: Mapping[str, Any]) -> None:
    option_type = str(short_leg.get("option_type", "")).upper()
    if option_type not in {"CE", "PE"} or str(hedge_leg.get("option_type", "")).upper() != option_type:
        raise ValueError("Both legs must use the same CE or PE option type")
    if str(short_leg.get("expiry")) != str(hedge_leg.get("expiry")):
        raise ValueError("Both legs must have the same expiry")
    if int(short_leg.get("lot_size", 0)) <= 0 or int(short_leg.get("lot_size", 0)) != int(hedge_leg.get("lot_size", 0)):
        raise ValueError("Both legs must have the same verified positive lot size")
    short_strike = float(short_leg["strike"])
    hedge_strike = float(hedge_leg["strike"])
    if option_type == "PE" and hedge_strike >= short_strike:
        raise ValueError("Put hedge must be further OTM: lower strike than short put")
    if option_type == "CE" and hedge_strike <= short_strike:
        raise ValueError("Call hedge must be further OTM: higher strike than short call")


def _check_credit(entry_limit: float, hedge_entry_price: float) -> float:
    if not math.isfinite(entry_limit) or entry_limit <= 0:
        raise ValueError("Proposed short entry premium must be positive")
    if entry_limit >= MAX_SHORT_PREMIUM:
        raise ValueError("Short-leg entry premium must be below ₹300")
    if not math.isfinite(hedge_entry_price) or hedge_entry_price <= 0:
        raise ValueError("Hedge entry premium must be a finite positive number")
    net_credit = entry_limit - hedge_entry_price
    if net_credit <= MIN_NET_CREDIT:
        raise ValueError("Net credit after hedge cost must be above ₹160")
    return net_credit


def compute_pending_signal(
    trigger_candle: Mapping[str, Any],
    short_leg: Mapping[str, Any],
    hedge_leg: Mapping[str, Any],
    hedge_entry_price: float,
) -> dict[str, Any]:
    """Nifty EMA/VWAP entry price + pending-phase stop, with BN credit gates."""
    _validate_vertical_legs(short_leg, hedge_leg)
    entry = round_to_tick(
        float(trigger_candle["low"])
        + ENTRY_PULLBACK_FRACTION * (float(trigger_candle["high"]) - float(trigger_candle["low"]))
    )
    net_credit = _check_credit(entry, float(hedge_entry_price))
    stop, target_metadata = _risk_levels(entry, max(float(trigger_candle["high"]), float(trigger_candle["vwap"])))
    return {
        "underlying": BANKNIFTY_NAME,
        "signal_source": "EMA_VWAP",
        "short_leg": dict(short_leg),
        "hedge_leg": dict(hedge_leg),
        "option_type": short_leg["option_type"],
        "entry_limit": entry,
        "hedge_entry_price": float(hedge_entry_price),
        "net_credit": net_credit,
        "pending_sl": stop,
        "target_metadata_only": target_metadata,
        "max_wait_candles": 5,
        "timeframe_minutes": 5,
    }


def compute_pending_signal_pdl(
    trigger_candle: Mapping[str, Any],
    short_leg: Mapping[str, Any],
    hedge_leg: Mapping[str, Any],
    hedge_entry_price: float,
    pdl: float,
) -> dict[str, Any]:
    """Nifty PDL fallback entry: breakdown close as limit, trigger high as stop."""
    _validate_vertical_legs(short_leg, hedge_leg)
    entry = round_to_tick(float(trigger_candle["close"]))
    net_credit = _check_credit(entry, float(hedge_entry_price))
    stop, target_metadata = _risk_levels(entry, float(trigger_candle["high"]))
    return {
        "underlying": BANKNIFTY_NAME,
        "signal_source": "PDL",
        "short_leg": dict(short_leg),
        "hedge_leg": dict(hedge_leg),
        "option_type": short_leg["option_type"],
        "entry_limit": entry,
        "hedge_entry_price": float(hedge_entry_price),
        "net_credit": net_credit,
        "pending_sl": stop,
        "target_metadata_only": target_metadata,
        "pdl": float(pdl),
        "max_wait_candles": 5,
        "timeframe_minutes": 5,
    }


def compute_supertrend_upper(candles: Sequence[Mapping[str, Any]], period: int = SUPERTREND_ATR_PERIOD,
                             multiplier: float = SUPERTREND_MULTIPLIER) -> float | None:
    """Return the latest final upper band using Nifty's Wilder-EWM recurrence."""
    if period <= 0 or multiplier <= 0:
        raise ValueError("period and multiplier must be positive")
    if not candles:
        return None

    tr_values: list[float] = []
    previous_close: float | None = None
    for candle in candles:
        high, low, close = float(candle["high"]), float(candle["low"]), float(candle["close"])
        tr = high - low if previous_close is None else max(
            high - low, abs(high - previous_close), abs(low - previous_close)
        )
        tr_values.append(tr)
        previous_close = close

    atr = tr_values[0]
    final_upper: list[float] = []
    final_lower: list[float] = []
    previous_close = None
    previous_upper = None
    previous_lower = None
    previous_supertrend = None

    for i, candle in enumerate(candles):
        high, low, close = float(candle["high"]), float(candle["low"]), float(candle["close"])
        if i == 0:
            atr = tr_values[0]
        else:
            atr = (1 - 1 / period) * atr + (1 / period) * tr_values[i]
        basic_upper = (high + low) / 2 + multiplier * atr
        basic_lower = (high + low) / 2 - multiplier * atr

        if i == 0:
            upper, lower = basic_upper, basic_lower
            supertrend = upper
        else:
            upper = basic_upper if basic_upper < previous_upper or previous_close > previous_upper else previous_upper
            lower = basic_lower if basic_lower > previous_lower or previous_close < previous_lower else previous_lower
            if previous_supertrend == previous_upper:
                supertrend = upper if close <= upper else lower
            else:
                supertrend = lower if close >= lower else upper

        final_upper.append(upper)
        final_lower.append(lower)
        previous_upper, previous_lower = upper, lower
        previous_close, previous_supertrend = close, supertrend

    return final_upper[-1]


def tighten_supertrend_stop(current_stop: float, live_upper_band: float) -> float:
    """For a short option position, tighten only: new stop is min(old, ST upper)."""
    if current_stop <= 0 or live_upper_band <= 0:
        raise ValueError("Stop values must be positive")
    return min(float(current_stop), float(live_upper_band))


def can_scan_for_new_signal(now: dt.datetime | dt.time) -> bool:
    """Nifty sell-side new-entry cutoff: new signals only before 14:55 IST."""
    clock = now.timetz().replace(tzinfo=None) if isinstance(now, dt.datetime) else now
    return clock < SELL_SCAN_CUTOFF


def can_fire_pdl(option_type: str, pdl_fired_today: Mapping[str, bool]) -> bool:
    """Nifty PDL fallback is limited to one fired signal per option type/session."""
    return not bool(pdl_fired_today.get(str(option_type).upper(), False))


def pending_signal_action(
    pending: Mapping[str, Any],
    latest_candle: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    candles_waited: int,
    now: dt.datetime | dt.time,
) -> dict[str, Any]:
    """Mirror Nifty pending-order precedence without placing or simulating orders.

    EOD discard comes first; then limit fill; then EMA/VWAP setup cancellation
    (PDL signals have no setup-cancellation rule); then five-candle expiry.
    """
    clock = now.timetz().replace(tzinfo=None) if isinstance(now, dt.datetime) else now
    if clock >= EOD_SQUARE_OFF:
        return {"action": "CANCEL_EOD", "candles_waited": candles_waited}
    if float(latest_candle["high"]) >= float(pending["entry_limit"]):
        return {"action": "FILL", "candles_waited": candles_waited}
    source = str(pending.get("signal_source", "EMA_VWAP")).upper()
    if source != "PDL" and (not rows or not _condition_holds(rows[-1])):
        return {"action": "CANCEL_SETUP", "candles_waited": candles_waited}
    next_waited = int(candles_waited) + 1
    if next_waited >= PENDING_MAX_CANDLES:
        return {"action": "EXPIRE", "candles_waited": next_waited}
    return {"action": "REST", "candles_waited": next_waited}


def should_exit_spread(candle_high: float, stop_price: float, now: dt.datetime | dt.time) -> str | None:
    """Nifty exit priority: 15:20 EOD flatten, otherwise intrabar high touches stop."""
    clock = now.timetz().replace(tzinfo=None) if isinstance(now, dt.datetime) else now
    if clock >= EOD_SQUARE_OFF:
        return "EOD"
    if float(candle_high) >= float(stop_price):
        return "SUPERTREND_SL"
    return None
