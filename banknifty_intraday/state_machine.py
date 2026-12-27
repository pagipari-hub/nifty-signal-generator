"""Pure Bank Nifty spread lifecycle transitions; no broker/order calls."""
from __future__ import annotations

import datetime as dt
from typing import Any, Mapping, Sequence

from .strategy import (
    EOD_SQUARE_OFF,
    pending_signal_action,
    round_to_tick,
    should_exit_spread,
    tighten_supertrend_stop,
)


def advance_pending_state(
    state: Mapping[str, Any],
    latest_candle: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    candles_waited: int,
    now: dt.datetime | dt.time,
    fill_confirmed: bool = False,
    supertrend_upper: float | None = None,
    event_time: str | None = None,
) -> dict[str, Any]:
    """Apply Nifty pending precedence: EOD, fill, EMA invalidation, expiry.

    A candle touching the limit is only a fill trigger. State moves to OPEN
    only when the caller explicitly confirms the fill. No broker action occurs.
    """
    next_state = dict(state)
    pending = state.get("pending_signal")
    if not pending:
        return {"event": "NO_PENDING_SIGNAL", "state": next_state}

    pending = dict(pending)
    action = pending_signal_action(
        pending, latest_candle, rows, candles_waited, now
    )
    action_name = action["action"]
    symbol = (pending.get("short_leg") or {}).get("symbol")

    if action_name == "FILL":
        if not fill_confirmed:
            return {
                "event": "PENDING_FILL_TRIGGERED_AWAITING_CONFIRMATION",
                "reason": "LIMIT_TOUCHED_BUT_FILL_NOT_CONFIRMED",
                "state": next_state,
                "pending_action": action,
            }
        if supertrend_upper is None or float(supertrend_upper) <= 0:
            return {
                "event": "FILL_WAITING_FOR_SUPERTREND",
                "reason": "MISSING_FILL_CANDLE_SUPERTREND_UPPER_BAND",
                "state": next_state,
                "pending_action": action,
            }
        short_leg = dict(pending["short_leg"])
        hedge_leg = dict(pending["hedge_leg"])
        next_state["open_position"] = {
            "spread": True,
            "option_type": pending["option_type"],
            "sell_leg": {
                "symbol": short_leg["symbol"],
                "token": short_leg["token"],
                "strike": short_leg["strike"],
            },
            "hedge_leg": {
                "symbol": hedge_leg["symbol"],
                "token": hedge_leg["token"],
                "strike": hedge_leg["strike"],
            },
            "qty": int(pending.get("lot_size", short_leg["lot_size"])),
            "entry_price": float(pending["entry_limit"]),
            "hedge_entry_price": float(pending["hedge_entry_price"]),
            "net_credit": float(pending["net_credit"]),
            "sl_price": round_to_tick(float(supertrend_upper)),
            "target_price": pending.get("target_metadata_only"),
            "entry_time": event_time,
            "signal_source": pending.get("signal_source", "EMA_VWAP"),
            "snapshot_id": pending.get("snapshot_id"),
        }
        next_state["pending_signal"] = None
        return {
            "event": "BANKNIFTY_SPREAD_FILL_CONFIRMED",
            "symbol": symbol,
            "initial_stop": next_state["open_position"]["sl_price"],
            "state": next_state,
        }

    if action_name in {"CANCEL_EOD", "CANCEL_SETUP", "EXPIRE"}:
        next_state["pending_signal"] = None
        return {
            "event": {
                "CANCEL_EOD": "PENDING_CANCELLED_EOD",
                "CANCEL_SETUP": "PENDING_CANCELLED_SETUP_INVALIDATED",
                "EXPIRE": "PENDING_EXPIRED",
            }[action_name],
            "symbol": symbol,
            "pending_action": action,
            "state": next_state,
        }

    pending["candles_waited"] = action["candles_waited"]
    next_state["pending_signal"] = pending
    return {
        "event": "PENDING_RESTING",
        "symbol": symbol,
        "pending_action": action,
        "state": next_state,
    }


def advance_open_position_state(
    state: Mapping[str, Any],
    latest_candle: Mapping[str, Any],
    live_supertrend_upper: float | None,
    now: dt.datetime | dt.time,
    exit_confirmed: bool = False,
) -> dict[str, Any]:
    """Tighten the short stop monotonically and emit SL/EOD exit transitions.

    Target remains metadata only. An exit trigger does not clear state until
    the caller confirms the external exit; failed/unconfirmed exits stay open.
    """
    next_state = dict(state)
    position = state.get("open_position")
    if not position:
        return {"event": "NO_OPEN_POSITION", "state": next_state}

    position = dict(position)
    current_stop = float(position["sl_price"])
    clock = now.timetz().replace(tzinfo=None) if isinstance(now, dt.datetime) else now
    is_eod = clock >= EOD_SQUARE_OFF

    if live_supertrend_upper is not None and float(live_supertrend_upper) > 0:
        position["sl_price"] = round_to_tick(
            tighten_supertrend_stop(current_stop, float(live_supertrend_upper))
        )
    elif not is_eod:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "MISSING_LIVE_SUPERTREND_UPPER_BAND",
            "state": next_state,
        }

    reason = should_exit_spread(
        float(latest_candle["high"]), float(position["sl_price"]), now
    )
    next_state["open_position"] = position
    if reason is None:
        return {
            "event": "POSITION_MONITORED",
            "stop_price": position["sl_price"],
            "state": next_state,
        }

    if exit_confirmed:
        next_state["open_position"] = None
        return {
            "event": "BANKNIFTY_SPREAD_EXIT_CONFIRMED",
            "reason": reason,
            "state": next_state,
        }

    return {
        "event": "SPREAD_EXIT_TRIGGERED_AWAITING_CONFIRMATION",
        "reason": reason,
        "stop_price": position["sl_price"],
        "state": next_state,
    }
