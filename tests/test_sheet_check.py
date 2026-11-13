"""Unit tests for src.sheet_check module mocking gspread with create_autospec."""

from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import gspread
import pytest
from gspread.exceptions import APIError, SpreadsheetNotFound, WorksheetNotFound

from src.sheet_check import (
    SCOPES,
    check_sheets,
    get_service_account_client_email,
    main,
    sanitize_error,
)


@pytest.fixture
def mock_sheets_env(monkeypatch, tmp_path):
    """Fixture providing temporary service account file and environment variables."""
    sa_file = tmp_path / "service_account.json"
    sa_file.write_text(
        '{"type": "service_account", "client_email": "bot@example.com", "private_key": "SECRET_KEY_NEVER_PRINT"}',
        encoding="utf-8",
    )

    spreadsheet_id = "test_spreadsheet_id_12345"

    monkeypatch.setenv("SERVICE_ACCOUNT_FILE", str(sa_file))
    monkeypatch.setenv("SPREADSHEET_ID", spreadsheet_id)

    return {
        "sa_file": sa_file,
        "spreadsheet_id": spreadsheet_id,
    }


def test_scopes_only_sheets():
    """Verify that only the Google Sheets scope is configured."""
    assert SCOPES == ["https://www.googleapis.com/auth/spreadsheets"]


def test_autospec_catches_nonexistent_client_auth_attribute():
    """Verify that create_autospec on gspread.Client rejects .auth access.

    This test proves that autospeccing gspread.Client would have caught the
    AttributeError: 'Client' object has no attribute 'auth' bug.
    """
    mock_client = create_autospec(gspread.Client, instance=True)
    with pytest.raises(AttributeError, match="has no attribute 'auth'"):
        _ = mock_client.auth


def test_get_service_account_client_email_reads_only_email(mock_sheets_env):
    """Verify that only the client_email field is extracted from the service account file."""
    email = get_service_account_client_email(mock_sheets_env["sa_file"])
    assert email == "bot@example.com"


def test_check_sheets_success_with_autospec(mock_sheets_env, capsys):
    """Test successful execution with create_autospec against real gspread classes."""
    mock_client = create_autospec(gspread.Client, instance=True)
    mock_sh = create_autospec(gspread.Spreadsheet, instance=True)
    mock_ws = create_autospec(gspread.Worksheet, instance=True)
    mock_cell = create_autospec(gspread.Cell, instance=True)
    mock_cell.value = "Hello from leadgen"

    mock_client.open_by_key.return_value = mock_sh
    mock_sh.worksheet.return_value = mock_ws
    mock_ws.acell.return_value = mock_cell

    with patch("src.sheet_check.gspread.service_account", return_value=mock_client) as mock_sa:
        val = check_sheets(
            service_account_file=mock_sheets_env["sa_file"],
            spreadsheet_id=mock_sheets_env["spreadsheet_id"],
        )

        assert val == "Hello from leadgen"
        mock_sa.assert_called_once_with(
            filename=str(mock_sheets_env["sa_file"]),
            scopes=SCOPES,
        )
        mock_client.open_by_key.assert_called_once_with("test_spreadsheet_id_12345")
        mock_sh.worksheet.assert_called_once_with("Setup Test")

        mock_ws.update.assert_called_once()
        call_kwargs = mock_ws.update.call_args.kwargs
        assert call_kwargs.get("range_name") == "A1:B1"
        written_values = call_kwargs.get("values")
        assert written_values[0][0] == "Hello from leadgen"
        assert "IST" in written_values[0][1]

        mock_ws.acell.assert_called_once_with("A1")

        captured = capsys.readouterr()
        assert captured.out.strip() == "Sheets OK: wrote and read back Hello from leadgen"


def test_check_sheets_creates_worksheet_when_not_found(mock_sheets_env, capsys):
    """Test worksheet creation when 'Setup Test' is not found using autospec."""
    mock_client = create_autospec(gspread.Client, instance=True)
    mock_sh = create_autospec(gspread.Spreadsheet, instance=True)
    mock_ws = create_autospec(gspread.Worksheet, instance=True)
    mock_cell = create_autospec(gspread.Cell, instance=True)
    mock_cell.value = "Hello from leadgen"

    mock_client.open_by_key.return_value = mock_sh
    mock_sh.worksheet.side_effect = WorksheetNotFound("Setup Test")
    mock_sh.add_worksheet.return_value = mock_ws
    mock_ws.acell.return_value = mock_cell

    with patch("src.sheet_check.gspread.service_account", return_value=mock_client):
        val = check_sheets(
            service_account_file=mock_sheets_env["sa_file"],
            spreadsheet_id=mock_sheets_env["spreadsheet_id"],
        )

        assert val == "Hello from leadgen"
        mock_sh.worksheet.assert_called_once_with("Setup Test")
        mock_sh.add_worksheet.assert_called_once_with(title="Setup Test", rows=10, cols=10)
        captured = capsys.readouterr()
        assert captured.out.strip() == "Sheets OK: wrote and read back Hello from leadgen"


