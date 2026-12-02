# Angel One WebSocket market-session soak test

This is a **market-data-only** validation. It must not place, modify, or cancel orders.

## Preconditions

- Use a dedicated Angel One test/runtime account where possible.
- Run during the NSE market session on a machine with stable network connectivity.
- Keep API key, client code, JWT, and feed token in environment variables or the host secret store. Never paste them into terminal transcripts, CI logs, issues, or commits.
- Use one liquid NSE cash/index instrument and one actively traded NSE F&O contract. Resolve current tokens from the official instrument master; do not reuse stale tokens.
- Confirm the installed `smartapi-python` version is the repository-pinned `1.5.5` and that its `SmartWebSocketV2` exposes the `on_control_message` callback used for protocol pong monitoring.

## Test procedure

1. Start the stream with the two resolved subscriptions and a bounded tick buffer sized for the expected load.
2. Run continuously for at least 90 minutes. Record start/end timestamps, SDK version, instrument identifiers/tokens, received tick count, protocol pong count, reconnect count, heartbeat timeout count, buffer depth high-water mark, and dropped tick count. Do not record credentials.
3. During the run, observe natural network/broker disconnects. Verify each reconnect causes a fresh subscription request for every configured token.
4. Confirm protocol pong packets refresh heartbeat health even when an instrument has no trades. Market ticks alone must not refresh heartbeat health.
5. Confirm a missing protocol pong closes the socket and enters the bounded reconnect path; verify the reconnect limit is respected.
6. Confirm buffer overflow increments the drop counter and is treated as a data-quality failure, not silently ignored.
7. Stop the process with the normal shutdown signal. Confirm the socket and watchdog thread stop and no further reconnect is attempted.

## Pass criteria

- No unexpected process crash or stuck shutdown.
- Every successful connection is followed by the complete configured subscription set.
- Protocol heartbeat remains healthy; any timeout is surfaced and recovered within the configured reconnect policy.
- No unreported buffer drops. Any non-zero drop count is a failed run requiring capacity/consumer investigation.
- Tick timestamps and counts are captured sufficiently to inspect data gaps.
- No order endpoint is called and no order is placed.

## Evidence to attach to the delivery record

Attach a sanitized run report containing the SDK version, test window, instruments (symbols only), tick/pong counts, reconnects, heartbeat timeouts, buffer high-water mark, dropped count, shutdown result, and any data gaps. Do not mark the WebSocket phase complete until this report is reviewed and accepted.
