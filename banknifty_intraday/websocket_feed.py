"""Angel One WebSocket LTP cohort collector for Bank Nifty.

A snapshot is accepted only when every requested instrument has supplied a
positive LTP tick and all exchange timestamps pass caller-supplied age/skew
limits. Missing or illiquid contracts fail closed; no stale LTP is substituted.
"""
from __future__ import annotations

import datetime as dt
import math
import threading
import time
import uuid
from typing import Any, Iterable, Mapping

WEBSOCKET_MAX_TOKENS = 1000
NSE_CASH_EXCHANGE_TYPE = 1
NFO_EXCHANGE_TYPE = 2
LTP_SUBSCRIPTION_MODE = 1


def build_snapshot_from_ticks(
    index_contract: Mapping[str, Any],
    option_contracts: Iterable[Mapping[str, Any]],
    ticks: Mapping[tuple[int, str], Mapping[str, Any]],
    now_epoch_ms: int,
    max_age_ms: int,
    max_skew_ms: int,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """Validate a complete WebSocket tick cohort and normalize it to quote rows."""
    options = list(option_contracts)
    expected = {(NSE_CASH_EXCHANGE_TYPE, str(index_contract.get("token", "")))}
    expected.update((NFO_EXCHANGE_TYPE, str(item.get("token", ""))) for item in options)
    if "" in {token for _, token in expected} or len(expected) != len(options) + 1:
        return {"event": "NO_MARKET_DATA", "reason": "MISSING_OR_DUPLICATE_INSTRUMENT_TOKEN"}
    if len(expected) > WEBSOCKET_MAX_TOKENS:
        return {
            "event": "QUOTE_BATCH_LIMIT_EXCEEDED",
            "reason": "WEBSOCKET_SUBSCRIPTION_LIMIT_IS_1000",
            "requested_token_count": len(expected),
        }
    missing = sorted(f"{exchange_type}:{token}" for exchange_type, token in expected if (exchange_type, token) not in ticks)
    if missing:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "INCOMPLETE_WEBSOCKET_TICK_SET",
            "missing_instruments": missing,
            "requested_token_count": len(expected),
            "received_token_count": len(expected) - len(missing),
        }

    normalized = {}
    timestamps = []
    for key in expected:
        tick = ticks[key]
        try:
            ltp = float(tick["last_traded_price"]) / 100.0
            timestamp_ms = int(tick["exchange_timestamp"])
            if not math.isfinite(ltp) or ltp <= 0 or timestamp_ms <= 0:
                raise ValueError("invalid tick price/timestamp")
        except (KeyError, TypeError, ValueError):
            return {
                "event": "NO_MARKET_DATA",
                "reason": "INVALID_WEBSOCKET_TICK",
                "instrument": f"{key[0]}:{key[1]}",
            }
        age_ms = int(now_epoch_ms) - timestamp_ms
        if age_ms < -1000 or age_ms > int(max_age_ms):
            return {
                "event": "NO_MARKET_DATA",
                "reason": "STALE_OR_FUTURE_WEBSOCKET_TICK",
                "instrument": f"{key[0]}:{key[1]}",
                "age_ms": age_ms,
                "max_age_ms": int(max_age_ms),
            }
        timestamps.append(timestamp_ms)
        normalized[key] = {"ltp": ltp, "exchange_timestamp_ms": timestamp_ms}

    skew_ms = max(timestamps) - min(timestamps)
    if skew_ms > int(max_skew_ms):
        return {
            "event": "NO_MARKET_DATA",
            "reason": "WEBSOCKET_SNAPSHOT_TIMESTAMP_SKEW_EXCEEDED",
            "timestamp_skew_ms": skew_ms,
            "max_skew_ms": int(max_skew_ms),
        }

    resolved_snapshot_id = snapshot_id or uuid.uuid4().hex
    index_key = (NSE_CASH_EXCHANGE_TYPE, str(index_contract["token"]))
    option_quotes = []
    for contract in options:
        key = (NFO_EXCHANGE_TYPE, str(contract["token"]))
        quote = normalized[key]
        option_quotes.append({
            "symbol": str(contract["symbol"]),
            "token": str(contract["token"]),
            "strike": float(contract["strike"]),
            "option_type": str(contract["option_type"]).upper(),
            "expiry": str(contract["expiry"]),
            "lot_size": int(contract["lot_size"]),
            "ltp": quote["ltp"],
            "snapshot_id": resolved_snapshot_id,
            "exchange_timestamp_ms": quote["exchange_timestamp_ms"],
        })
    option_quotes.sort(key=lambda item: (item["strike"], item["symbol"]))
    index_tick = normalized[index_key]
    return {
        "event": "QUOTE_SNAPSHOT_READY",
        "snapshot_id": resolved_snapshot_id,
        "request_mode": "WEBSOCKET_LTP",
        "request_count": 1,
        "requested_token_count": len(expected),
        "timestamp_skew_ms": skew_ms,
        "index": {
            "symbol": str(index_contract["symbol"]),
            "token": str(index_contract["token"]),
            "exchange": "NSE",
            "ltp": index_tick["ltp"],
            "exchange_timestamp_ms": index_tick["exchange_timestamp_ms"],
            "snapshot_id": resolved_snapshot_id,
        },
        "option_quotes": option_quotes,
    }


