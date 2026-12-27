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


def build_spread_candidates_with_audit(
    short_quotes: Iterable[Mapping[str, Any]],
    hedge_quotes: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Find the nearest further-OTM hedge that clears the credit/risk rules.

    For each eligible short, walk the real listed hedge ladder from nearest
    further OTM outward. A net credit <= ₹160 is a retry condition, not a
    terminal rejection. Stop at the first hedge with credit > ₹160 and a
    valid defined-risk vertical. Quote family and snapshot must match.
    """
    shorts = list(short_quotes)
    hedges = list(hedge_quotes)
    candidates: list[dict[str, Any]] = []
    short_audits: list[dict[str, Any]] = []
    totals = {
        "short_quotes_seen": len(shorts),
        "short_premium_at_or_above_300": 0,
        "invalid_short_quote": 0,
        "short_quotes_without_snapshot": 0,
        "short_options_with_no_eligible_hedge": 0,
        "hedge_quotes_examined": 0,
        "hedges_skipped_family_or_snapshot": 0,
        "hedges_skipped_wrong_otm_side": 0,
        "hedges_tried_credit_at_or_below_160": 0,
        "hedges_skipped_invalid_spread_geometry": 0,
        "short_options_exhausted_without_pair": 0,
    }

    for short in shorts:
        try:
            short_ltp = _quote_value(short, "ltp")
            short_strike = float(short["strike"])
            short_lot = int(short["lot_size"])
            option_type = str(short["option_type"]).upper()
            expiry = str(short["expiry"])
            if option_type not in {"CE", "PE"} or short_lot <= 0:
                raise ValueError("invalid short contract fields")
        except (KeyError, TypeError, ValueError):
            totals["invalid_short_quote"] += 1
            continue

        if short_ltp >= MAX_SHORT_PREMIUM:
            totals["short_premium_at_or_above_300"] += 1
            continue
        if not short.get("snapshot_id"):
            totals["short_quotes_without_snapshot"] += 1
            continue

        eligible: list[Mapping[str, Any]] = []
        for hedge in hedges:
            try:
                hedge_type = str(hedge["option_type"]).upper()
                hedge_expiry = str(hedge["expiry"])
                hedge_lot = int(hedge["lot_size"])
                hedge_strike = float(hedge["strike"])
            except (KeyError, TypeError, ValueError):
                totals["hedges_skipped_family_or_snapshot"] += 1
                continue
            if (hedge_type != option_type or hedge_expiry != expiry
                    or hedge_lot != short_lot
                    or hedge.get("snapshot_id") != short.get("snapshot_id")):
                totals["hedges_skipped_family_or_snapshot"] += 1
                continue
            protective = (hedge_strike < short_strike if option_type == "PE"
                          else hedge_strike > short_strike)
            if not protective:
                totals["hedges_skipped_wrong_otm_side"] += 1
                continue
            eligible.append(hedge)

        # PE hedges: nearest lower strike first (descending).
        # CE hedges: nearest higher strike first (ascending).
        eligible.sort(
            key=lambda h: float(h["strike"]),
            reverse=(option_type == "PE"),
        )
        if not eligible:
            totals["short_options_with_no_eligible_hedge"] += 1
            short_audits.append({
                "short_symbol": short.get("symbol"),
                "event": "SHORT_OPTION_EXHAUSTED",
                "hedge_strikes_examined": 0,
                "reason": "NO_ELIGIBLE_FURTHER_OTM_HEDGE",
            })
            continue

        attempts = 0
        credit_retries = 0
        geometry_retries = 0
        selected_candidate = None
        for hedge in eligible:
            attempts += 1
            totals["hedge_quotes_examined"] += 1
            try:
                hedge_ltp = _quote_value(hedge, "ltp")
                hedge_strike = float(hedge["strike"])
            except (KeyError, TypeError, ValueError):
                totals["hedges_skipped_family_or_snapshot"] += 1
                continue

            net_credit = short_ltp - hedge_ltp
            if net_credit <= MIN_NET_CREDIT:
                credit_retries += 1
                totals["hedges_tried_credit_at_or_below_160"] += 1
                continue

            spread_width = abs(short_strike - hedge_strike)
            if net_credit >= spread_width:
                geometry_retries += 1
                totals["hedges_skipped_invalid_spread_geometry"] += 1
                continue

            selected_candidate = {
                "underlying": BANKNIFTY_NAME,
                "option_type": option_type,
                "expiry": expiry,
                "short_leg": dict(short),
                "hedge_leg": dict(hedge),
                "short_premium": short_ltp,
                "hedge_premium": hedge_ltp,
                "net_credit": net_credit,
                "lot_size": short_lot,
                "max_loss_per_unit": spread_width - net_credit,
                "spread_width": spread_width,
                "snapshot_id": short["snapshot_id"],
                "hedge_strikes_examined": attempts,
            }
            candidates.append(selected_candidate)
            break

        if selected_candidate:
            short_audits.append({
                "short_symbol": short.get("symbol"),
                "event": "NEAREST_VALID_HEDGE_FOUND",
                "hedge_strikes_examined": attempts,
                "credit_threshold_retries": credit_retries,
                "invalid_geometry_retries": geometry_retries,
                "selected_hedge_symbol": selected_candidate["hedge_leg"].get("symbol"),
                "selected_net_credit": selected_candidate["net_credit"],
                "snapshot_id": short["snapshot_id"],
            })
        else:
            totals["short_options_exhausted_without_pair"] += 1
            short_audits.append({
                "short_symbol": short.get("symbol"),
                "event": "SHORT_OPTION_EXHAUSTED",
                "hedge_strikes_examined": attempts,
                "credit_threshold_retries": credit_retries,
                "invalid_geometry_retries": geometry_retries,
                "reason": "HEDGE_LADDER_EXHAUSTED",
                "snapshot_id": short["snapshot_id"],
            })

    if not shorts or not hedges:
        event = "NO_MARKET_DATA"
    elif not candidates:
        event = "NO_VALID_SPREAD_PAIR"
    else:
        event = "SPREAD_CANDIDATES_FOUND"

    return {
        "event": event,
        "selection_rule": "nearest_further_otm_hedge_that_clears_credit_and_defined_risk",
        "thresholds": {
            "short_premium_strictly_below": MAX_SHORT_PREMIUM,
            "net_credit_strictly_above": MIN_NET_CREDIT,
        },
        "valid_candidate_count": len(candidates),
        "candidates": candidates,
        "counts": totals,
        "short_option_audits": short_audits,
    }


def build_spread_candidates(
    short_quotes: Iterable[Mapping[str, Any]],
    hedge_quotes: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compatibility wrapper returning the valid candidates only."""
    return build_spread_candidates_with_audit(short_quotes, hedge_quotes)["candidates"]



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


def build_directional_spread_decision(
    direction: str | None,
    expiry: dt.date | str,
    snapshot_id: str | None,
    short_quotes: Iterable[Mapping[str, Any]],
    hedge_quotes: Iterable[Mapping[str, Any]],
    session_date: dt.date | str | None = None,
    signal_source: str | None = None,
    signal_id: str | None = None,
) -> dict[str, Any]:
    """Connect a classified market direction to one auditable spread decision.

    Direction mapping is explicit: bullish -> PE credit spread; bearish ->
    CE credit spread. Only quotes from the requested expiry, option family,
    and exact snapshot are considered. No signal or unusable quote context
    can never be mistaken for a no-opportunity result.
    """
    normalized_direction = str(direction or "").strip().lower()
    option_type_by_direction = {"bullish": "PE", "bearish": "CE"}
    context = {
        "underlying": BANKNIFTY_NAME,
        "session_date": str(session_date) if session_date is not None else None,
        "expiry": _expiry_code(expiry),
        "direction": normalized_direction or None,
        "signal_source": signal_source,
        "signal_id": signal_id,
        "snapshot_id": snapshot_id,
    }
    if normalized_direction not in option_type_by_direction:
        return {
            "event": "NO_DIRECTIONAL_SIGNAL" if not normalized_direction else "INVALID_DIRECTION",
            **context,
            "reason": "direction_must_be_bullish_or_bearish",
            "valid_candidate_count": 0,
        }
    if not snapshot_id:
        return {
            "event": "NO_MARKET_DATA",
            **context,
            "reason": "MISSING_QUOTE_SNAPSHOT_ID",
            "valid_candidate_count": 0,
        }

    option_type = option_type_by_direction[normalized_direction]
    expiry_code = _expiry_code(expiry)
    shorts = list(short_quotes)
    hedges = list(hedge_quotes)
    matching_shorts = [
        q for q in shorts
        if str(q.get("option_type", "")).upper() == option_type
        and str(q.get("expiry", "")) in {expiry_code, str(expiry), str(expiry)[:10]}
        and q.get("snapshot_id") == snapshot_id
    ]
    matching_hedges = [
        q for q in hedges
        if str(q.get("option_type", "")).upper() == option_type
        and str(q.get("expiry", "")) in {expiry_code, str(expiry), str(expiry)[:10]}
        and q.get("snapshot_id") == snapshot_id
    ]
    if not matching_shorts or not matching_hedges:
        return {
            "event": "NO_MARKET_DATA",
            **context,
            "option_type": option_type,
            "reason": "NO_QUOTES_FOR_REQUESTED_EXPIRY_DIRECTION_AND_SNAPSHOT",
            "input_short_quote_count": len(shorts),
            "input_hedge_quote_count": len(hedges),
            "matching_short_quote_count": len(matching_shorts),
            "matching_hedge_quote_count": len(matching_hedges),
            "valid_candidate_count": 0,
        }

    audit = build_spread_candidates_with_audit(matching_shorts, matching_hedges)
    selected = select_best_spread_candidate(audit["candidates"])
    if selected is None:
        return {
            "event": "NO_VALID_SPREAD_PAIR",
            **context,
            "option_type": option_type,
            "reason": "ALL_ELIGIBLE_SHORT_OPTION_HEDGE_LADDERS_EXHAUSTED",
            "input_short_quote_count": len(shorts),
            "input_hedge_quote_count": len(hedges),
            "matching_short_quote_count": len(matching_shorts),
            "matching_hedge_quote_count": len(matching_hedges),
            "search_audit": audit,
            "selection_audit": None,
            "valid_candidate_count": 0,
        }

    return {
        "event": "BANKNIFTY_SPREAD_DECISION_READY",
        **context,
        "option_type": option_type,
        "input_short_quote_count": len(shorts),
        "input_hedge_quote_count": len(hedges),
        "matching_short_quote_count": len(matching_shorts),
        "matching_hedge_quote_count": len(matching_hedges),
        "search_audit": audit,
        "selection_audit": selected,
        "valid_candidate_count": audit["valid_candidate_count"],
        "selected_candidate": selected["candidate"],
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



def compute_squeeze_metrics(row: Mapping[str, Any]) -> dict[str, float | None]:
    """Mirror Nifty sell-side EMA5/EMA25/VWAP squeeze metrics (ATR 14)."""
    try:
        values = [float(row["ema5"]), float(row["ema25"]), float(row["vwap"])]
        if not all(math.isfinite(value) for value in values):
            raise ValueError("indicator values must be finite")
        spread = max(values) - min(values)
        vwap = values[2]
        spread_pct = spread / vwap * 100 if vwap else math.inf
        atr = float(row["atr"])
        ratio = spread / atr if math.isfinite(atr) and atr > 0 else None
        return {
            "spread": spread,
            "spread_pct": spread_pct,
            "spread_atr_ratio": ratio,
        }
    except (KeyError, TypeError, ValueError):
        return {"spread": None, "spread_pct": None, "spread_atr_ratio": None}


def is_sell_squeeze_blocked(
    row: Mapping[str, Any],
    minimum_spread_atr_ratio: float = 0.5,
) -> tuple[bool, dict[str, float | None]]:
    """Block only when a valid spread/ATR ratio is below the strict threshold.

    Missing/zero ATR is fail-open, matching the inspected Nifty sell-side gate.
    """
    if minimum_spread_atr_ratio < 0:
        raise ValueError("minimum_spread_atr_ratio cannot be negative")
    metrics = compute_squeeze_metrics(row)
    ratio = metrics["spread_atr_ratio"]
    return (ratio is not None and ratio < minimum_spread_atr_ratio), metrics


def evaluate_previous_day_pdl(
    previous_day_candles: Sequence[Mapping[str, Any]] | None,
    minimum_volume: float = 50000.0,
) -> dict[str, Any]:
    """Apply the Nifty PDL quality gate: full-session volume >= 50,000."""
    if minimum_volume < 0:
        raise ValueError("minimum_volume cannot be negative")
    candles = list(previous_day_candles or [])
    if not candles:
        return {
            "eligible": False,
            "pdl": None,
            "total_volume": 0.0,
            "minimum_volume": minimum_volume,
            "reason": "NO_PREVIOUS_DAY_CANDLES",
        }
    try:
        total_volume = sum(float(candle.get("volume", 0) or 0) for candle in candles)
        lows = [float(candle["low"]) for candle in candles]
        if not math.isfinite(total_volume) or not all(math.isfinite(low) for low in lows):
            raise ValueError("non-finite previous-day data")
    except (KeyError, TypeError, ValueError):
        return {
            "eligible": False,
            "pdl": None,
            "total_volume": None,
            "minimum_volume": minimum_volume,
            "reason": "INVALID_PREVIOUS_DAY_CANDLES",
        }
    if total_volume < minimum_volume:
        return {
            "eligible": False,
            "pdl": None,
            "total_volume": total_volume,
            "minimum_volume": minimum_volume,
            "reason": "PREVIOUS_DAY_VOLUME_BELOW_MINIMUM",
        }
    return {
        "eligible": True,
        "pdl": min(lows),
        "total_volume": total_volume,
        "minimum_volume": minimum_volume,
        "reason": None,
    }



def evaluate_bearish_direction_signal(
    closed_index_rows: Sequence[Mapping[str, Any]],
    pdl: float | None,
    pdl_fired_today: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    """Evaluate the explicitly defined bearish Bank Nifty index signal.

    Input rows must be closed 5-minute BANKNIFTY index indicator rows.
    EMA/VWAP crossover has priority; confirmed PDL breakdown is fallback.
    No bullish inverse is invented here because that rule was not settled.
    """
    if is_fresh_crossover_signal(closed_index_rows):
        return {
            "event": "DIRECTIONAL_SIGNAL_READY",
            "direction": "bearish",
            "option_type": "CE",
            "signal_source": "EMA_VWAP",
            "signal_priority": 1,
        }
    if (
        is_fresh_pdl_breakdown_signal(closed_index_rows, pdl)
        and can_fire_pdl("CE", pdl_fired_today or {})
    ):
        return {
            "event": "DIRECTIONAL_SIGNAL_READY",
            "direction": "bearish",
            "option_type": "CE",
            "signal_source": "PDL",
            "signal_priority": 2,
            "pdl": float(pdl),
        }
    return {
        "event": "NO_DIRECTIONAL_SIGNAL",
        "direction": None,
        "option_type": None,
        "signal_source": None,
    }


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



def select_hedge_for_pending_entry(
    trigger_candle: Mapping[str, Any],
    short_leg: Mapping[str, Any],
    hedge_quotes: Iterable[Mapping[str, Any]],
    signal_source: str = "EMA_VWAP",
) -> dict[str, Any]:
    """Re-run nearest-first hedge search using the actual proposed short entry.

    The initial chain scan uses LTP for discovery. This second check is
    essential because the Nifty-derived pending limit (or PDL close) can
    differ from the short option's LTP. If actual entry credit is <= ₹160,
    continue to the next further-OTM hedge instead of rejecting the short.
    """
    source = str(signal_source).upper()
    if source == "EMA_VWAP":
        entry = round_to_tick(
            float(trigger_candle["low"])
            + ENTRY_PULLBACK_FRACTION
            * (float(trigger_candle["high"]) - float(trigger_candle["low"]))
        )
    elif source == "PDL":
        entry = round_to_tick(float(trigger_candle["close"]))
    else:
        return {"event": "INVALID_SIGNAL_SOURCE", "reason": "EXPECTED_EMA_VWAP_OR_PDL"}

    try:
        option_type = str(short_leg["option_type"]).upper()
        short_strike = float(short_leg["strike"])
        lot_size = int(short_leg["lot_size"])
        expiry = str(short_leg["expiry"])
        snapshot_id = short_leg.get("snapshot_id")
    except (KeyError, TypeError, ValueError):
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_SHORT_CONTRACT"}
    if option_type not in {"CE", "PE"} or lot_size <= 0 or not snapshot_id:
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_SHORT_CONTRACT_OR_SNAPSHOT"}
    if entry >= MAX_SHORT_PREMIUM:
        return {
            "event": "SHORT_ENTRY_PREMIUM_LIMIT",
            "reason": "PROPOSED_SHORT_ENTRY_MUST_BE_BELOW_300",
            "entry_limit": entry,
            "hedge_strikes_examined": 0,
        }

    eligible = []
    counts = {
        "hedges_examined": 0,
        "family_or_snapshot_mismatch": 0,
        "wrong_otm_side": 0,
        "credit_retries_at_or_below_160": 0,
        "invalid_spread_geometry": 0,
    }
    for hedge in hedge_quotes:
        try:
            hedge_type = str(hedge["option_type"]).upper()
            hedge_expiry = str(hedge["expiry"])
            hedge_lot = int(hedge["lot_size"])
            hedge_strike = float(hedge["strike"])
        except (KeyError, TypeError, ValueError):
            counts["family_or_snapshot_mismatch"] += 1
            continue
        if (hedge_type != option_type or hedge_expiry != expiry
                or hedge_lot != lot_size
                or hedge.get("snapshot_id") != snapshot_id):
            counts["family_or_snapshot_mismatch"] += 1
            continue
        protective = (hedge_strike < short_strike if option_type == "PE"
                      else hedge_strike > short_strike)
        if not protective:
            counts["wrong_otm_side"] += 1
            continue
        eligible.append(hedge)

    eligible.sort(
        key=lambda hedge: float(hedge["strike"]),
        reverse=(option_type == "PE"),
    )
    for hedge in eligible:
        counts["hedges_examined"] += 1
        try:
            hedge_ltp = _quote_value(hedge, "ltp")
            hedge_strike = float(hedge["strike"])
        except (KeyError, TypeError, ValueError):
            counts["family_or_snapshot_mismatch"] += 1
            continue
        net_credit = entry - hedge_ltp
        if net_credit <= MIN_NET_CREDIT:
            counts["credit_retries_at_or_below_160"] += 1
            continue
        spread_width = abs(short_strike - hedge_strike)
        if net_credit >= spread_width:
            counts["invalid_spread_geometry"] += 1
            continue
        candidate = {
            "short_leg": dict(short_leg),
            "hedge_leg": dict(hedge),
            "entry_limit": entry,
            "hedge_entry_price": hedge_ltp,
            "net_credit": net_credit,
            "spread_width": spread_width,
            "lot_size": lot_size,
            "max_loss_per_unit": spread_width - net_credit,
            "max_loss_per_lot": (spread_width - net_credit) * lot_size,
            "hedge_strikes_examined": counts["hedges_examined"],
            "snapshot_id": snapshot_id,
        }
        return {
            "event": "PENDING_ENTRY_HEDGE_SELECTED",
            "signal_source": source,
            "counts": counts,
            "selected": candidate,
        }

    event = "NO_MARKET_DATA" if not eligible else "NO_VALID_SPREAD_PAIR"
    return {
        "event": event,
        "signal_source": source,
        "entry_limit": entry,
        "reason": "NO_ELIGIBLE_HEDGE" if not eligible else "HEDGE_LADDER_EXHAUSTED_AT_ACTUAL_ENTRY_PRICE",
        "counts": counts,
        "valid_candidate_count": 0,
    }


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



def prepare_pending_signal(
    trigger_candle: Mapping[str, Any],
    short_leg: Mapping[str, Any],
    hedge_quotes: Iterable[Mapping[str, Any]],
    signal_source: str = "EMA_VWAP",
    pdl: float | None = None,
) -> dict[str, Any]:
    """Select a hedge using actual entry credit, then build the pending signal."""
    source = str(signal_source).upper()
    if source == "PDL" and pdl is None:
        return {"event": "NO_MARKET_DATA", "reason": "PDL_NOT_AVAILABLE"}
    hedge_audit = select_hedge_for_pending_entry(
        trigger_candle, short_leg, hedge_quotes, signal_source=source
    )
    if hedge_audit.get("event") != "PENDING_ENTRY_HEDGE_SELECTED":
        return hedge_audit
    selected = hedge_audit["selected"]
    try:
        if source == "PDL":
            pending = compute_pending_signal_pdl(
                trigger_candle,
                short_leg,
                selected["hedge_leg"],
                selected["hedge_entry_price"],
                float(pdl),
            )
        elif source == "EMA_VWAP":
            pending = compute_pending_signal(
                trigger_candle,
                short_leg,
                selected["hedge_leg"],
                selected["hedge_entry_price"],
            )
        else:
            return {"event": "INVALID_SIGNAL_SOURCE", "reason": "EXPECTED_EMA_VWAP_OR_PDL"}
    except (KeyError, TypeError, ValueError) as exc:
        return {
            "event": "PENDING_SIGNAL_REJECTED",
            "reason": str(exc),
            "hedge_selection_audit": hedge_audit,
        }
    pending["hedge_selection_audit"] = hedge_audit
    return {
        "event": "BANKNIFTY_PENDING_SIGNAL_READY",
        "signal_source": source,
        "pending_signal": pending,
        "hedge_selection_audit": hedge_audit,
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
