"""Unit tests for src.sheets module with strict create_autospec mocks."""

from datetime import datetime
from unittest.mock import MagicMock, create_autospec, patch

import gspread
import pytest
from gspread.exceptions import APIError, WorksheetNotFound

from src.sheets import (
    CONVERSATIONS_COLUMNS,
    DAILY_COLUMNS,
    MASTER_COLUMNS,
    RUN_LOG_COLUMNS,
    SUPPRESSION_COLUMNS,
    add_leads,
    add_suppression,
    connect,
    create_daily_tab,
    ensure_tabs,
    extract_domain,
    get_lead,
    get_leads,
    is_paused,
    is_suppressed,
    log_message,
    log_run,
    read_approvals,
    retry_on_429,
    update_lead,
)


@pytest.fixture
def mock_sh():
    """Create an autospecced gspread.Spreadsheet mock."""
    return create_autospec(gspread.Spreadsheet, instance=True)


def test_extract_domain():
    """Verify clean domain extraction from various URL and email formats."""
    assert extract_domain("https://www.example.com/about") == "example.com"
    assert extract_domain("http://clinic.example.com:8080/contact") == "clinic.example.com"
    assert extract_domain("USER@SUB.EXAMPLE.COM") == "sub.example.com"
    assert extract_domain("example.com") == "example.com"
    assert extract_domain("") == ""


def test_retry_on_429_success_after_retries():
    """Verify that retry_on_429 retries and recovers on 429 APIError."""
    mock_resp_429 = MagicMock()
    mock_resp_429.status_code = 429
    mock_resp_429.json.return_value = {"error": {"code": 429, "message": "Rate limit"}}
    mock_resp_429.text = '{"error": {"code": 429, "message": "Rate limit"}}'

    call_count = 0

    @retry_on_429(max_retries=3, initial_delay=0.001, backoff_factor=1.0)
    def flappy_api():
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise APIError(mock_resp_429)
        return "success"

    result = flappy_api()
    assert result == "success"
    assert call_count == 3


def test_retry_on_429_exceeds_max_retries():
    """Verify that retry_on_429 raises APIError after exhausting max retries."""
    mock_resp_429 = MagicMock()
    mock_resp_429.status_code = 429
    mock_resp_429.json.return_value = {"error": {"code": 429, "message": "Rate limit"}}
    mock_resp_429.text = '{"error": {"code": 429, "message": "Rate limit"}}'

    call_count = 0

    @retry_on_429(max_retries=2, initial_delay=0.001, backoff_factor=1.0)
    def always_failing_api():
        nonlocal call_count
        call_count += 1
        raise APIError(mock_resp_429)

    with pytest.raises(APIError):
        always_failing_api()

    assert call_count == 3  # initial + 2 retries


def test_ensure_tabs_creates_all_tabs(mock_sh):
    """Test creating missing tabs with bold headers, freeze, dropdown and pause checkbox."""
    mock_sh.worksheets.return_value = []

    created_worksheets = {}

    def fake_add_worksheet(title, rows, cols):
        ws = create_autospec(gspread.Worksheet, instance=True)
        ws.title = title
        ws.id = 12345
        created_worksheets[title] = ws
        return ws

    mock_sh.add_worksheet.side_effect = fake_add_worksheet

    ensure_tabs(sh=mock_sh)

    # Verify all 6 tabs were created
    expected_tabs = ["Master", "Conversations", "Suppression", "Run Log", "Pipeline", "Stats"]
    for tab in expected_tabs:
        assert tab in created_worksheets

    master_ws = created_worksheets["Master"]
    master_ws.freeze.assert_called_once_with(rows=1)
    master_ws.add_validation.assert_called_once()
    mock_sh.batch_update.assert_called_once()  # Conditional formatting batch_update

    run_log_ws = created_worksheets["Run Log"]
    run_log_ws.freeze.assert_called_once_with(rows=1)
    # Checkbox in I1
    run_log_ws.add_validation.assert_called_once()


def test_ensure_tabs_idempotent_safe_to_run_twice(mock_sh):
    """Verify that ensure_tabs is safe to run repeatedly without duplicate creation."""
    ws_master = create_autospec(gspread.Worksheet, instance=True)
    ws_master.title = "Master"
    ws_conv = create_autospec(gspread.Worksheet, instance=True)
    ws_conv.title = "Conversations"
    ws_supp = create_autospec(gspread.Worksheet, instance=True)
    ws_supp.title = "Suppression"
    ws_run = create_autospec(gspread.Worksheet, instance=True)
    ws_run.title = "Run Log"
    ws_pipe = create_autospec(gspread.Worksheet, instance=True)
    ws_pipe.title = "Pipeline"
    ws_stats = create_autospec(gspread.Worksheet, instance=True)
    ws_stats.title = "Stats"

    mock_sh.worksheets.return_value = [ws_master, ws_conv, ws_supp, ws_run, ws_pipe, ws_stats]

    ensure_tabs(sh=mock_sh)
    # add_worksheet should not be called since all 6 tabs exist
    mock_sh.add_worksheet.assert_not_called()


