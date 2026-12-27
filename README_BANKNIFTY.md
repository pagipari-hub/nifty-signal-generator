# Bank Nifty intraday credit spreads

This is a separate research module in `pagipari-hub/nifty-signal-generator`.
It does not modify the existing Nifty strategy and does not place orders.

## Confirmed strategy rules

- Instrument: BANKNIFTY index options.
- Structures: defined-risk vertical credit spreads (Bull Put / Bear Call).
- Short option premium: strictly below ₹300.
- Net credit after hedge premium: strictly above ₹160.
- Both legs: same expiry, same option type, same lot size.
- Protective long leg: further OTM than the short leg.
- Lot size, token, expiry and strikes must come from the actual Angel One
  instrument master. No guessed lot size or synthetic contract is accepted.
- All eligible short options are evaluated; for each short, only its nearest
  further-OTM hedge that clears credit and defined-risk geometry is retained.
  No unapproved wing width or strike offset is imposed.


## Dynamic pair selection and decision logging

- There is no fixed strike offset or fixed spread width.
- Short options are eligible only when premium is strictly below ₹300.
- For each eligible short, sort actual further-OTM hedge strikes nearest-first:
  PE hedges from the nearest lower strike outward; CE hedges from the nearest
  higher strike outward.
- Try the nearest hedge first. If net credit is ₹160 or less, continue to the
  next farther hedge; this is a retry, not a short-option rejection.
- Stop at the first hedge with net credit strictly above ₹160 and valid
  defined-risk spread geometry. Do not continue farther once that pair is found.
- If the hedge ladder is exhausted, record that short option as exhausted.
- Recheck the hedge ladder against the actual pending entry limit (40% pullback for EMA/VWAP or trigger close for PDL). If that actual credit is at or below ₹160, continue to the next farther hedge; do not fail the pending entry on the first hedge.
- `prepare_pending_signal()` performs that actual-entry hedge search and then creates the Nifty-derived EMA/VWAP or PDL pending signal using the selected hedge. It returns a structured rejection/exhaustion audit if no hedge qualifies.
- From the first-valid-hedge candidates across eligible shorts, select the pair
  with the lowest maximum loss per lot: (spread width - net credit) × lot size.
- Exact ties are resolved by higher net credit, then short symbol ascending,
  then hedge symbol ascending. This makes identical input snapshots produce
  identical selections.
- `build_spread_candidates_with_audit()` records the hedge attempts,
  credit-threshold retries, geometry retries, and per-short outcome. It returns
  `NO_MARKET_DATA` for empty quote batches, `NO_VALID_SPREAD_PAIR` only after
  available hedge ladders are exhausted, or `SPREAD_CANDIDATES_FOUND`.
- `select_best_spread_candidate()` returns a structured
  `BANKNIFTY_SPREAD_PAIR_SELECTED` audit record containing the thresholds,
  selection rule, tie-breakers, ranked valid candidates, selected strikes,
  leg premiums, net credit, spread width, lot size, maximum loss per unit and
  maximum loss per lot, and quote snapshot ID.
- If no valid pair exists, the audit builder emits `NO_VALID_SPREAD_PAIR`
  with aggregate counters and per-short exhaustion details. The caller must add
  session date, expiry, direction and quote snapshot context to the strategy log.

The audit record is decision evidence, not an execution/fill record. Actual
entry, exit, cancellation, rejection and P&L events must be logged separately
when the state machine and execution adapter are implemented.

## Direction, quote snapshot and Angel One adapter

- The directional selector maps bullish to PE credit spreads and bearish to
  CE credit spreads. It requires an explicit direction, expiry and snapshot ID.
- Quotes are filtered to the requested option type, expiry and exact snapshot
  before candidate generation. Missing direction is logged as
  `NO_DIRECTIONAL_SIGNAL`; missing or incomplete quote data is
  `NO_MARKET_DATA`, not `NO_VALID_SPREAD_PAIR`.
- `build_directional_spread_decision()` returns the search audit, ranked
  selection audit and full selected candidate, with session/signal context.
- `evaluate_bearish_direction_signal()` applies the confirmed fresh EMA5/VWAP/EMA25 crossover first, then PDL breakdown fallback, on closed 5-minute Bank Nifty index indicator rows. It emits bearish -> CE only.
- `resolve_banknifty_index_contract()` resolves the NSE `AMXIDX` / Nifty
  Bank record from the current Angel One instrument master. It does not embed
  a fixed token.
- `normalize_option_contracts()` builds the exact-expiry option universe from
  the same instrument master, preserving verified tokens, strikes and lot sizes.
- `fetch_banknifty_index_candles()` fetches five-minute index candles using
  the NSE exchange and dynamically resolved Bank Nifty token. The existing
  Nifty candle helper is NFO-hardcoded and is deliberately not reused.
- `fetch_banknifty_quote_snapshot()` requests index and option LTPs together
  through SmartAPI `getMarketData("LTP", ...)`. It refuses more than 50 tokens
  in one request and rejects partial responses. It will not split a larger
  chain into unrelated snapshots or mix prices from separate requests.
- `scan_banknifty_credit_spread()` connects the supplied directional signal,
  one quote snapshot and the deterministic spread selector. It does not
  generate or guess the directional signal.