def collect_banknifty_websocket_snapshot(
    auth_token: str,
    api_key: str,
    client_code: str,
    feed_token: str,
    index_contract: Mapping[str, Any],
    option_contracts: Iterable[Mapping[str, Any]],
    timeout_seconds: float,
    max_age_ms: int,
    max_skew_ms: int,
    websocket_factory: Any | None = None,
) -> dict[str, Any]:
    """Subscribe to one NSE index + NFO option universe and collect a fresh cohort.

    Uses Angel One WebSocket Streaming 2.0, LTP mode (1), NSE cash exchange
    type (1), NFO exchange type (2). Timing tolerances are mandatory inputs;
    this function does not invent a freshness/skew policy.
    """
    options = list(option_contracts)
    index_token = str(index_contract.get("token", "")).strip()
    if (
        not index_token
        or str(index_contract.get("exchange", index_contract.get("exch_seg", ""))).upper() != "NSE"
        or not str(index_contract.get("symbol", "")).strip()
    ):
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_BANKNIFTY_INDEX_CONTRACT"}
    if not options:
        return {"event": "NO_MARKET_DATA", "reason": "NO_OPTION_CONTRACTS_SUPPLIED"}
    tokens = [index_token] + [str(item.get("token", "")).strip() for item in options]
    if any(not token for token in tokens) or len(tokens) != len(set(tokens)):
        return {"event": "NO_MARKET_DATA", "reason": "MISSING_OR_DUPLICATE_INSTRUMENT_TOKEN"}
    if len(tokens) > WEBSOCKET_MAX_TOKENS:
        return {
            "event": "QUOTE_BATCH_LIMIT_EXCEEDED",
            "reason": "WEBSOCKET_SUBSCRIPTION_LIMIT_IS_1000",
            "requested_token_count": len(tokens),
            "maximum_token_count": WEBSOCKET_MAX_TOKENS,
        }
    if timeout_seconds <= 0 or max_age_ms <= 0 or max_skew_ms < 0:
        return {"event": "INVALID_SNAPSHOT_POLICY", "reason": "INVALID_TIMEOUT_AGE_OR_SKEW"}

    if websocket_factory is None:
        try:
            from SmartApi.smartWebSocketV2 import SmartWebSocketV2
        except ImportError:
            return {"event": "NO_MARKET_DATA", "reason": "SMARTAPI_WEBSOCKET_SDK_UNAVAILABLE"}
        websocket_factory = SmartWebSocketV2

    try:
        socket = websocket_factory(auth_token, api_key, client_code, feed_token)
    except Exception as exc:
        return {"event": "NO_MARKET_DATA", "reason": "WEBSOCKET_INITIALIZATION_FAILED", "error": type(exc).__name__}

    ticks: dict[tuple[int, str], dict[str, Any]] = {}
    expected = {(NSE_CASH_EXCHANGE_TYPE, index_token)}
    expected.update((NFO_EXCHANGE_TYPE, str(item["token"])) for item in options)
    lock = threading.Lock()
    completed = threading.Event()
    errors: list[str] = []
    result: dict[str, Any] = {}

    def on_open(wsapp: Any) -> None:
        try:
            socket.subscribe(
                "BN" + uuid.uuid4().hex[:8].upper(),
                LTP_SUBSCRIPTION_MODE,
                [
                    {"exchangeType": NSE_CASH_EXCHANGE_TYPE, "tokens": [index_token]},
                    {"exchangeType": NFO_EXCHANGE_TYPE, "tokens": [str(item["token"]) for item in options]},
                ],
            )
        except Exception as exc:
            errors.append(type(exc).__name__)
            completed.set()

    def on_data(wsapp: Any, message: Any) -> None:
        if not isinstance(message, Mapping):
            return
        try:
            key = (int(message["exchange_type"]), str(message["token"]))
        except (KeyError, TypeError, ValueError):
            return
        if key not in expected:
            return
        with lock:
            ticks[key] = dict(message)
            if len(ticks) == len(expected):
                candidate = build_snapshot_from_ticks(
                    index_contract,
                    options,
                    ticks,
                    int(time.time() * 1000),
                    max_age_ms,
                    max_skew_ms,
                )
                if candidate.get("event") == "QUOTE_SNAPSHOT_READY":
                    result.update(candidate)
                    completed.set()

    def on_error(wsapp: Any, error: Any) -> None:
        errors.append(str(error)[:300])
        completed.set()

    def on_close(wsapp: Any, *args: Any) -> None:
        completed.set()

    socket.on_open = on_open
    socket.on_data = on_data
    socket.on_error = on_error
    socket.on_close = on_close

    def run_socket() -> None:
        try:
            socket.connect()
        except Exception as exc:
            errors.append("CONNECT:" + type(exc).__name__)
            completed.set()

    worker = threading.Thread(target=run_socket, daemon=True)
    worker.start()
    completed.wait(timeout_seconds)
    try:
        socket.close_connection()
    except Exception:
        pass
    worker.join(timeout=2.0)

    if result:
        return result
    if errors:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "WEBSOCKET_CONNECTION_OR_SUBSCRIPTION_FAILED",
            "errors": errors,
        }
    with lock:
        partial_ticks = dict(ticks)
    final_check = build_snapshot_from_ticks(
        index_contract,
        options,
        partial_ticks,
        int(time.time() * 1000),
        max_age_ms,
        max_skew_ms,
    )
    return {
        **final_check,
        "event": "NO_MARKET_DATA" if final_check.get("event") != "QUOTE_SNAPSHOT_READY" else "QUOTE_SNAPSHOT_READY",
        "reason": final_check.get("reason", "WEBSOCKET_COLLECTION_TIMEOUT") if final_check.get("event") != "QUOTE_SNAPSHOT_READY" else None,
        "timed_out": not bool(result),
    }



