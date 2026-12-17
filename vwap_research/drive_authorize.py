"""One-time local OAuth authorization for the Nifty 50 Drive uploader.

Run locally after creating a Google OAuth Desktop client:
  python vwap_research/drive_authorize.py --client-secrets client_secret.json --out token.json
The generated token.json contains a refresh token. Never commit or share it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--client-secrets", required=True, help="Downloaded Google OAuth Desktop client JSON")
    parser.add_argument("--out", default="token.json", help="Output authorized-user token JSON")
    args = parser.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secrets, SCOPES)
    credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    Path(args.out).write_text(credentials.to_json(), encoding="utf-8")
    print(f"Authorized. Token written to {args.out}")
    print("Add the complete file contents to GitHub Actions secret GOOGLE_DRIVE_TOKEN_JSON.")
    print("Add the OAuth client JSON contents to GOOGLE_OAUTH_CLIENT_JSON.")
    print("Do not commit either JSON file.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