- Pass `audit_log_path` to append each scan outcome (including no-signal,
  missing-data, exhausted-ladder and selected-pair events) to JSONL. Each
  record includes the full per-short hedge search audit and selection details.
  The caller should upload/retain this file as a workflow artifact.
- `collect_banknifty_websocket_snapshot()` subscribes in Angel One WebSocket
  2.0 LTP mode to the NSE index (exchange type 1) and NFO option contracts
  (exchange type 2). It supports up to 1,000 token subscriptions per session.
- A WebSocket snapshot is accepted only when every requested token has a
  positive LTP tick and exchange timestamps satisfy caller-supplied
  `max_age_ms` and `max_skew_ms`. Missing, stale or illiquid option ticks
  fail closed; no stale price is substituted.
- `scan_banknifty_credit_spread_websocket()` passes that validated cohort to
  the same direction-to-spread selector and can append the full decision to
  JSONL. REST LTP scanning remains limited to 50 instruments per request.
- `.github/workflows/banknifty-feed-check.yml` is a manual, read-only feed smoke test. Supply expiry, option side, timeout, maximum tick age and maximum timestamp skew; it uploads the result JSON/JSONL as an artifact. It places no orders.
- This remains read-only: no orders or webhook actions. The live-session
  WebSocket feed, actual token list and freshness/skew policy still require
  a market-session verification.

## Ported Nifty sell-side safeguards (pure helpers; signal wiring pending)

- Fresh EMA/VWAP crossover squeeze metrics use
  `spread = max(EMA5, EMA25, VWAP) - min(...)` and ATR(14), with a hard
  block when `spread / ATR < 0.5`. Missing/zero ATR fails open, matching Nifty.
- PDL is the minimum low of the previous session, but is eligible only when
  full-session option volume is at least 50,000. Below that threshold, PDL
  fallback is unavailable for that option contract.
- EMA/VWAP has priority over PDL. PDL is a confirmed close-cross below the
  previous-day low and remains limited to one fired signal per option type
  per session.

## Pending and open-position lifecycle

- `advance_pending_state()` mirrors Nifty precedence: EOD cancellation first,
  then fill touch, then EMA/VWAP setup invalidation (not applied to PDL
  pending signals), then five-candle expiry.
- A limit touch is only a fill trigger. The state changes to OPEN only when
  the caller supplies explicit fill confirmation.
- On confirmed fill, the stop is seeded from the fill candle's
  Supertrend(10,2) upper band, not the pending-phase stop.
- `advance_open_position_state()` tightens the stop with
  `min(previous_stop, live_supertrend_upper)`; it never loosens. It emits
  stop-touch or 15:20 EOD exit events. EOD has priority and the stored 1:2
  target remains metadata only.
- Exit-triggered state is cleared only after explicit exit confirmation.
  These are pure state transitions; no broker/webhook actions are called.

## Nifty entry/exit rules carried over from inspected source

The source of truth inspected on `main` was:
- `signal_engine.py`: fresh 5-minute EMA5/VWAP/EMA25 transition, with
  confirmed-close PDL breakdown as fallback (EMA/VWAP has priority).
- `pending.py`: EMA/VWAP entry limit is 40% from trigger-candle low toward
  high; PDL entry uses trigger-candle close. Pending orders expire after
  five subsequent candles and are not carried overnight.
- `indicators.py`: Supertrend(10,2), computed with Wilder-style ATR
  smoothing on full candle history.
- `position.py`: short-side stop is seeded from the fill candle's
  Supertrend upper band and tightened monotonically with `min(old, new)`.
  The open sell spread exits on stop touch or 3:20 PM EOD square-off.
- The stored 1:2 target is metadata only in the current Nifty code; it is
  not an open-position exit trigger.

The Bank Nifty module reproduces the signal/entry/stop calculations as pure
functions. It does not copy the Nifty webhook/order workflow.

## Important current limitations

1. The Bank Nifty module now has read-only market-data adapters, a one-snapshot
   spread scanner, JSONL audit logging and pure lifecycle transitions. It is
   not yet a continuously running live scanner or execution system.
2. The bearish direction evaluator now uses closed 5-minute Bank Nifty index
   indicator rows and maps its EMA/VWAP-first, PDL-fallback signals to CE
   spreads. A bullish-side rule has not been explicitly settled, so no inverse
   crossover or PDL-breakout rule is invented. PE-side signal generation is
   therefore incomplete.
3. Expiry selection is still an input. No nearest-weekly/monthly expiry rule
   has been approved or encoded.
4. REST quote snapshots are limited to 50 tokens per request. The WebSocket
   collector supports up to 1,000 token subscriptions, but a complete snapshot
   requires every option to tick within the chosen age/skew limits; illiquid
   contracts can make the scan return NO_MARKET_DATA.
5. The index resolver uses the current Angel One instrument master dynamically,
   but the live Bank Nifty index record, actual market-session candles and
   option quote response have not yet been verified in a market session.
6. The squeeze and PDL-volume quality rules are available as pure helpers,
   but their application to underlying index candles versus option-premium
   candles has not been settled. They are not silently applied to the index
   signal evaluator.
7. No Bank Nifty historical intraday options dataset/backtest has been
   validated. Do not infer profitability from the screening thresholds.
8. No broker order placement, webhook integration or actual paper-fill
   confirmation is enabled. State transitions require explicit external
   fill/exit confirmation and make no broker calls.

## Test

Run:

```bash
python -m unittest discover -s tests -v
```