def scan_banknifty_credit_spread_websocket(
    auth_token: str,
    api_key: str,
    client_code: str,
    feed_token: str,
    index_contract: Mapping[str, Any],
    option_contracts: Iterable[Mapping[str, Any]],
    direction: str | None,
    expiry: dt.date | str,
    timeout_seconds: float,
    max_age_ms: int,
    max_skew_ms: int,
    session_date: dt.date | str | None = None,
    signal_source: str | None = None,
    signal_id: str | None = None,
    audit_log_path: str | None = None,
    websocket_factory: Any | None = None,
) -> dict[str, Any]:
    """Collect a WebSocket quote cohort and run the approved spread selector."""
    from .strategy import build_directional_spread_decision, _expiry_code

    def finish(decision: dict[str, Any]) -> dict[str, Any]:
        if audit_log_path:
            try:
                from .decision_log import append_decision_event
                decision["decision_log"] = append_decision_event(audit_log_path, decision)
            except Exception as exc:
                decision["decision_log"] = {
                    "status": "FAILED",
                    "path": audit_log_path,
                    "error": type(exc).__name__,
                }
        return decision

    normalized_direction = str(direction or "").strip().lower()
    option_type_by_direction = {"bullish": "PE", "bearish": "CE"}
    if normalized_direction not in option_type_by_direction:
        return finish({
            "event": "NO_DIRECTIONAL_SIGNAL" if not normalized_direction else "INVALID_DIRECTION",
            "direction": normalized_direction or None,
            "reason": "direction_must_be_bullish_or_bearish",
        })
    option_type = option_type_by_direction[normalized_direction]
    expiry_code = _expiry_code(expiry)
    contracts = [
        item for item in option_contracts
        if str(item.get("option_type", "")).upper() == option_type
        and str(item.get("expiry", "")).upper() in {expiry_code, str(expiry).upper()}
    ]
    if not contracts:
        return finish({
            "event": "NO_MARKET_DATA",
            "reason": "NO_OPTION_CONTRACTS_FOR_DIRECTION_AND_EXPIRY",
            "direction": normalized_direction,
            "option_type": option_type,
            "expiry": expiry_code,
        })

    snapshot = collect_banknifty_websocket_snapshot(
        auth_token,
        api_key,
        client_code,
        feed_token,
        index_contract,
        contracts,
        timeout_seconds,
        max_age_ms,
        max_skew_ms,
        websocket_factory=websocket_factory,
    )
    if snapshot.get("event") != "QUOTE_SNAPSHOT_READY":
        return finish({
            **snapshot,
            "direction": normalized_direction,
            "option_type": option_type,
            "expiry": expiry_code,
            "session_date": str(session_date) if session_date is not None else None,
            "signal_source": signal_source,
            "signal_id": signal_id,
        })

    quotes = snapshot["option_quotes"]
    decision = build_directional_spread_decision(
        normalized_direction,
        expiry,
        snapshot["snapshot_id"],
        quotes,
        quotes,
        session_date=session_date,
        signal_source=signal_source,
        signal_id=signal_id,
    )
    decision["index_spot_ltp"] = snapshot["index"]["ltp"]
    decision["quote_snapshot"] = snapshot
    return finish(decision)
