"""Manual, read-only Angel One Bank Nifty WebSocket feed verification."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

import angelone_client as ac
from banknifty_intraday.angelone import (
    fetch_banknifty_index_candles,
    normalize_option_contracts,
    resolve_banknifty_index_contract,
)
from banknifty_intraday.decision_log import append_decision_event
from banknifty_intraday.websocket_feed import collect_banknifty_websocket_snapshot


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expiry", required=True, help="Expiry date, e.g. 2027-01-28")
    parser.add_argument("--option-type", required=True, choices=("CE", "PE"))
    parser.add_argument("--timeout-seconds", required=True, type=float)
    parser.add_argument("--max-age-ms", required=True, type=int)
    parser.add_argument("--max-skew-ms", required=True, type=int)
    args = parser.parse_args()

    report_path = "banknifty_feed_check.json"
    log_path = "banknifty_feed_check.jsonl"
    try:
        smart_api = ac.login_with_cache()
        auth_token = getattr(smart_api, "access_token", None)
        feed_token = smart_api.getfeedToken()
        if not auth_token or not feed_token:
            raise RuntimeError("Angel One session did not expose auth/feed tokens")

        instruments = ac.download_instrument_master(force_refresh=True)
        index_contract = resolve_banknifty_index_contract(instruments)
        if not index_contract:
            result = {
                "event": "NO_MARKET_DATA",
                "reason": "BANKNIFTY_INDEX_RECORD_NOT_UNIQUELY_RESOLVED_FROM_MASTER",
            }
        else:
            contracts = normalize_option_contracts(
                instruments, args.expiry, args.option_type
            )
            if not contracts:
                result = {
                    "event": "NO_MARKET_DATA",
                    "reason": "NO_BANKNIFTY_OPTIONS_FOR_EXPIRY_AND_TYPE",
                    "expiry": args.expiry,
                    "option_type": args.option_type,
                }
            else:
                snapshot = collect_banknifty_websocket_snapshot(
                    auth_token,
                    os.environ["ANGEL_API_KEY"],
                    os.environ["ANGEL_CLIENT_CODE"],
                    feed_token,
                    index_contract,
                    contracts,
                    timeout_seconds=args.timeout_seconds,
                    max_age_ms=args.max_age_ms,
                    max_skew_ms=args.max_skew_ms,
                )
                now_ist = dt.datetime.now()
                candle_check = fetch_banknifty_index_candles(
                    smart_api,
                    index_contract,
                    now_ist - dt.timedelta(days=7),
                    now_ist,
                )
                candle_rows = candle_check.get("candles", [])
                candle_summary = {
                    "event": candle_check.get("event"),
                    "reason": candle_check.get("reason"),
                    "candle_count": len(candle_rows),
                    "latest_candle_time": candle_rows[-1]["time"] if candle_rows else None,
                    "latest_candle_volume": candle_rows[-1]["volume"] if candle_rows else None,
                    "positive_volume_candle_count": sum(
                        1 for candle in candle_rows if candle["volume"] > 0
                    ),
                }
                result = {
                    **snapshot,
                    "session_date_ist": now_ist.date().isoformat(),
                    "expiry": args.expiry,
                    "option_type": args.option_type,
                    "index_contract": index_contract,
                    "option_contract_count": len(contracts),
                    "index_candle_check": candle_summary,
                }
                if (
                    snapshot.get("event") == "QUOTE_SNAPSHOT_READY"
                    and candle_check.get("event") == "INDEX_CANDLES_READY"
                ):
                    result["event"] = "BANKNIFTY_FEED_CHECK_READY"
                else:
                    result["event"] = "BANKNIFTY_FEED_CHECK_INCOMPLETE"

        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, sort_keys=True, default=str)
        append_decision_event(log_path, result)
        print(json.dumps({
            "event": result.get("event"),
            "reason": result.get("reason"),
            "index_candle_check": result.get("index_candle_check"),
            "option_contract_count": result.get("option_contract_count"),
            "requested_token_count": result.get("requested_token_count"),
            "index_spot_ltp": (result.get("index") or {}).get("ltp"),
            "snapshot_id": result.get("snapshot_id"),
        }, indent=2))
        return 0 if result.get("event") == "BANKNIFTY_FEED_CHECK_READY" else 1
    except Exception as exc:
        failure = {
            "event": "FEED_CHECK_FAILED",
            "error_type": type(exc).__name__,
            "message": str(exc)[:500],
        }
        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(failure, handle, indent=2, sort_keys=True)
        append_decision_event(log_path, failure)
        print(json.dumps(failure), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
