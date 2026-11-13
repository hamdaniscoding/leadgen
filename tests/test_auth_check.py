"""Unit tests for src.auth_check module mocking Gmail and Gemini services."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from google.auth.exceptions import RefreshError

from src.auth_check import (
    SCOPES,
    check_gemini,
    check_gmail,
    main,
    sanitize_error,
)


@pytest.fixture
def mock_env(monkeypatch, tmp_path):
    """Fixture providing temporary file paths and environment variables."""
    client_secret_file = tmp_path / "gmail_client.json"
    client_secret_file.write_text('{"installed": {"client_id": "dummy"}}', encoding="utf-8")

    token_file = tmp_path / "token.json"
    config_file = tmp_path / "config.yaml"
    config_file.write_text('gemini_model: "gemini-3.5-flash-lite"\n', encoding="utf-8")

    monkeypatch.setenv("GMAIL_CLIENT_SECRET_FILE", str(client_secret_file))
    monkeypatch.setenv("GMAIL_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("GEMINI_API_KEY", "dummy_gemini_api_key")

    return {
        "client_secret_file": client_secret_file,
        "token_file": token_file,
        "config_file": config_file,
    }


def test_sanitize_error():
    """Verify that sanitize_error redacts keys and sensitive patterns."""
    err1 = Exception("Failed call with key=AIzaSyB1234567890123456789012345678901")
    sanitized1 = sanitize_error(err1)
    assert "AIzaSyB1234567890123456789012345678901" not in sanitized1
    assert "[REDACTED]" in sanitized1

    err2 = ValueError("Invalid token=ya29.a0ARrdaM_secret_token_12345")
    sanitized2 = sanitize_error(err2)
    assert "ya29.a0ARrdaM_secret_token_12345" not in sanitized2
    assert "[REDACTED]" in sanitized2


def test_check_gmail_existing_valid_token(mock_env, capsys):
    """Test Gmail check when token file exists and can be refreshed."""
    token_file = mock_env["token_file"]
    token_file.write_text('{"token": "dummy_old"}', encoding="utf-8")

    mock_creds = MagicMock()
    mock_creds.valid = True
    mock_creds.refresh_token = "dummy_refresh"
    mock_creds.to_json.return_value = '{"token": "dummy_refreshed"}'

    mock_service = MagicMock()
    mock_profile = {"emailAddress": "testuser@example.com"}
    mock_service.users().getProfile().execute.return_value = mock_profile

    with patch("src.auth_check.Credentials.from_authorized_user_file", return_value=mock_creds) as mock_load, \
         patch("src.auth_check.build", return_value=mock_service) as mock_build:
        email = check_gmail(
            client_secret_file=mock_env["client_secret_file"],
            token_file=token_file,
        )

        assert email == "testuser@example.com"
        mock_load.assert_called_once_with(str(token_file), SCOPES)
        mock_creds.refresh.assert_called_once()
        mock_build.assert_called_once()
        mock_service.users().getProfile.assert_called_with(userId="me")

        captured = capsys.readouterr()
        assert captured.out.strip() == "Gmail OK: testuser@example.com"


def test_check_gmail_missing_token_flow(mock_env, capsys):
    """Test Gmail check when token file is missing and runs InstalledAppFlow."""
    token_file = mock_env["token_file"]
    if token_file.exists():
        token_file.unlink()

    mock_creds = MagicMock()
    mock_creds.valid = True
    mock_creds.to_json.return_value = '{"token": "newly_minted"}'

    mock_flow = MagicMock()
    mock_flow.run_local_server.return_value = mock_creds

    mock_service = MagicMock()
    mock_service.users().getProfile().execute.return_value = {"emailAddress": "flowuser@example.com"}

    with patch("src.auth_check.InstalledAppFlow.from_client_secrets_file", return_value=mock_flow) as mock_from_secrets, \
         patch("src.auth_check.build", return_value=mock_service):
        email = check_gmail(
            client_secret_file=mock_env["client_secret_file"],
            token_file=token_file,
        )

        assert email == "flowuser@example.com"
        mock_from_secrets.assert_called_once_with(str(mock_env["client_secret_file"]), SCOPES)
        mock_flow.run_local_server.assert_called_once_with(port=0)
        assert token_file.exists()
        assert token_file.read_text(encoding="utf-8") == '{"token": "newly_minted"}'

        captured = capsys.readouterr()
        assert captured.out.strip() == "Gmail OK: flowuser@example.com"


def test_check_gmail_refresh_fails_falls_back_to_flow(mock_env, capsys):
    """Test fallback to InstalledAppFlow when token refresh fails."""
    token_file = mock_env["token_file"]
    token_file.write_text('{"token": "invalid"}', encoding="utf-8")

    stale_creds = MagicMock()
    stale_creds.valid = False
    stale_creds.refresh_token = "bad_refresh"
    stale_creds.refresh.side_effect = RefreshError("Invalid grant")

    fresh_creds = MagicMock()
    fresh_creds.valid = True
    fresh_creds.to_json.return_value = '{"token": "fresh"}'

    mock_flow = MagicMock()
    mock_flow.run_local_server.return_value = fresh_creds

    mock_service = MagicMock()
    mock_service.users().getProfile().execute.return_value = {"emailAddress": "recovered@example.com"}

    with patch("src.auth_check.Credentials.from_authorized_user_file", return_value=stale_creds), \
         patch("src.auth_check.InstalledAppFlow.from_client_secrets_file", return_value=mock_flow) as mock_from_secrets, \
         patch("src.auth_check.build", return_value=mock_service):
        email = check_gmail(
            client_secret_file=mock_env["client_secret_file"],
            token_file=token_file,
        )

        assert email == "recovered@example.com"
        mock_from_secrets.assert_called_once()
        mock_flow.run_local_server.assert_called_once_with(port=0)

        captured = capsys.readouterr()
        assert captured.out.strip() == "Gmail OK: recovered@example.com"


def test_check_gmail_missing_client_secret(mock_env, capsys):
    """Test Gmail error reporting when client secret file is missing."""
    token_file = mock_env["token_file"]
    if token_file.exists():
        token_file.unlink()

    non_existent_secret = mock_env["client_secret_file"].parent / "does_not_exist.json"

    email = check_gmail(
        client_secret_file=non_existent_secret,
        token_file=token_file,
        catch_errors=True,
    )

    assert email is None
    captured = capsys.readouterr()
    assert "Gmail Error: FileNotFoundError: Client secret file not found: does_not_exist.json" in captured.out


def test_check_gemini_success(mock_env, capsys):
    """Test Gemini check success with mocked Client and generate_content."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = "ready\n"
    mock_client.models.generate_content.return_value = mock_response

    with patch("src.auth_check.genai.Client", return_value=mock_client) as mock_client_cls:
        reply = check_gemini(config_path=mock_env["config_file"])

        assert reply == "ready"
        mock_client_cls.assert_called_once_with(api_key="dummy_gemini_api_key")
        mock_client.models.generate_content.assert_called_once_with(
            model="gemini-3.5-flash-lite",
            contents="Reply with the single word: ready",
        )

        captured = capsys.readouterr()
        assert captured.out.strip() == "Gemini OK: ready"


