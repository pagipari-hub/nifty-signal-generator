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
- All candidate spreads are enumerated; no unapproved wing width or strike
  offset is imposed.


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

1. This first implementation is a tested strategy/rule module, not a live
   scanner. The existing `angelone_client.resolve_option_token()` and
   `fetch_spot_ltp()` are NIFTY-specific (including a hardcoded Nifty 50
   spot token). They must not be reused for Bank Nifty.
2. The live Bank Nifty index instrument record/token and live option-chain
   quote behavior have not yet been verified from a fresh instrument master
   and an actual market session. The code therefore accepts exact contract
   records and quote snapshots as inputs, and refuses guessed instrument data.
3. No Bank Nifty historical intraday options dataset/backtest has been
   validated yet. Do not infer profitability from the screening thresholds.
4. No live order placement, webhook integration, or paper fills are enabled.

## Test

Run:

```bash
python -m unittest discover -s tests -v
```
