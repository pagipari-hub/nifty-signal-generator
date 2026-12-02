# Delivery status

## Current branch
feature/angelone-streaming-options-platform

## Completed in this branch
- Recorded the agreed broker boundary: Angel One market data and execution; Shoonya VM remains separate and untouched.
- Added the staged rebuild plan and safety/acceptance gates.
- Added a broker-neutral order-intent contract and deterministic paper execution gateway.
- Added a thin Angel One SmartAPI WebSocket V2 adapter with grouped/deduplicated token subscriptions and callback forwarding.
- Added focused tests for streaming subscription formatting and paper-order safety.
- Added a push/PR GitHub Actions unit-test workflow and isolated development test requirements.
- Added fail-closed placeholder for Angel One live execution. It cannot place an order in this phase.
- Added unit tests for idempotent paper submission, order validation, disabled live mode, and kill-switch blocking.

## Not yet implemented
- Production WebSocket lifecycle hardening: bounded reconnect policy, heartbeat/data-staleness monitoring, subscription resync verification, and event-queue backpressure. The SDK socket adapter is only the first layer.
- Runtime instrument-master universe for individual-stock F&O.
- Option-chain/OI/IV/Greeks analytics and normalized event bus.
- Risk engine, persistent order-intent store, broker order/trade/position reconciliation.
- Angel One live order mapping and controlled paper/shadow deployment.

## Release rule
Do not merge or enable live trading based on this foundation alone. Complete and test the remaining phases first.
