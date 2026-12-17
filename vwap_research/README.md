# Nifty 50 constituent VWAP research

This is a research-only path. It is not imported by `main.py`, does not call the webhook, and cannot place orders.

## Inputs

1. `constituent_1m.csv`: long format, columns `timestamp,symbol,open,high,low,close,volume`.
2. `weights.csv`: either a 50-row single snapshot (`symbol,weight`) or date-effective snapshots (`symbol,weight,effective_date`) with exactly 50 unique symbols on every effective date. Date-effective snapshots must cover every candle session being tested. Source weights from official NSE Indices/Nifty Indices constituent files; do not hardcode Reliance or any other weight. A single snapshot is a proxy only and must not be presented as historical truth.
3. `nifty_1m.csv`: Nifty 50 spot one-minute candles, columns `timestamp,close`.

All timestamps must use a consistent timezone (prefer ISO-8601 with +05:30). Candle rows must represent completed one-minute bars. Volume-weighted typical price is used to approximate intraday VWAP from OHLCV; this is not exchange tick-level VWAP.

## Run

From the repository root:

```bash
python vwap_research/backtest.py --candles data/constituent_1m.csv --weights data/weights.csv --nifty data/nifty_1m.csv --out vwap_research/results
```

The engine resets VWAP per symbol and trading session. It calculates weight-normalized pressure, equal-weight breadth, weight-adjusted breadth and five-minute pressure change. It evaluates subsequent Nifty spot returns at 5/10/15/30 minutes. Rows with fewer than 45 constituents or less than 90% observed index weight are excluded.

The four comparisons are weighted pressure, equal-weight breadth, pressure plus breadth, and pressure plus breadth plus acceleration. Results are descriptive signal tests, not option P&L or a deployable trading rule. No thresholds are optimized on the 15-session sample.

## Data integrity gates

- Validate exactly 50 unique symbols and positive weights.
- Preserve official effective weights by date. The engine fails closed if a candle session has no matching dated snapshot. Static 50-row weights are allowed only as an explicitly labelled proxy.
- Reject duplicate symbol/timestamp candles and inspect missing-minute coverage before interpreting results.
- Do not forward-fill missing constituent candles into a live signal.
- Exclude the final horizon minutes of each session so forward returns never cross the close.


## Live intraday bias

The live collector also writes `live_bias.csv` and prints one bias line per
minute to the Actions log. The calculation uses the official dated constituent
weights and a per-stock cumulative VWAP estimated from SNAP_QUOTE LTP multiplied
by increments in day traded volume. This is a trade-volume-weighted live proxy;
it is not the exchange's official VWAP. The first volume snapshot establishes
the baseline, so volume traded before the first received quote is not included.

A reading is available only with at least 45 fresh constituents and at least
90% of total index weight represented. Quotes older than 120 seconds and stocks
without any observed positive volume increment are excluded. Pressure and both
breadth measures are normalized to the observed constituent weight coverage.

- **BULLISH**: weighted pressure is positive and both equal-weight and
  weight-adjusted breadth are above 50%.
- **BEARISH**: weighted pressure is negative and both breadth measures are
  below 50%.
- **MIXED**: coverage is adequate but those measures do not all agree.
- **UNAVAILABLE**: constituent count or weight coverage is below the data gate.

The five-minute pressure change is populated only when a valid reading exists
at the exact five-minute prior timestamp. It is blank otherwise. These labels
are descriptive live bias, not calibrated probabilities, trade entries, or
recommendations. The morning tick artifact is replayed by the afternoon job to
continue the same session VWAP rather than resetting at midday.

The live readings are archived under `Live_Pressure/YYYY-MM-DD/live_bias.csv`
in Google Drive when Drive credentials are available, and also in the GitHub
Actions capture artifact.

## Google Drive archive (optional)

The live-capture workflow can archive each completed segment to a Google Drive
folder named `Nifty50_VWAP_Research`. It creates category/date folders
automatically and updates same-name files on workflow reruns. GitHub Actions
artifacts remain enabled as a second copy.

### One-time Google authorization

1. In Google Cloud Console, create a project and enable the Google Drive API.
2. Configure the OAuth consent screen. For a personal Gmail account, choose
   External and publish the app to Production before relying on long-lived
   refresh tokens. A Testing-mode external OAuth app may issue refresh tokens
   that expire after seven days.
3. Create an OAuth client with application type **Desktop app** and download
   its client JSON.
4. On your own computer, install the uploader requirements and run:

   ```bash
   pip install -r vwap_research/requirements.txt
   python vwap_research/drive_authorize.py --client-secrets client_secret.json --out token.json
   ```

   Complete Google's browser consent. The local `token.json` contains a
   refresh token and must be kept private.
5. In repository Settings → Secrets and variables → Actions, add:
   - `GOOGLE_OAUTH_CLIENT_JSON`: complete contents of the downloaded OAuth
     client JSON file.
   - `GOOGLE_DRIVE_TOKEN_JSON`: complete contents of the generated token.json.
6. Rerun the live-capture workflow. If both secrets are present, it creates
   `Nifty50_VWAP_Research` in the authorized Drive and archives files under
   `Live_Ticks/YYYY-MM-DD`, `One_Minute_Candles/YYYY-MM-DD`,
   `Live_Pressure/YYYY-MM-DD`, and `Daily_Summaries/YYYY-MM-DD`.

The OAuth scope is `drive.file`: the uploader only manages files and folders
created by this app. It does not get broad access to the rest of your Drive.
Never commit client credentials or token JSON to the repository. If Drive
credentials are not configured, the workflow continues using GitHub artifacts
without attempting a Drive upload.
