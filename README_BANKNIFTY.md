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
- Enumerate all same-expiry, same-option-type, same-lot-size pairs where the
  long leg is further OTM than the short leg.
- A candidate is valid only when short premium is strictly below ₹300 and
  short premium minus hedge premium is strictly above ₹160.
- From valid candidates, select the pair with the lowest maximum loss per lot:
  (spread width - net credit) × lot size.
- Exact ties are resolved by higher net credit, then short symbol ascending,
  then hedge symbol ascending. This makes identical input snapshots produce
  identical selections.
- `select_best_spread_candidate()` returns a structured
  `BANKNIFTY_SPREAD_PAIR_SELECTED` audit record containing the thresholds,
  selection rule, tie-breakers, ranked valid candidates, selected strikes,
  leg premiums, net credit, spread width, lot size, maximum loss per unit and
  maximum loss per lot, and quote snapshot ID.
- If no valid pair exists, the selector returns `None`; the caller should log
  a separate `NO_VALID_SPREAD_PAIR` decision with the session, expiry,
  direction, quote snapshot ID and candidate rejection counts.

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
