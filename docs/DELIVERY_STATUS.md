# Delivery status

## Current branch

feature/angelone-streaming-options-platform

## Broker decision

- Angel One is the sole target broker for market data and order execution.
- Shoonya is retired from the target architecture. The current legacy webhook remains only as a temporary migration dependency until Angel One supports and passes parity tests for entry, exit, and spread management.
- No new feature may add or extend Shoonya dependencies. Removing the legacy webhook and its workflow secrets/configuration is a required cutover task.

## Completed in this branch

- Recorded the Angel One-only target broker boundary and staged migration gates.
- Added a broker-neutral order-intent contract and deterministic paper execution gateway.
- Added Angel One SmartAPI WebSocket V2 adapter with grouped/deduplicated subscriptions, bounded reconnect supervisor, capped exponential backoff, subscription replay, WebSocket transport-pong heartbeat watchdog, tick freshness tracking, and bounded tick-buffer backpressure accounting. The watchdog callback wiring is exercised through the pinned SDK's actual `connect()` construction path; a simulated heartbeat timeout is tested through bounded reconnect and subscription replay.
- Added tests for WebSocket reconnect/re-subscribe, retry bounds/backoff, stale tick detection, bounded-buffer overflow, subscription formatting, and paper-order safety.
- Added a push/PR GitHub Actions unit-test workflow and isolated development test requirements.
- Added fail-closed placeholder for Angel One live execution. It cannot place an order in this phase.
- Added unit tests for idempotent paper submission, order validation, disabled live mode, and kill-switch blocking.

## Not yet implemented

- WebSocket live validation: the adapter now monitors actual WebSocket transport pong frames via the callback that SmartWebSocketV2 passes to websocket-client's WebSocketApp. A missing pong closes the socket and hands recovery to the single bounded reconnect supervisor. Unit tests exercise the pinned SDK callback contract, quiet instruments, pong refresh, and heartbeat timeout. A manual market-data-only soak runner/workflow is ready; its real Angel One market-session run and sanitized report remain outstanding.
- Runtime instrument-master universe for individual-stock F&O.
- Option-chain/OI/IV/Greeks analytics and normalized event bus.
- Angel One paper/live order lifecycle parity for entry, exit, spread management, modifications/cancellations, and broker order/trade/position reconciliation.
- Persistent order-intent store, portfolio risk engine, and controlled paper/shadow deployment.
- Final cutover: remove the legacy Shoonya webhook module, webhook configuration/secrets, and workflow wiring after parity gates pass.

## Release rule

Do not merge or enable live trading based on this foundation alone. Complete and test the remaining phases first. The legacy Shoonya execution path must not be treated as part of the final product.
