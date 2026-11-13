"""Authentication verification module for Gmail OAuth and Gemini API."""

import os
import re
import sys
from pathlib import Path
from typing import Optional, Union

import yaml
from dotenv import load_dotenv
from google import genai
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_path(path_input: Union[str, Path]) -> Path:
    """Resolve a file path relative to the project root if it is not absolute."""
    p = Path(path_input)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    if not p.exists() and Path(str(p) + ".json").exists():
        return Path(str(p) + ".json")
    return p


def sanitize_error(error: Exception) -> str:
    """Sanitize error messages to ensure no credentials, tokens or API keys are leaked."""
    raw = str(error)
    # Redact common key/secret/token patterns with = or :
    sanitized = re.sub(
        r"(?i)\b(api_key|client_secret|key|secret|password|token)\s*[=:]\s*['\"]?[A-Za-z0-9_\-\.]{8,}['\"]?",
        r"\1=[REDACTED]",
        raw,
    )
    # Redact Bearer tokens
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


def check_gmail(
    client_secret_file: Optional[Union[str, Path]] = None,
    token_file: Optional[Union[str, Path]] = None,
    catch_errors: bool = True,
) -> Optional[str]:
    """Verify Gmail authentication via OAuth installed-app flow or refresh.

    Uses scopes gmail.send and gmail.readonly only.
    Fetches user profile and prints 'Gmail OK: <email address>'.
    """
    try:
        if client_secret_file is None:
            env_secret = os.getenv("GMAIL_CLIENT_SECRET_FILE")
            if not env_secret:
                raise ValueError("GMAIL_CLIENT_SECRET_FILE environment variable is not set")
            client_secret_path = resolve_path(env_secret)
        else:
            client_secret_path = resolve_path(client_secret_file)

        if token_file is None:
            env_token = os.getenv("GMAIL_TOKEN_FILE")
            if not env_token:
                raise ValueError("GMAIL_TOKEN_FILE environment variable is not set")
            token_path = resolve_path(env_token)
        else:
            token_path = resolve_path(token_file)

        creds = None
        if token_path.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
            except Exception:
                creds = None

        if creds and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        elif creds and not creds.valid:
            creds = None

        if not creds or not creds.valid:
            if not client_secret_path.exists():
                raise FileNotFoundError(f"Client secret file not found: {client_secret_path.name}")
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), SCOPES)
            creds = flow.run_local_server(port=0)

        token_path.parent.mkdir(parents=True, exist_ok=True)
        with open(token_path, "w", encoding="utf-8") as f:
            f.write(creds.to_json())

        service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        profile = service.users().getProfile(userId="me").execute()
        email_address = profile.get("emailAddress", "")
        print(f"Gmail OK: {email_address}")
        return email_address

    except Exception as e:
        if not catch_errors:
            raise
        print(f"Gmail Error: {sanitize_error(e)}")
        return None


def check_gemini(
    config_path: Optional[Union[str, Path]] = None,
    catch_errors: bool = True,
) -> Optional[str]:
    """Verify Gemini API connection using Flash-Lite model from config.yaml.

    Sends 'Reply with the single word: ready' and prints 'Gemini OK: <reply>'.
    """
    try:
        if config_path is None:
            cfg_path = PROJECT_ROOT / "config.yaml"
        else:
            cfg_path = resolve_path(config_path)

        if not cfg_path.exists():
            raise FileNotFoundError(f"Config file not found: {cfg_path.name}")

        with open(cfg_path, "r", encoding="utf-8") as f:
            config_data = yaml.safe_load(f) or {}

        gemini_model = config_data.get("gemini_model")
        if not gemini_model:
            raise ValueError("gemini_model key not found in config.yaml")

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY environment variable is not set")

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=gemini_model,
            contents="Reply with the single word: ready",
        )
        reply = (response.text or "").strip()
        print(f"Gemini OK: {reply}")
        return reply

    except Exception as e:
        if not catch_errors:
            raise
        print(f"Gemini Error: {sanitize_error(e)}")
        return None


def main() -> int:
    """Load environment and run both auth checks."""
    load_dotenv()
    gmail_ok = check_gmail() is not None
    gemini_ok = check_gemini() is not None
    return 0 if (gmail_ok and gemini_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