def test_check_gemini_missing_api_key(mock_env, monkeypatch, capsys):
    """Test Gemini error reporting when GEMINI_API_KEY is not set."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    reply = check_gemini(config_path=mock_env["config_file"], catch_errors=True)
    assert reply is None

    captured = capsys.readouterr()
    assert "Gemini Error: ValueError: GEMINI_API_KEY environment variable is not set" in captured.out


def test_check_gemini_error_sanitization(mock_env, capsys):
    """Test that errors from Gemini containing secrets are properly sanitized."""
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = Exception(
        "API failed on key=AIzaSySecretKeyDummy1234567890123456789"
    )

    with patch("src.auth_check.genai.Client", return_value=mock_client):
        reply = check_gemini(config_path=mock_env["config_file"], catch_errors=True)
        assert reply is None

        captured = capsys.readouterr()
        assert "AIzaSySecretKeyDummy1234567890123456789" not in captured.out
        assert "[REDACTED]" in captured.out
        assert "Gemini Error:" in captured.out


def test_main_both_success(capsys):
    """Test main function when both checks pass."""
    with patch("src.auth_check.check_gmail", return_value="user@example.com"), \
         patch("src.auth_check.check_gemini", return_value="ready"), \
         patch("src.auth_check.load_dotenv"):
        exit_code = main()
        assert exit_code == 0


def test_main_failure(capsys):
    """Test main function when one check fails."""
    with patch("src.auth_check.check_gmail", return_value=None), \
         patch("src.auth_check.check_gemini", return_value="ready"), \
         patch("src.auth_check.load_dotenv"):
        exit_code = main()
        assert exit_code == 1
