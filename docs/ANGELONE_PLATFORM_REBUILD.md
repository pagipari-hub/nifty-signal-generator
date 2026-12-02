# Angel One Streaming Options Platform — Rebuild Plan

## Scope and broker boundary

Angel One is the **only broker** for both market data and order execution. Shoonya is retired from the target architecture. The legacy Shoonya webhook is temporary migration debt and must be removed after Angel One reaches functional parity; no new feature may depend on Shoonya.

## Current baseline

The current runner is a scheduled, five-minute NIFTY weekly-options signal generator. It logs in through Angel One REST APIs, resolves a small set of NIFTY option strikes, fetches candles, calculates EMA/VWAP signals, and currently delegates order execution and spread management to a legacy Shoonya webhook. GitHub Actions is the scheduler. This is not yet a continuously running streaming platform.

## Target architecture

1. **Angel One market-data adapter** — SmartAPI WebSocket for live index, eligible stock-F&O underlyings, and option contracts; REST remains available for instrument master, historical candles, and recovery/backfill.
2. **Instrument universe** — build from the official Angel One/NSE instrument master at runtime. Never maintain a hand-written stock list or assume a contract is tradable because it appeared in yesterday's cache. Validate expiry, lot size, symbol/token, and exchange segment.
3. **Options intelligence** — option-chain snapshots and streaming quotes; OI/change in OI, volume, bid/ask spread, IV and Greeks only where inputs and calculation method are explicit. Mark unavailable/stale values rather than fabricate them.
4. **Strategy engine** — independent strategy modules consuming normalized events and emitting immutable signal proposals. Existing NIFTY strategy remains isolated until migration is tested.
5. **Risk engine** — position sizing, max loss, exposure, liquidity/spread checks, daily loss limits, order throttles, duplicate-signal protection, and kill switch.
6. **Angel One execution adapter** — order placement, modification, cancellation, order/trade book reconciliation, and position reconciliation. No strategy module calls SmartAPI order methods directly.
7. **Runtime split** — a persistent process (VM/container) owns WebSocket connections and real-time decisions. GitHub Actions is for CI, tests, scheduled instrument refreshes, and reports—not five-minute polling as a substitute for streaming.
8. **Observability and audit** — timestamped raw/normalized event logs, signal decisions, risk rejections, order lifecycle, reconnects, data gaps, and reconciliation results.

## Safe delivery sequence

- Phase 0: lock the Angel One-only broker boundary and inventory every legacy Shoonya execution dependency.
- Phase 1: normalized market-data event model, WebSocket adapter, instrument subscription manager, reconnect/heartbeat/data-staleness handling, and deterministic tests.
- Phase 2: option-chain/analytics and strategy interfaces; replay historical or captured events.
- Phase 3: paper execution and full order lifecycle simulation.
- Phase 4: Angel One execution adapter for entry, exit, spread management, order modification/cancellation, and broker reconciliation. Live placement remains disabled by default.
- Phase 5: prove parity in paper/shadow mode, cut over the existing strategy, then delete the Shoonya webhook, webhook secrets/configuration, and workflow wiring.
- Phase 6: operational monitoring and separately controlled live rollout after all safety gates pass.

## Non-negotiable safety rules

- Angel One is the only broker in the final system; do not add Shoonya fallbacks or new Shoonya dependencies.
- Live order placement is disabled by default.
- No live order can be sent unless an explicit runtime enable flag, risk checks, and kill-switch checks all pass.
- Never infer a fill from an order acknowledgement; reconcile with broker order/trade/position data.
- Use idempotency keys and persisted order intents to prevent duplicate orders after retries or restarts.
- Reject stale quotes, invalid contracts, missing lot sizes, crossed/illiquid markets, and orders beyond configured risk limits.
- Secrets belong in GitHub/host secret stores, never committed files or logs.
- Do not delete the legacy execution path until Angel One has passed entry/exit/spread-management parity tests; deletion is a required cutover step, not an optional long-term fallback.

## Acceptance gates

Each phase must include unit tests and recorded evidence. A feature is not complete merely because it imports or connects: reconnects, data gaps, duplicate events, rate limits, partial fills, rejected orders, restarts, and broker reconciliation must be tested. The existing strategy's behavior must remain unchanged until the Angel One migration is separately tested and approved.
