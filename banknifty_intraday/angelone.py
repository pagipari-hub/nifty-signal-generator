"""Angel One Bank Nifty market-data adapter.

Read-only only: resolves Bank Nifty instruments from the current master and
fetches a single LTP batch. It never places, modifies, or cancels orders.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Any, Iterable, Mapping

from .strategy import BANKNIFTY_NAME, _expiry_code

MARKET_DATA_MAX_TOKENS = 50


def resolve_banknifty_index_contract(
    instruments: Iterable[Mapping[str, Any]],
) -> dict[str, str] | None:
    """Resolve the Bank Nifty cash-index record from the supplied live master.

    No token fallback is hardcoded. A unique NSE AMXIDX BANKNIFTY / Nifty
    Bank record is required; missing or ambiguous records fail closed.
    """
    matches = []
    for row in instruments:
        if (
            str(row.get("name", "")).upper() == BANKNIFTY_NAME
            and str(row.get("symbol", "")).strip().lower() == "nifty bank"
            and str(row.get("exch_seg", "")).upper() == "NSE"
            and str(row.get("instrumenttype", "")).upper() == "AMXIDX"
            and not str(row.get("expiry", "")).strip()
        ):
            token = str(row.get("token", "")).strip()
            if token:
                matches.append({
                    "name": BANKNIFTY_NAME,
                    "symbol": str(row["symbol"]),
                    "token": token,
                    "exchange": "NSE",
                    "instrumenttype": "AMXIDX",
                })
    return matches[0] if len(matches) == 1 else None


def normalize_option_contracts(
    instruments: Iterable[Mapping[str, Any]],
    expiry: dt.date | str,
    option_type: str,
) -> list[dict[str, Any]]:
    """Return verified listed BANKNIFTY option contracts for one expiry/type."""
    option_type = str(option_type).upper()
    if option_type not in {"CE", "PE"}:
        raise ValueError("option_type must be CE or PE")
    expiry_code = _expiry_code(expiry)
    contracts = []
    seen_tokens = set()
    for row in instruments:
        if (
            str(row.get("name", "")).upper() != BANKNIFTY_NAME
            or str(row.get("exch_seg", "")).upper() != "NFO"
            or str(row.get("instrumenttype", "")).upper() != "OPTIDX"
            or str(row.get("expiry", "")).upper() != expiry_code
            or not str(row.get("symbol", "")).upper().endswith(option_type)
        ):
            continue
        try:
            token = str(row["token"]).strip()
            symbol = str(row["symbol"]).strip()
            strike = float(row["strike"]) / 100.0
            lot_size = int(row["lotsize"])
        except (KeyError, TypeError, ValueError):
            continue
        if not token or not symbol or token in seen_tokens or not math.isfinite(strike) or strike <= 0 or lot_size <= 0:
            continue
        seen_tokens.add(token)
        contracts.append({
            "name": BANKNIFTY_NAME,
            "symbol": symbol,
            "token": token,
            "strike": strike,
            "option_type": option_type,
            "expiry": expiry_code,
            "lot_size": lot_size,
            "exchange": "NFO",
        })
    return sorted(contracts, key=lambda item: (item["strike"], item["symbol"]))



def fetch_banknifty_index_candles(
    smart_api: Any,
    index_contract: Mapping[str, Any],
    start_time: dt.datetime,
    end_time: dt.datetime,
) -> dict[str, Any]:
    """Fetch 5-minute NSE candles for the dynamically resolved Bank Nifty index.

    The existing Nifty candle helper is NFO-hardcoded; this adapter explicitly
    uses NSE and the index token resolved from the current instrument master.
    Datetimes must be naive IST wall-clock values, matching the repository's
    existing Angel One candle workflow convention.
    """
    exchange = str(index_contract.get("exchange", index_contract.get("exch_seg", ""))).upper()
    token = str(index_contract.get("token", "")).strip()
    if exchange != "NSE" or not token:
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_BANKNIFTY_INDEX_CONTRACT"}
    if (
        not isinstance(start_time, dt.datetime)
        or not isinstance(end_time, dt.datetime)
        or start_time.tzinfo is not None
        or end_time.tzinfo is not None
        or end_time <= start_time
    ):
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_IST_CANDLE_TIME_RANGE"}
    params = {
        "exchange": "NSE",
        "symboltoken": token,
        "interval": "FIVE_MINUTE",
        "fromdate": start_time.strftime("%Y-%m-%d %H:%M"),
        "todate": end_time.strftime("%Y-%m-%d %H:%M"),
    }
    try:
        response = smart_api.getCandleData(params)
    except Exception as exc:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "ANGELONE_INDEX_CANDLE_REQUEST_FAILED",
            "error": type(exc).__name__,
        }
    if not isinstance(response, Mapping) or response.get("status") is not True:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "ANGELONE_INDEX_CANDLE_RESPONSE_UNSUCCESSFUL",
            "error_code": response.get("errorcode") if isinstance(response, Mapping) else None,
        }
    candles = []
    for row in response.get("data") or []:
        try:
            if len(row) < 6:
                continue
            candles.append({
                "time": str(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
            })
        except (TypeError, ValueError):
            continue
    if not candles:
        return {"event": "NO_MARKET_DATA", "reason": "NO_VALID_INDEX_CANDLES"}
    return {
        "event": "INDEX_CANDLES_READY",
        "exchange": "NSE",
        "token": token,
        "interval": "FIVE_MINUTE",
        "candles": candles,
    }



def scan_banknifty_credit_spread(
    smart_api: Any,
    index_contract: Mapping[str, Any],
    option_contracts: Iterable[Mapping[str, Any]],
    direction: str | None,
    expiry: dt.date | str,
    session_date: dt.date | str | None = None,
    signal_source: str | None = None,
    signal_id: str | None = None,
    snapshot_id: str | None = None,
    audit_log_path: str | None = None,
) -> dict[str, Any]:
    """Run a read-only one-snapshot scan and optionally persist its full audit.

    Direction is supplied by the strategy signal layer; this function does
    not invent a bullish/bearish signal. It maps direction to PE/CE, fetches
    index + that option family in one request, then runs spread selection.
    """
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
            "session_date": str(session_date) if session_date is not None else None,
            "signal_source": signal_source,
            "signal_id": signal_id,
        })

    snapshot = fetch_banknifty_quote_snapshot(
        smart_api, index_contract, contracts, snapshot_id=snapshot_id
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

    from .strategy import build_directional_spread_decision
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


def fetch_banknifty_quote_snapshot(
    smart_api: Any,
    index_contract: Mapping[str, Any],
    option_contracts: Iterable[Mapping[str, Any]],
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """Fetch index + option LTPs in one Angel One market-data API request.

    Angel One's documented market-data endpoint supports up to 50 tokens in
    one request. The function refuses larger universes rather than silently
    splitting them into independently timed snapshots and mixing their prices.
    A partial response is rejected as NO_MARKET_DATA; no partial candidate
    selection is permitted.
    """
    options = list(option_contracts)
    index_exchange = str(index_contract.get("exchange", index_contract.get("exch_seg", ""))).upper()
    if (
        index_exchange != "NSE"
        or not str(index_contract.get("token", "")).strip()
        or not str(index_contract.get("symbol", "")).strip()
    ):
        return {"event": "NO_MARKET_DATA", "reason": "INVALID_BANKNIFTY_INDEX_CONTRACT"}
    tokens = [str(index_contract["token"])] + [str(item.get("token", "")) for item in options]
    if any(not token for token in tokens) or len(tokens) != len(set(tokens)):
        return {"event": "NO_MARKET_DATA", "reason": "MISSING_OR_DUPLICATE_INSTRUMENT_TOKEN"}
    if len(tokens) > MARKET_DATA_MAX_TOKENS:
        return {
            "event": "QUOTE_BATCH_LIMIT_EXCEEDED",
            "reason": "SINGLE_SNAPSHOT_LIMIT_IS_50_TOKENS",
            "requested_token_count": len(tokens),
            "maximum_token_count": MARKET_DATA_MAX_TOKENS,
        }
    if not options:
        return {"event": "NO_MARKET_DATA", "reason": "NO_OPTION_CONTRACTS_SUPPLIED"}

    exchange_tokens = {
        "NSE": [str(index_contract["token"])],
        "NFO": [str(item["token"]) for item in options],
    }
    try:
        response = smart_api.getMarketData("LTP", exchange_tokens)
    except Exception as exc:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "ANGELONE_MARKET_DATA_REQUEST_FAILED",
            "error": type(exc).__name__,
        }
    if not isinstance(response, Mapping) or response.get("status") is not True:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "ANGELONE_MARKET_DATA_UNSUCCESSFUL",
            "error_code": response.get("errorcode") if isinstance(response, Mapping) else None,
            "message": response.get("message") if isinstance(response, Mapping) else None,
        }

    data = response.get("data") or {}
    fetched = data.get("fetched") or []
    by_token = {}
    for quote in fetched:
        token = str(quote.get("symbolToken", quote.get("symboltoken", "")))
        if token:
            by_token[token] = quote
    missing = [token for token in tokens if token not in by_token]
    if missing:
        return {
            "event": "NO_MARKET_DATA",
            "reason": "PARTIAL_ANGELONE_QUOTE_RESPONSE",
            "missing_tokens": missing,
            "requested_token_count": len(tokens),
            "fetched_token_count": len(by_token),
        }

    try:
        index_ltp = float(by_token[str(index_contract["token"])]["ltp"])
        if not math.isfinite(index_ltp) or index_ltp <= 0:
            raise ValueError("invalid index LTP")
        normalized_options = []
        for contract in options:
            ltp = float(by_token[str(contract["token"])]["ltp"])
            if not math.isfinite(ltp) or ltp <= 0:
                raise ValueError("invalid option LTP")
            normalized_options.append({
                "symbol": str(contract["symbol"]),
                "token": str(contract["token"]),
                "strike": float(contract["strike"]),
                "option_type": str(contract["option_type"]).upper(),
                "expiry": str(contract["expiry"]),
                "lot_size": int(contract["lot_size"]),
                "ltp": ltp,
            })
    except (KeyError, TypeError, ValueError):
        return {
            "event": "NO_MARKET_DATA",
            "reason": "INVALID_OR_NONPOSITIVE_LTP_IN_RESPONSE",
        }

    resolved_snapshot_id = snapshot_id or dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
    for quote in normalized_options:
        quote["snapshot_id"] = resolved_snapshot_id
    return {
        "event": "QUOTE_SNAPSHOT_READY",
        "snapshot_id": resolved_snapshot_id,
        "request_mode": "LTP",
        "request_count": 1,
        "requested_token_count": len(tokens),
        "index": {
            "symbol": str(index_contract["symbol"]),
            "token": str(index_contract["token"]),
            "exchange": "NSE",
            "ltp": index_ltp,
            "snapshot_id": resolved_snapshot_id,
        },
        "option_quotes": normalized_options,
    }