def test_check_sheets_permission_error_403(mock_sheets_env, capsys):
    """Test 403 error prints only client_email read from SERVICE_ACCOUNT_FILE."""
    mock_client = create_autospec(gspread.Client, instance=True)
    mock_client.open_by_key.side_effect = PermissionError("The caller does not have permission")

    with patch("src.sheet_check.gspread.service_account", return_value=mock_client):
        val = check_sheets(
            service_account_file=mock_sheets_env["sa_file"],
            spreadsheet_id=mock_sheets_env["spreadsheet_id"],
            catch_errors=True,
        )

        assert val is None
        captured = capsys.readouterr()
        assert "The Sheet is probably not shared with the service account as Editor" in captured.out
        assert "bot@example.com" in captured.out
        assert "SECRET_KEY_NEVER_PRINT" not in captured.out


def test_check_sheets_apierror_403(mock_sheets_env, capsys):
    """Test APIError with 403 prints permission message and only client_email."""
    mock_client = create_autospec(gspread.Client, instance=True)

    mock_response = MagicMock()
    mock_response.status_code = 403
    mock_response.json.return_value = {"error": {"code": 403, "message": "Forbidden"}}
    mock_response.text = '{"error": {"code": 403, "message": "Forbidden"}}'

    mock_client.open_by_key.side_effect = APIError(mock_response)

    with patch("src.sheet_check.gspread.service_account", return_value=mock_client):
        val = check_sheets(
            service_account_file=mock_sheets_env["sa_file"],
            spreadsheet_id=mock_sheets_env["spreadsheet_id"],
            catch_errors=True,
        )

        assert val is None
        captured = capsys.readouterr()
        assert "The Sheet is probably not shared with the service account as Editor" in captured.out
        assert "bot@example.com" in captured.out
        assert "SECRET_KEY_NEVER_PRINT" not in captured.out


def test_check_sheets_not_found_error_404(mock_sheets_env, capsys):
    """Test 404 error advises checking SPREADSHEET_ID."""
    mock_client = create_autospec(gspread.Client, instance=True)
    mock_response = MagicMock()
    mock_response.status_code = 404
    mock_client.open_by_key.side_effect = SpreadsheetNotFound(mock_response)

    with patch("src.sheet_check.gspread.service_account", return_value=mock_client):
        val = check_sheets(
            service_account_file=mock_sheets_env["sa_file"],
            spreadsheet_id=mock_sheets_env["spreadsheet_id"],
            catch_errors=True,
        )

        assert val is None
        captured = capsys.readouterr()
        assert "Spreadsheet not found (404). Please check SPREADSHEET_ID." in captured.out


def test_check_sheets_missing_service_account_env(monkeypatch, capsys):
    """Test error message when SERVICE_ACCOUNT_FILE environment variable is missing."""
    monkeypatch.delenv("SERVICE_ACCOUNT_FILE", raising=False)

    val = check_sheets(catch_errors=True)
    assert val is None

    captured = capsys.readouterr()
    assert "Sheets Error: ValueError: SERVICE_ACCOUNT_FILE environment variable is not set" in captured.out


def test_check_sheets_missing_spreadsheet_id_env(mock_sheets_env, monkeypatch, capsys):
    """Test error message when SPREADSHEET_ID environment variable is missing."""
    monkeypatch.delenv("SPREADSHEET_ID", raising=False)

    val = check_sheets(catch_errors=True)
    assert val is None

    captured = capsys.readouterr()
    assert "Sheets Error: ValueError: SPREADSHEET_ID environment variable is not set" in captured.out


def test_check_sheets_file_not_found(mock_sheets_env, capsys):
    """Test error message when service account file path does not exist."""
    non_existent = mock_sheets_env["sa_file"].parent / "missing_sa.json"

    val = check_sheets(service_account_file=non_existent, catch_errors=True)
    assert val is None

    captured = capsys.readouterr()
    assert "Sheets Error: FileNotFoundError: Service account file not found: missing_sa.json" in captured.out


def test_main_success():
    """Test main function returning 0 on success."""
    with patch("src.sheet_check.check_sheets", return_value="Hello from leadgen"), \
         patch("src.sheet_check.load_dotenv"):
        exit_code = main()
        assert exit_code == 0


def test_main_failure():
    """Test main function returning 1 on failure."""
    with patch("src.sheet_check.check_sheets", return_value=None), \
         patch("src.sheet_check.load_dotenv"):
        exit_code = main()
        assert exit_code == 1
