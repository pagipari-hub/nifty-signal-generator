# Angel One WebSocket market-session soak test

This is a **market-data-only** validation. It must not place, modify, or cancel orders.

## Preconditions

- Use a dedicated Angel One test/runtime account where possible.
- Run during the NSE market session on a machine with stable network connectivity.
- Keep API key, client code, JWT, and feed token in environment variables or the host secret store. Never paste them into terminal transcripts, CI logs, issues, or commits.
- Use one liquid NSE cash/index instrument and one actively traded NSE F&O contract. Resolve current tokens from the official instrument master; do not reuse stale tokens.
- Confirm the installed `smartapi-python` version is the repository-pinned `1.5.5` and that its `SmartWebSocketV2.connect()` passes the configured `on_pong` callback to websocket-client's `WebSocketApp`. The adapter replaces this callback with a transport-pong watchdog handler; market-data ticks are not heartbeat evidence.

## Run the supplied soak harness

The repository includes `scripts/angelone_ws_soak.py` and a manual GitHub Actions workflow definition named **Angel One WebSocket market soak (manual)**. The workflow reuses the existing Angel One Actions secrets (`ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PASSWORD`, `ANGEL_TOTP_SECRET`) and uploads only the sanitized report. Important: because this PR is intentionally still a draft and the workflow file is only on the feature branch, GitHub's Actions UI will not show its Run workflow button until the workflow exists on the default branch. Do not merge merely to enable this test. For pre-merge validation, run the supplied script locally during NSE market hours using the command below; the workflow definition is staged for an approved post-merge run. Do not include credentials in workflow inputs.

Set these environment variables in the shell or secret manager (never put values in source control):

- `ANGEL_API_KEY`
- `ANGEL_CLIENT_CODE`
- `ANGEL_PASSWORD`
- `ANGEL_TOTP_SECRET`
- `ANGEL_WS_SUBSCRIPTIONS`: JSON array of objects with `exchange_type`, `token`, and `symbol`. Example shape only: `[{"exchange_type":1,"token":"<current-token>","symbol":"NIFTY"},{"exchange_type":2,"token":"<current-token>","symbol":"CURRENT_FNO_SYMBOL"}]`

Optional settings: `ANGEL_WS_SOAK_SECONDS=5400`, `ANGEL_WS_BUFFER_CAPACITY=50000`, `ANGEL_WS_MAX_RECONNECTS=5`, and `ANGEL_WS_SOAK_REPORT=angelone_ws_soak_report.json`.

Install the pinned dependencies and run:

```bash
pip install -r requirements.txt
python -m scripts.angelone_ws_soak
```

The runner uses the existing `login_with_cache()` authentication flow, writes a sanitized JSON report, and exits non-zero if the requested duration is not completed, no connection/pong is observed, the minimum tick count is not met, accepted ticks are not drained by the consumer, ticks are dropped, or shutdown does not complete. The report includes accepted/consumed tick counts and average ticks per minute so the traffic level is reviewable. The manual workflow uploads only this report; it does not upload the session cache. It accepts a minimum-tick threshold (default 100) and uses a bounded 50,000-tick buffer. The workflow is manual-only and never places orders.

## Test procedure

1. Start the stream with the two resolved subscriptions and a bounded tick buffer sized for the expected load.
2. Run continuously for at least 90 minutes. Record start/end timestamps, SDK version, instrument identifiers/tokens, received tick count, WebSocket transport pong count, reconnect count, heartbeat timeout count, buffer depth high-water mark, and dropped tick count. Do not record credentials.
3. During the run, observe natural network/broker disconnects. Verify each reconnect causes a fresh subscription request for every configured token.
4. Confirm WebSocket transport pong frames refresh heartbeat health even when an instrument has no trades. Market ticks alone must not refresh heartbeat health.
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
