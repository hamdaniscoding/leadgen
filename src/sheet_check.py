"""Google Sheets verification module using gspread and a service account."""

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Union

import gspread
from dotenv import load_dotenv
from gspread.exceptions import APIError, SpreadsheetNotFound, WorksheetNotFound

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# IST is UTC+5:30
IST = timezone(timedelta(hours=5, minutes=30))


def resolve_path(path_input: Union[str, Path]) -> Path:
    """Resolve a file path relative to the project root if it is not absolute."""
    p = Path(path_input)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    if not p.exists() and Path(str(p) + ".json").exists():
        return Path(str(p) + ".json")
    return p


def get_service_account_client_email(service_account_path: Path) -> str:
    """Read only the 'client_email' field from the service account JSON file.

    Never prints or returns any other field.
    """
    try:
        with open(service_account_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("client_email", ""))
    except Exception:
        return ""


def sanitize_error(error: Exception) -> str:
    """Sanitize error messages to ensure no credentials, tokens or keys are leaked."""
    raw = str(error)
    sanitized = re.sub(
        r"(?i)\b(api_key|client_secret|key|secret|password|token)\s*[=:]\s*['\"]?[A-Za-z0-9_\-\.]{8,}['\"]?",
        r"\1=[REDACTED]",
        raw,
    )
    sanitized = re.sub(
        r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{12,}",
        "Bearer [REDACTED]",
        sanitized,
    )
    sanitized = re.sub(r"AIza[0-9A-Za-z-_]{35}", "[REDACTED]", sanitized)
    sanitized = re.sub(r"ya29\.[0-9A-Za-z-_]+", "[REDACTED]", sanitized)

    lines = [line.strip() for line in sanitized.splitlines() if line.strip()]
    short_msg = lines[0] if lines else "Unknown error"
    if len(short_msg) > 150:
        short_msg = short_msg[:147] + "..."
    return f"{type(error).__name__}: {short_msg}"


def check_sheets(
    service_account_file: Optional[Union[str, Path]] = None,
    spreadsheet_id: Optional[str] = None,
    catch_errors: bool = True,
) -> Optional[str]:
    """Authenticate with gspread, write to 'Setup Test' tab, and read back A1.

    Uses only the Google Sheets scope (https://www.googleapis.com/auth/spreadsheets).
    """
    service_account_path: Optional[Path] = None
    try:
        if service_account_file is None:
            env_sa = os.getenv("SERVICE_ACCOUNT_FILE")
            if not env_sa:
                raise ValueError("SERVICE_ACCOUNT_FILE environment variable is not set")
            service_account_path = resolve_path(env_sa)
        else:
            service_account_path = resolve_path(service_account_file)

        if not service_account_path.exists():
            raise FileNotFoundError(f"Service account file not found: {service_account_path.name}")

        if spreadsheet_id is None:
            spreadsheet_id = os.getenv("SPREADSHEET_ID")
            if not spreadsheet_id:
                raise ValueError("SPREADSHEET_ID environment variable is not set")

        client = gspread.service_account(
            filename=str(service_account_path),
            scopes=SCOPES,
        )

        sh = client.open_by_key(spreadsheet_id)

        try:
            ws = sh.worksheet("Setup Test")
        except WorksheetNotFound:
            ws = sh.add_worksheet(title="Setup Test", rows=10, cols=10)

        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        ws.update(values=[["Hello from leadgen", now_ist]], range_name="A1:B1")

        val = ws.acell("A1").value
        print(f"Sheets OK: wrote and read back {val}")
        return val

    except Exception as e:
        if not catch_errors:
            raise

        # Check for 403 Permission Error
        is_403 = (
            isinstance(e, PermissionError)
            or (isinstance(e, APIError) and getattr(e, "code", None) == 403)
            or (hasattr(e, "response") and getattr(getattr(e, "response", None), "status_code", None) == 403)
        )
        if is_403:
            client_email = ""
            if service_account_path and service_account_path.exists():
                client_email = get_service_account_client_email(service_account_path)
            msg = "Permission error (403): The Sheet is probably not shared with the service account as Editor."
            if client_email:
                msg += f" Please share it with: {client_email}"
            print(f"Sheets Error: {msg}")
            return None

        # Check for 404 Not Found Error
        is_404 = (
            isinstance(e, SpreadsheetNotFound)
            or (isinstance(e, APIError) and getattr(e, "code", None) == 404)
            or (hasattr(e, "response") and getattr(getattr(e, "response", None), "status_code", None) == 404)
        )
        if is_404:
            print("Sheets Error: Spreadsheet not found (404). Please check SPREADSHEET_ID.")
            return None

        # General error
        print(f"Sheets Error: {sanitize_error(e)}")
        return None


def main() -> int:
    """Load environment and run Google Sheets verification."""
    load_dotenv()
    result = check_sheets()
    return 0 if result is not None else 1


if __name__ == "__main__":
    sys.exit(main())
