"""Upload completed Nifty 50 VWAP capture files to Google Drive.

Uses OAuth user credentials supplied through GitHub Actions secrets. The app
creates its own archive root and category/date folders, then upserts files by
name so rerunning a workflow does not create duplicate copies.
"""
from __future__ import annotations

import datetime as dt
import json
import mimetypes
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

IST = ZoneInfo("Asia/Kolkata")
SCOPES = ["https://www.googleapis.com/auth/drive.file"]
ROOT_NAME = "Nifty50_VWAP_Research"
CATEGORY_BY_FILE = {
    "ticks.csv": "Live_Ticks",
    "candles_1m.csv": "One_Minute_Candles",
    "live_pressure.csv": "Live_Pressure",
    "live_bias.csv": "Live_Pressure",
}
STATUS_PREFIX = "live_status_"


def required_secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def credentials_from_environment() -> Credentials:
    client_info = json.loads(required_secret("GOOGLE_OAUTH_CLIENT_JSON"))
    token_info = json.loads(required_secret("GOOGLE_DRIVE_TOKEN_JSON"))
    installed = client_info.get("installed") or client_info.get("web") or {}
    if installed.get("client_id") and token_info.get("client_id") != installed["client_id"]:
        raise RuntimeError("OAuth client JSON does not match the authorized token JSON.")
    return Credentials.from_authorized_user_info(token_info, SCOPES)


def find_folder(service, name: str, parent_id: str | None) -> str | None:
    clauses = [
        "trashed = false",
        "mimeType = 'application/vnd.google-apps.folder'",
        f"name = '{name.replace(chr(39), chr(92) + chr(39))}'",
    ]
    if parent_id:
        clauses.append(f"'{parent_id}' in parents")
    result = service.files().list(
        q=" and ".join(clauses),
        spaces="drive",
        fields="files(id,name)",
        pageSize=100,
    ).execute()
    matches = result.get("files", [])
    return matches[0]["id"] if matches else None


def ensure_folder(service, name: str, parent_id: str | None = None) -> str:
    existing = find_folder(service, name, parent_id)
    if existing:
        return existing
    metadata = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        metadata["parents"] = [parent_id]
    created = service.files().create(body=metadata, fields="id").execute()
    print(f"Created Drive folder: {name} ({created['id']})", flush=True)
    return created["id"]


def upsert_file(service, local_path: Path, parent_id: str) -> str:
    escaped = local_path.name.replace("'", "\\'")
    query = f"'{parent_id}' in parents and name = '{escaped}' and trashed = false"
    result = service.files().list(
        q=query, spaces="drive", fields="files(id,name)", pageSize=100
    ).execute()
    matches = result.get("files", [])
    mime_type = mimetypes.guess_type(local_path.name)[0] or "application/octet-stream"
    media = MediaFileUpload(str(local_path), mimetype=mime_type, resumable=True)
    if matches:
        file_id = matches[0]["id"]
        service.files().update(fileId=file_id, media_body=media, fields="id,name").execute()
        return f"updated:{local_path.name}"
    metadata = {"name": local_path.name, "parents": [parent_id]}
    service.files().create(body=metadata, media_body=media, fields="id,name").execute()
    return f"created:{local_path.name}"


def capture_date(output_dir: Path) -> str:
    for path in output_dir.glob(f"{STATUS_PREFIX}*.json"):
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get("date_ist")
            if value:
                return str(value)
        except (OSError, json.JSONDecodeError):
            continue
    return dt.datetime.now(IST).date().isoformat()


def category_for(path: Path) -> str:
    if path.name in CATEGORY_BY_FILE:
        return CATEGORY_BY_FILE[path.name]
    if path.name.startswith(STATUS_PREFIX):
        return "Daily_Summaries"
    return "Other_Capture_Files"


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--check":
        service = build("drive", "v3", credentials=credentials_from_environment(), cache_discovery=False)
        # A Drive API request verifies the OAuth token and its actual access.
        service.about().get(fields="user").execute()
        root_id = ensure_folder(service, ROOT_NAME)
        print(json.dumps({
            "drive_connection": "ok",
            "drive_root": ROOT_NAME,
            "root_folder_id": root_id,
        }, indent=2), flush=True)
        return 0

    if len(sys.argv) != 2:
        raise SystemExit(
            "Usage: python vwap_research/drive_upload.py <capture-output-directory> | --check"
        )
    output_dir = Path(sys.argv[1])
    if not output_dir.is_dir():
        raise RuntimeError(f"Capture output directory does not exist: {output_dir}")

    files = sorted(p for p in output_dir.rglob("*") if p.is_file())
    if not files:
        raise RuntimeError(f"No capture files found under {output_dir}")

    service = build("drive", "v3", credentials=credentials_from_environment(), cache_discovery=False)
    root_id = ensure_folder(service, ROOT_NAME)
    day = capture_date(output_dir)
    results = []
    for path in files:
        category_id = ensure_folder(service, category_for(path), root_id)
        day_id = ensure_folder(service, day, category_id)
        results.append(upsert_file(service, path, day_id))

    print(json.dumps({
        "drive_root": ROOT_NAME,
        "capture_date_ist": day,
        "files_uploaded": len(results),
        "results": results,
    }, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