def test_dedupe_by_email(mock_sh):
    """Verify add_leads skips leads whose lowercased email already exists in Master."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    supp_ws = create_autospec(gspread.Worksheet, instance=True)

    def fake_worksheet(title):
        if title == "Master":
            return master_ws
        if title == "Suppression":
            return supp_ws
        raise WorksheetNotFound(title)

    mock_sh.worksheet.side_effect = fake_worksheet

    supp_ws.get_all_values.return_value = [SUPPRESSION_COLUMNS]
    master_ws.get_all_values.return_value = [
        MASTER_COLUMNS,
        ["L-000001", "Existing Corp", "Alice", "CEO", "Tech", "Delhi", "https://existing.example.com", "existing@example.com"]
        + [""] * (len(MASTER_COLUMNS) - 8),
    ]

    leads_to_add = [
        {"Business Name": "Dup Corp", "Email": "EXISTING@EXAMPLE.COM", "Website": "https://newsite.example.com"},
        {"Business Name": "Fresh Corp", "Email": "fresh@example.com", "Website": "https://freshsite.example.com"},
    ]

    added_ids, skipped_count = add_leads(leads_to_add, sh=mock_sh)

    assert skipped_count == 1
    assert len(added_ids) == 1
    assert added_ids[0] == "L-000002"

    master_ws.append_rows.assert_called_once()
    appended_rows = master_ws.append_rows.call_args.args[0]
    assert len(appended_rows) == 1
    # Verify Fresh Corp was appended
    email_idx = MASTER_COLUMNS.index("Email")
    assert appended_rows[0][email_idx] == "fresh@example.com"


def test_dedupe_by_domain(mock_sh):
    """Verify add_leads skips leads whose website domain already exists in Master."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    supp_ws = create_autospec(gspread.Worksheet, instance=True)

    mock_sh.worksheet.side_effect = lambda t: master_ws if t == "Master" else supp_ws
    supp_ws.get_all_values.return_value = [SUPPRESSION_COLUMNS]

    master_ws.get_all_values.return_value = [
        MASTER_COLUMNS,
        ["L-000001", "Clinic A", "Dr. A", "Director", "Health", "Noida", "https://unique-domain.example.com/about", "dra@other.com"]
        + [""] * (len(MASTER_COLUMNS) - 8),
    ]

    leads_to_add = [
        # Domain matches existing unique-domain.example.com
        {"Business Name": "Clinic B", "Email": "drb@clinic.com", "Website": "http://www.unique-domain.example.com/home"},
        # New domain
        {"Business Name": "Clinic C", "Email": "drc@clinic.com", "Website": "https://another-domain.example.com"},
    ]

    added_ids, skipped_count = add_leads(leads_to_add, sh=mock_sh)
    assert skipped_count == 1
    assert len(added_ids) == 1
    assert added_ids[0] == "L-000002"


def test_suppression_skipping(mock_sh):
    """Verify add_leads skips leads whose email or domain is in Suppression."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    supp_ws = create_autospec(gspread.Worksheet, instance=True)

    mock_sh.worksheet.side_effect = lambda t: master_ws if t == "Master" else supp_ws
    master_ws.get_all_values.return_value = [MASTER_COLUMNS]
    supp_ws.get_all_values.return_value = [
        SUPPRESSION_COLUMNS,
        ["banned@example.com", "Unsubscribe", "2026-11-10"],
        ["blocked-domain.example.com", "Bounce", "2026-11-11"],
    ]

    leads_to_add = [
        {"Business Name": "Suppressed Email", "Email": "BANNED@EXAMPLE.COM", "Website": "https://valid.example.com"},
        {"Business Name": "Suppressed Domain", "Email": "ok@example.com", "Website": "https://blocked-domain.example.com"},
        {"Business Name": "Clean Lead", "Email": "clean@example.com", "Website": "https://clean.example.com"},
    ]

    added_ids, skipped_count = add_leads(leads_to_add, sh=mock_sh)
    assert skipped_count == 2
    assert len(added_ids) == 1
    assert added_ids[0] == "L-000001"


def test_lead_id_numbering_sequential(mock_sh):
    """Verify Lead IDs continue sequentially from highest existing ID."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    supp_ws = create_autospec(gspread.Worksheet, instance=True)

    mock_sh.worksheet.side_effect = lambda t: master_ws if t == "Master" else supp_ws
    supp_ws.get_all_values.return_value = [SUPPRESSION_COLUMNS]

    master_ws.get_all_values.return_value = [
        MASTER_COLUMNS,
        ["L-000005"] + [""] * (len(MASTER_COLUMNS) - 1),
        ["L-000042"] + [""] * (len(MASTER_COLUMNS) - 1),
        ["L-000012"] + [""] * (len(MASTER_COLUMNS) - 1),
    ]

    leads_to_add = [
        {"Business Name": "New 1", "Email": "one@example.com"},
        {"Business Name": "New 2", "Email": "two@example.com"},
    ]

    added_ids, skipped = add_leads(leads_to_add, sh=mock_sh)
    assert skipped == 0
    assert added_ids == ["L-000043", "L-000044"]


def test_create_daily_tab_not_overwriting_existing_rows(mock_sh):
    """Verify create_daily_tab only appends new Lead IDs and never overwrites existing rows."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    daily_ws = create_autospec(gspread.Worksheet, instance=True)
    daily_ws.title = "2026-11-14"

    mock_sh.worksheets.return_value = [master_ws, daily_ws]
    mock_sh.worksheet.side_effect = lambda t: master_ws if t == "Master" else daily_ws

    # Master has leads L-000001 and L-000002
    master_ws.get_all_values.return_value = [
        MASTER_COLUMNS,
        ["L-000001", "Alpha Clinic", "Dr. A", "Director", "Health", "Delhi", "https://alpha.example.com", "alpha@example.com", "valid", "", "", "", "", "", "85"] + [""] * (len(MASTER_COLUMNS) - 15),
        ["L-000002", "Beta Clinic", "Dr. B", "Director", "Health", "Noida", "https://beta.example.com", "beta@example.com", "valid", "", "", "", "", "", "90"] + [""] * (len(MASTER_COLUMNS) - 15),
    ]

    # Daily tab already exists and already contains L-000001 with custom approval state
    daily_ws.get_all_values.return_value = [
        DAILY_COLUMNS,
        ["L-000001", "Alpha Clinic", "Dr. A", "alpha@example.com", "Delhi", "85", "Hook 1", "First", "Subject 1", "Draft 1", "Yes", "Sent 10:00"],
    ]

    rows = [
        {"Lead ID": "L-000001", "Hook": "Hook New", "Subject": "Subject New", "Draft": "Draft New"},
        {"Lead ID": "L-000002", "Hook": "Hook Beta", "Subject": "Subject Beta", "Draft": "Draft Beta"},
    ]

    create_daily_tab("2026-11-14", rows, sh=mock_sh)

    # Verify add_worksheet was NOT called
    mock_sh.add_worksheet.assert_not_called()

    # Verify append_rows was called ONLY with L-000002
    daily_ws.append_rows.assert_called_once()
    appended = daily_ws.append_rows.call_args.args[0]
    assert len(appended) == 1
    assert appended[0][0] == "L-000002"
    # Identity values copied from Master
    assert appended[0][1] == "Beta Clinic"
    assert appended[0][2] == "Dr. B"
    assert appended[0][3] == "beta@example.com"
    assert appended[0][4] == "Noida"
    assert appended[0][5] == "90"
    # Approve starts blank
    approve_idx = DAILY_COLUMNS.index("Approve")
    assert appended[0][approve_idx] == ""


def test_get_and_update_lead(mock_sh):
    """Verify get_leads, get_lead and update_lead using batch calls."""
    master_ws = create_autospec(gspread.Worksheet, instance=True)
    mock_sh.worksheet.return_value = master_ws

    master_ws.get_all_values.return_value = [
        MASTER_COLUMNS,
        ["L-000001", "Acme Inc", "John", "CEO", "Tech", "Delhi", "acme.com", "j@acme.com", "valid", "", "", "", "", "", "80", "Signal", "Hook", "New"] + [""] * (len(MASTER_COLUMNS) - 18),
        ["L-000002", "Beta LLC", "Jane", "CTO", "Tech", "Noida", "beta.com", "j@beta.com", "valid", "", "", "", "", "", "85", "Signal", "Hook", "Approved"] + [""] * (len(MASTER_COLUMNS) - 18),
    ]

    all_leads = get_leads(status=None, sh=mock_sh)
    assert len(all_leads) == 2

    approved = get_leads(status="Approved", sh=mock_sh)
    assert len(approved) == 1
    assert approved[0]["Lead ID"] == "L-000002"

    lead_1 = get_lead("L-000001", sh=mock_sh)
    assert lead_1["Business Name"] == "Acme Inc"

    # Test update_lead
    update_lead("L-000001", {"Status": "Sent", "Follow-ups Sent": 1}, sh=mock_sh)
    master_ws.batch_update.assert_called_once()
    update_data = master_ws.batch_update.call_args.args[0]
    assert len(update_data) == 2
    # Verify cells updated at row 2
    assert "2" in update_data[0]["range"]
    assert "2" in update_data[1]["range"]


def test_read_approvals(mock_sh):
    """Verify read_approvals filters rows where Approve is Yes."""
    daily_ws = create_autospec(gspread.Worksheet, instance=True)
    mock_sh.worksheet.return_value = daily_ws

    daily_ws.get_all_values.return_value = [
        DAILY_COLUMNS,
        ["L-000001", "Alpha", "Alice", "a@example.com", "Delhi", "90", "Hook", "First", "Sub", "Draft", "Yes", ""],
        ["L-000002", "Beta", "Bob", "b@example.com", "Noida", "80", "Hook", "First", "Sub", "Draft", "No", ""],
        ["L-000003", "Gamma", "Charlie", "c@example.com", "Gurugram", "85", "Hook", "First", "Sub", "Draft", "Edit", ""],
        ["L-000004", "Delta", "Dave", "d@example.com", "Faridabad", "88", "Hook", "First", "Sub", "Draft", "yes ", ""],
    ]

    approved = read_approvals("2026-11-14", sh=mock_sh)
    assert len(approved) == 2
    approved_ids = [r["Lead ID"] for r in approved]
    assert approved_ids == ["L-000001", "L-000004"]


def test_utility_functions(mock_sh):
    """Verify log_message, log_run, add_suppression, is_suppressed, is_paused."""
    conv_ws = create_autospec(gspread.Worksheet, instance=True)
    run_ws = create_autospec(gspread.Worksheet, instance=True)
    supp_ws = create_autospec(gspread.Worksheet, instance=True)

    def fake_ws(name):
        if name == "Conversations":
            return conv_ws
        if name == "Run Log":
            return run_ws
        if name == "Suppression":
            return supp_ws
        raise WorksheetNotFound(name)

    mock_sh.worksheet.side_effect = fake_ws

    # 1. log_message
    conv_ws.get_all_values.return_value = [CONVERSATIONS_COLUMNS]
    log_message("M-1", "L-1", "T-1", "Out", "Subject", "Snippet", sh=mock_sh)
    conv_ws.append_rows.assert_called_once()

    # 2. log_run
    run_ws.get_all_values.return_value = [RUN_LOG_COLUMNS]
    log_run("enrich", "Success", 20, error="", sh=mock_sh)
    run_ws.append_rows.assert_called_once()

    # 3. add_suppression
    supp_ws.get_all_values.return_value = [SUPPRESSION_COLUMNS]
    add_suppression("bad@example.com", "Bounced", sh=mock_sh)
    supp_ws.append_rows.assert_called_once()

    # 4. is_suppressed
    supp_ws.get_all_values.return_value = [
        SUPPRESSION_COLUMNS,
        ["block@example.com", "Bounced", "2026-11-14"],
        ["blacklisted.com", "Unsubscribe", "2026-11-14"],
    ]
    assert is_suppressed("BLOCK@EXAMPLE.COM", sh=mock_sh) is True
    assert is_suppressed("user@blacklisted.com", sh=mock_sh) is True
    assert is_suppressed("clean@gooddomain.com", sh=mock_sh) is False

    # 5. is_paused
    mock_cell_true = MagicMock()
    mock_cell_true.value = "TRUE"
    run_ws.acell.return_value = mock_cell_true
    assert is_paused(sh=mock_sh) is True

    mock_cell_false = MagicMock()
    mock_cell_false.value = False
    run_ws.acell.return_value = mock_cell_false
    assert is_paused(sh=mock_sh) is False


def test_sheets_demo_workflow(mock_sh):
    """Verify sheets_demo runs the complete demo workflow."""
    from src.sheets_demo import run_demo

    with patch("src.sheets_demo.connect", return_value=mock_sh), \
         patch("src.sheets_demo.ensure_tabs") as mock_ensure, \
         patch("src.sheets_demo.add_leads", return_value=(["L-000001"], 0)) as mock_add, \
         patch("src.sheets_demo.get_leads", return_value=[{"Lead ID": "L-000001", "Email": "demo1@example.com", "Score": 85}]) as mock_get, \
         patch("src.sheets_demo.create_daily_tab") as mock_daily:
        run_demo()
        mock_ensure.assert_called_once_with(sh=mock_sh)
        mock_add.assert_called_once()
        mock_daily.assert_called_once()

