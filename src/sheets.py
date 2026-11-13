"""Google Sheets integration layer for lead generation pipeline using gspread."""

import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
from urllib.parse import urlparse

import gspread
from dotenv import load_dotenv
from gspread.exceptions import APIError, SpreadsheetNotFound, WorksheetNotFound
from gspread.utils import ValidationConditionType, ValueInputOption

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# IST is UTC+5:30
IST = timezone(timedelta(hours=5, minutes=30))

MASTER_COLUMNS = [
    "Lead ID", "Business Name", "Contact Person", "Role", "Niche", "City",
    "Website", "Email", "Email Check", "Phone", "Social Link", "Address",
    "Source", "Date Found", "Score", "Key Signals", "Hook", "Status",
    "Date First Sent", "Last Contacted", "Follow-ups Sent", "Next Action Date",
    "Template Used", "Gmail Thread ID", "Replied", "Reply Label",
    "Meeting Date", "Converted", "Deal Value", "Notes"
]

CONVERSATIONS_COLUMNS = [
    "Message ID", "Lead ID", "Thread ID", "Direction", "Date Time",
    "Subject", "Snippet", "Label", "Needs Reply"
]

SUPPRESSION_COLUMNS = [
    "Email or Domain", "Reason", "Date Added"
]

RUN_LOG_COLUMNS = [
    "Timestamp", "Stage", "Result", "Count", "Error"
]

PIPELINE_COLUMNS = [
    "Status", "Count", "Total Deal Value"
]

STATS_COLUMNS = [
    "Month", "Leads Found", "Qualified", "Approached", "Emails Sent",
    "Replies", "Positive Replies", "Meetings", "Converted", "Unsubscribes",
    "Bounces", "Reply Rate", "Positive Reply Rate", "Bounce Rate", "Conversion Rate"
]

DAILY_COLUMNS = [
    "Lead ID", "Business Name", "Contact Person", "Email", "City", "Score",
    "Hook", "Email Type", "Subject", "Draft", "Approve", "Send Result"
]

STATUS_VALUES = [
    "New",
    "Approved",
    "Sent",
    "Followed Up 1",
    "Followed Up 2",
    "Replied",
    "Meeting Booked",
    "Converted",
    "No Response",
    "Not Interested",
    "Bounced",
    "Unsubscribed",
]

APPROVE_VALUES = [
    "Yes",
    "No",
    "Edit",
]

STATUS_COLORS = {
    # Positive / engaged: greens
    "Replied": (0.85, 0.95, 0.85),
    "Meeting Booked": (0.70, 0.90, 0.70),
    "Converted": (0.55, 0.85, 0.55),
    # Active outreach: blues and yellows
    "New": (1.00, 0.98, 0.80),
    "Approved": (0.85, 0.92, 1.00),
    "Sent": (0.75, 0.85, 0.98),
    "Followed Up 1": (0.85, 0.80, 0.95),
    "Followed Up 2": (0.75, 0.70, 0.90),
    # Inactive / closed: grays and reds
    "No Response": (0.93, 0.93, 0.93),
    "Not Interested": (0.98, 0.85, 0.85),
    "Bounced": (0.95, 0.75, 0.75),
    "Unsubscribed": (0.90, 0.65, 0.65),
}


def retry_on_429(max_retries: int = 5, initial_delay: float = 1.0, backoff_factor: float = 2.0):
    """Decorator to retry operations on Google Sheets 429 rate limit error."""
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            delay = initial_delay
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    is_429 = (
                        isinstance(e, APIError)
                        and (
                            getattr(e, "code", None) == 429
                            or getattr(getattr(e, "response", None), "status_code", None) == 429
                        )
                    )
                    if is_429 and attempt < max_retries:
                        time.sleep(delay)
                        delay *= backoff_factor
                        continue
                    raise
        return wrapper
    return decorator


def resolve_path(path_input: Union[str, Path]) -> Path:
    """Resolve a file path relative to project root if it is not absolute."""
    p = Path(path_input)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    if not p.exists() and Path(str(p) + ".json").exists():
        return Path(str(p) + ".json")
    return p


def col_to_letter(col_idx: int) -> str:
    """Convert 1-based column index to A1 column letter (e.g. 1 -> A, 28 -> AB)."""
    res = ""
    while col_idx > 0:
        col_idx, rem = divmod(col_idx - 1, 26)
        res = chr(65 + rem) + res
    return res


def extract_domain(url_or_email: str) -> str:
    """Extract clean domain from a URL or email address."""
    if not url_or_email:
        return ""
    s = url_or_email.strip().lower()
    if "@" in s and not s.startswith("http"):
        return s.split("@")[-1].strip()
    if not (s.startswith("http://") or s.startswith("https://")):
        s = "http://" + s
    parsed = urlparse(s)
    netloc = parsed.netloc or parsed.path
    netloc = netloc.split(":")[0]  # remove port if any
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc.strip().lower()


@retry_on_429()
def connect(
    service_account_file: Optional[Union[str, Path]] = None,
    spreadsheet_id: Optional[str] = None,
) -> gspread.Spreadsheet:
    """Authenticate with gspread using service account and return the spreadsheet."""
    load_dotenv()
    if service_account_file is None:
        sa_env = os.getenv("SERVICE_ACCOUNT_FILE")
        if not sa_env:
            raise ValueError("SERVICE_ACCOUNT_FILE environment variable is not set")
        sa_path = resolve_path(sa_env)
    else:
        sa_path = resolve_path(service_account_file)

    if not sa_path.exists():
        raise FileNotFoundError(f"Service account file not found: {sa_path.name}")

    if spreadsheet_id is None:
        spreadsheet_id = os.getenv("SPREADSHEET_ID")
        if not spreadsheet_id:
            raise ValueError("SPREADSHEET_ID environment variable is not set")

    client = gspread.service_account(
        filename=str(sa_path),
        scopes=SCOPES,
    )
    return client.open_by_key(spreadsheet_id)


@retry_on_429()
def ensure_tabs(sh: Optional[gspread.Spreadsheet] = None) -> None:
    """Create any missing tabs, safe to run twice, with bold frozen header rows."""
    if sh is None:
        sh = connect()

    existing_ws = {w.title: w for w in sh.worksheets()}

    # 1. Master Tab
    if "Master" not in existing_ws:
        master_ws = sh.add_worksheet(title="Master", rows=1000, cols=len(MASTER_COLUMNS))
        master_ws.update(values=[MASTER_COLUMNS], range_name=f"A1:{col_to_letter(len(MASTER_COLUMNS))}1")
        master_ws.freeze(rows=1)
        master_ws.format(f"A1:{col_to_letter(len(MASTER_COLUMNS))}1", {"textFormat": {"bold": True}})

        # Dropdown validation on Status
        status_idx = MASTER_COLUMNS.index("Status") + 1
        status_col = col_to_letter(status_idx)
        master_ws.add_validation(
            f"{status_col}2:{status_col}",
            ValidationConditionType.one_of_list,
            STATUS_VALUES,
            showCustomUi=True,
        )

        # Colour conditional formatting on Status
        try:
            cf_requests = []
            for status_val, rgb in STATUS_COLORS.items():
                cf_requests.append({
                    "addConditionalFormatRule": {
                        "rule": {
                            "ranges": [{
                                "sheetId": master_ws.id,
                                "startRowIndex": 1,
                                "startColumnIndex": status_idx - 1,
                                "endColumnIndex": status_idx,
                            }],
                            "booleanRule": {
                                "condition": {
                                    "type": "TEXT_EQ",
                                    "values": [{"userEnteredValue": status_val}],
                                },
                                "format": {
                                    "backgroundColor": {
                                        "red": rgb[0],
                                        "green": rgb[1],
                                        "blue": rgb[2],
                                    }
                                },
                            },
                        },
                        "index": 0,
                    }
                })
            if cf_requests:
                sh.batch_update({"requests": cf_requests})
        except Exception:
            pass  # Non-fatal if conditional formatting request cannot be applied

    # 2. Conversations Tab
    if "Conversations" not in existing_ws:
        conv_ws = sh.add_worksheet(title="Conversations", rows=1000, cols=len(CONVERSATIONS_COLUMNS))
        conv_ws.update(values=[CONVERSATIONS_COLUMNS], range_name=f"A1:{col_to_letter(len(CONVERSATIONS_COLUMNS))}1")
        conv_ws.freeze(rows=1)
        conv_ws.format(f"A1:{col_to_letter(len(CONVERSATIONS_COLUMNS))}1", {"textFormat": {"bold": True}})

    # 3. Suppression Tab
    if "Suppression" not in existing_ws:
        supp_ws = sh.add_worksheet(title="Suppression", rows=500, cols=len(SUPPRESSION_COLUMNS))
        supp_ws.update(values=[SUPPRESSION_COLUMNS], range_name=f"A1:{col_to_letter(len(SUPPRESSION_COLUMNS))}1")
        supp_ws.freeze(rows=1)
        supp_ws.format(f"A1:{col_to_letter(len(SUPPRESSION_COLUMNS))}1", {"textFormat": {"bold": True}})

    # 4. Run Log Tab
    if "Run Log" not in existing_ws:
        run_ws = sh.add_worksheet(title="Run Log", rows=1000, cols=10)
        run_ws.update(values=[RUN_LOG_COLUMNS], range_name=f"A1:{col_to_letter(len(RUN_LOG_COLUMNS))}1")
        run_ws.freeze(rows=1)
        run_ws.format(f"A1:{col_to_letter(len(RUN_LOG_COLUMNS))}1", {"textFormat": {"bold": True}})
        # Label PAUSE_SENDING in H1 and checkbox set to FALSE in I1
        run_ws.update(values=[["PAUSE_SENDING", False]], range_name="H1:I1")
        run_ws.add_validation("I1", ValidationConditionType.boolean, values=[], strict=True)
    else:
        # If Run Log already exists, ensure H1 and I1 exist without overwriting user state if set
        run_ws = existing_ws["Run Log"]
        try:
            h1_val = run_ws.acell("H1").value
            if not h1_val:
                run_ws.update(values=[["PAUSE_SENDING", False]], range_name="H1:I1")
                run_ws.add_validation("I1", ValidationConditionType.boolean, values=[], strict=True)
        except Exception:
            pass

    # 5. Pipeline Tab
    if "Pipeline" not in existing_ws:
        pipe_ws = sh.add_worksheet(title="Pipeline", rows=50, cols=len(PIPELINE_COLUMNS))
        # Build Pipeline rows with formulas referencing Master tab
        master_headers = MASTER_COLUMNS
        status_col = col_to_letter(master_headers.index("Status") + 1)
        deal_col = col_to_letter(master_headers.index("Deal Value") + 1)

        pipeline_rows = [PIPELINE_COLUMNS]
        for idx, status in enumerate(STATUS_VALUES, start=2):
            count_formula = f'=COUNTIF(Master!{status_col}:{status_col}, "{status}")'
            sum_formula = f'=SUMIF(Master!{status_col}:{status_col}, "{status}", Master!{deal_col}:{deal_col})'
            pipeline_rows.append([status, count_formula, sum_formula])

        pipe_ws.update(
            values=pipeline_rows,
            range_name=f"A1:{col_to_letter(len(PIPELINE_COLUMNS))}{len(pipeline_rows)}",
            raw=False,
        )
        pipe_ws.freeze(rows=1)
        pipe_ws.format(f"A1:{col_to_letter(len(PIPELINE_COLUMNS))}1", {"textFormat": {"bold": True}})

    # 6. Stats Tab
    if "Stats" not in existing_ws:
        stats_ws = sh.add_worksheet(title="Stats", rows=100, cols=len(STATS_COLUMNS))
        stats_ws.update(values=[STATS_COLUMNS], range_name=f"A1:{col_to_letter(len(STATS_COLUMNS))}1")
        stats_ws.freeze(rows=1)
        stats_ws.format(f"A1:{col_to_letter(len(STATS_COLUMNS))}1", {"textFormat": {"bold": True}})


@retry_on_429()
def add_leads(
    leads: Sequence[Dict[str, Any]],
    sh: Optional[gspread.Spreadsheet] = None,
) -> Tuple[List[str], int]:
    """Add new leads to Master sheet, skipping duplicates in Master and Suppression.

    Assigns sequential Lead IDs like L-000001 continuing from highest existing ID.
    Returns (added_ids, skipped_count).
    """
    if sh is None:
        sh = connect()

    # Read Suppression set
    suppressed: Set[str] = set()
    try:
        supp_ws = sh.worksheet("Suppression")
        supp_vals = supp_ws.get_all_values()
        if supp_vals and len(supp_vals) > 1:
            headers = [h.strip() for h in supp_vals[0]]
            col_idx = None
            for i, h in enumerate(headers):
                if "email" in h.lower() or "domain" in h.lower():
                    col_idx = i
                    break
            if col_idx is not None:
                for row in supp_vals[1:]:
                    if col_idx < len(row) and row[col_idx].strip():
                        suppressed.add(row[col_idx].strip().lower())
    except Exception:
        pass

    # Read Master tab
    master_ws = sh.worksheet("Master")
    all_master = master_ws.get_all_values()
    if not all_master:
        master_headers = MASTER_COLUMNS
    else:
        master_headers = [h.strip() for h in all_master[0]]

    col_map = {h: idx for idx, h in enumerate(master_headers) if h}
    email_col = col_map.get("Email")
    website_col = col_map.get("Website")
    id_col = col_map.get("Lead ID")

    existing_emails: Set[str] = set()
    existing_domains: Set[str] = set()
    max_id_num = 0

    if len(all_master) > 1:
        for row in all_master[1:]:
            if email_col is not None and email_col < len(row) and row[email_col].strip():
                existing_emails.add(row[email_col].strip().lower())
            if website_col is not None and website_col < len(row) and row[website_col].strip():
                dom = extract_domain(row[website_col])
                if dom:
                    existing_domains.add(dom)
            if id_col is not None and id_col < len(row) and row[id_col].strip():
                m = re.match(r"L-(\d+)", row[id_col].strip(), re.IGNORECASE)
                if m:
                    max_id_num = max(max_id_num, int(m.group(1)))

    added_ids: List[str] = []
    skipped_count = 0
    new_rows: List[List[Any]] = []

    for lead in leads:
        raw_email = (lead.get("Email") or "").strip().lower()
        raw_website = (lead.get("Website") or "").strip()
        website_domain = extract_domain(raw_website)
        email_domain = extract_domain(raw_email)

        # Check suppression
        is_supp = False
        if raw_email and raw_email in suppressed:
            is_supp = True
        if email_domain and email_domain in suppressed:
            is_supp = True
        if website_domain and website_domain in suppressed:
            is_supp = True

        # Check existing master
        is_dup = False
        if raw_email and raw_email in existing_emails:
            is_dup = True
        if website_domain and website_domain in existing_domains:
            is_dup = True

        if is_supp or is_dup:
            skipped_count += 1
            continue

        # Assign Lead ID
        max_id_num += 1
        lead_id = f"L-{max_id_num:06d}"
        added_ids.append(lead_id)

        # Update in-flight sets
        if raw_email:
            existing_emails.add(raw_email)
        if website_domain:
            existing_domains.add(website_domain)

        # Build row matching master_headers
        row = [""] * len(master_headers)
        for h, idx in col_map.items():
            if h == "Lead ID":
                row[idx] = lead_id
            elif h == "Status":
                row[idx] = lead.get("Status", "New")
            elif h == "Follow-ups Sent":
                row[idx] = lead.get("Follow-ups Sent", 0)
            elif h in lead:
                row[idx] = lead[h]
        new_rows.append(row)

    if new_rows:
        master_ws.append_rows(new_rows, value_input_option=ValueInputOption.user_entered)

    return added_ids, skipped_count


@retry_on_429()
def get_leads(
    status: Optional[str] = None,
    sh: Optional[gspread.Spreadsheet] = None,
) -> List[Dict[str, Any]]:
    """Get all leads from Master matching status (or all leads if status is None)."""
    if sh is None:
        sh = connect()
    master_ws = sh.worksheet("Master")
    all_vals = master_ws.get_all_values()
    if not all_vals or len(all_vals) <= 1:
        return []

    headers = [h.strip() for h in all_vals[0]]
    results = []
    for row in all_vals[1:]:
        lead_dict = {
            headers[i]: (row[i] if i < len(row) else "")
            for i in range(len(headers))
        }
        if status is not None:
            lead_status = lead_dict.get("Status", "").strip().lower()
            if lead_status != status.strip().lower():
                continue
        results.append(lead_dict)
    return results


@retry_on_429()
def get_lead(
    lead_id: str,
    sh: Optional[gspread.Spreadsheet] = None,
) -> Optional[Dict[str, Any]]:
    """Get a single lead by Lead ID."""
    leads = get_leads(status=None, sh=sh)
    for lead in leads:
        if lead.get("Lead ID") == lead_id:
            return lead
    return None


@retry_on_429()
def update_lead(
    lead_id: str,
    fields: Dict[str, Any],
    sh: Optional[gspread.Spreadsheet] = None,
) -> bool:
    """Update fields for a lead in Master using batch update."""
    if sh is None:
        sh = connect()
    master_ws = sh.worksheet("Master")
    all_vals = master_ws.get_all_values()
    if not all_vals or len(all_vals) <= 1:
        raise ValueError(f"Lead ID {lead_id} not found in Master")

    headers = [h.strip() for h in all_vals[0]]
    col_map = {h: idx for idx, h in enumerate(headers) if h}
    id_col = col_map.get("Lead ID")
    if id_col is None:
        raise ValueError("Lead ID column not found in Master headers")

    target_row_idx = None
    for row_num, row in enumerate(all_vals[1:], start=2):
        if id_col < len(row) and row[id_col].strip() == lead_id.strip():
            target_row_idx = row_num
            break

    if target_row_idx is None:
        raise ValueError(f"Lead ID {lead_id} not found in Master")

    batch_data = []
    for field_name, value in fields.items():
        if field_name in col_map:
            col_letter = col_to_letter(col_map[field_name] + 1)
            batch_data.append({
                "range": f"{col_letter}{target_row_idx}",
                "values": [[value]],
            })

    if batch_data:
        master_ws.batch_update(batch_data, value_input_option=ValueInputOption.user_entered)
    return True


@retry_on_429()
def create_daily_tab(
    date: Union[str, datetime],
    rows: Sequence[Dict[str, Any]],
    sh: Optional[gspread.Spreadsheet] = None,
) -> gspread.Worksheet:
    """Create daily tab named YYYY-MM-DD or append non-duplicate rows to an existing one.

    Copies identity values from Master. Approve column has dropdown Yes, No, Edit.
    """
    if sh is None:
        sh = connect()

    date_str = date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date).strip()

    existing_ws = {w.title: w for w in sh.worksheets()}
    master_leads = {l.get("Lead ID"): l for l in get_leads(sh=sh) if l.get("Lead ID")}

    if date_str not in existing_ws:
        daily_ws = sh.add_worksheet(title=date_str, rows=max(len(rows) + 50, 100), cols=len(DAILY_COLUMNS))
        daily_ws.update(values=[DAILY_COLUMNS], range_name=f"A1:{col_to_letter(len(DAILY_COLUMNS))}1")
        daily_ws.freeze(rows=1)
        daily_ws.format(f"A1:{col_to_letter(len(DAILY_COLUMNS))}1", {"textFormat": {"bold": True}})

        # Dropdown on Approve column
        approve_idx = DAILY_COLUMNS.index("Approve") + 1
        approve_col = col_to_letter(approve_idx)
        daily_ws.add_validation(
            f"{approve_col}2:{approve_col}",
            ValidationConditionType.one_of_list,
            APPROVE_VALUES,
            showCustomUi=True,
        )
        existing_lead_ids: Set[str] = set()
        headers = DAILY_COLUMNS
        col_map = {h: i for i, h in enumerate(DAILY_COLUMNS)}
    else:
        daily_ws = existing_ws[date_str]
        existing_vals = daily_ws.get_all_values()
        if existing_vals:
            headers = [h.strip() for h in existing_vals[0]]
            col_map = {h: i for i, h in enumerate(headers) if h}
            id_col = col_map.get("Lead ID")
            existing_lead_ids = set()
            if id_col is not None:
                for r in existing_vals[1:]:
                    if id_col < len(r) and r[id_col].strip():
                        existing_lead_ids.add(r[id_col].strip())
        else:
            headers = DAILY_COLUMNS
            col_map = {h: i for i, h in enumerate(DAILY_COLUMNS)}
            existing_lead_ids = set()

    # Append rows that do not already exist on the daily tab
    new_daily_rows: List[List[Any]] = []
    for row_data in rows:
        lead_id = row_data.get("Lead ID")
        if not lead_id or lead_id in existing_lead_ids:
            continue

        master_lead = master_leads.get(lead_id, {})
        new_row = [""] * len(headers)
        for h, idx in col_map.items():
            if h == "Lead ID":
                new_row[idx] = lead_id
            elif h in ("Business Name", "Contact Person", "Email", "City", "Score"):
                new_row[idx] = master_lead.get(h, row_data.get(h, ""))
            elif h == "Hook":
                new_row[idx] = row_data.get("Hook", master_lead.get("Hook", ""))
            elif h == "Email Type":
                new_row[idx] = row_data.get("Email Type", "First")
            elif h == "Subject":
                new_row[idx] = row_data.get("Subject", "")
            elif h == "Draft":
                new_row[idx] = row_data.get("Draft", "")
            elif h == "Approve":
                new_row[idx] = ""  # Starts blank
            elif h == "Send Result":
                new_row[idx] = row_data.get("Send Result", "")
            elif h in row_data:
                new_row[idx] = row_data[h]

        new_daily_rows.append(new_row)
        existing_lead_ids.add(lead_id)

    if new_daily_rows:
        daily_ws.append_rows(new_daily_rows, value_input_option=ValueInputOption.user_entered)

    return daily_ws


@retry_on_429()
def read_approvals(
    date: Union[str, datetime],
    sh: Optional[gspread.Spreadsheet] = None,
) -> List[Dict[str, Any]]:
    """Return rows from the daily tab where Approve is Yes."""
    if sh is None:
        sh = connect()

    date_str = date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date).strip()
    try:
        daily_ws = sh.worksheet(date_str)
    except WorksheetNotFound:
        return []

    all_vals = daily_ws.get_all_values()
    if not all_vals or len(all_vals) <= 1:
        return []

    headers = [h.strip() for h in all_vals[0]]
    approve_col = None
    for i, h in enumerate(headers):
        if h.lower() == "approve":
            approve_col = i
            break

    if approve_col is None:
        return []

    approved = []
    for row in all_vals[1:]:
        if approve_col < len(row) and row[approve_col].strip().lower() == "yes":
            row_dict = {
                headers[i]: (row[i] if i < len(row) else "")
                for i in range(len(headers))
            }
            approved.append(row_dict)
    return approved


@retry_on_429()
def log_message(
    message_id: str,
    lead_id: str,
    thread_id: str,
    direction: str,
    subject: str,
    snippet: str,
    label: str = "",
    needs_reply: str = "N",
    date_time: Optional[str] = None,
    sh: Optional[gspread.Spreadsheet] = None,
) -> None:
    """Log an email message into the Conversations tab."""
    if sh is None:
        sh = connect()
    conv_ws = sh.worksheet("Conversations")
    if not date_time:
        date_time = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    all_vals = conv_ws.get_all_values()
    headers = [h.strip() for h in all_vals[0]] if all_vals else CONVERSATIONS_COLUMNS
    col_map = {h: i for i, h in enumerate(headers) if h}

    payload = {
        "Message ID": message_id,
        "Lead ID": lead_id,
        "Thread ID": thread_id,
        "Direction": direction,
        "Date Time": date_time,
        "Subject": subject,
        "Snippet": snippet,
        "Label": label,
        "Needs Reply": needs_reply,
    }

    row = [""] * len(headers)
    for k, v in payload.items():
        if k in col_map:
            row[col_map[k]] = v

    conv_ws.append_rows([row], value_input_option=ValueInputOption.user_entered)


@retry_on_429()
def log_run(
    stage: str,
    result: str,
    count: int,
    error: str = "",
    sh: Optional[gspread.Spreadsheet] = None,
) -> None:
    """Log pipeline run status into the Run Log tab."""
    if sh is None:
        sh = connect()
    run_ws = sh.worksheet("Run Log")
    timestamp = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    all_vals = run_ws.get_all_values()
    headers = [h.strip() for h in all_vals[0]] if all_vals else RUN_LOG_COLUMNS
    col_map = {h: i for i, h in enumerate(headers) if h}

    payload = {
        "Timestamp": timestamp,
        "Stage": stage,
        "Result": result,
        "Count": count,
        "Error": error,
    }

    row = [""] * len(headers)
    for k, v in payload.items():
        if k in col_map:
            row[col_map[k]] = v

    run_ws.append_rows([row], value_input_option=ValueInputOption.user_entered)


@retry_on_429()
def add_suppression(
    email_or_domain: str,
    reason: str,
    sh: Optional[gspread.Spreadsheet] = None,
) -> None:
    """Add an email or domain to the Suppression tab."""
    if sh is None:
        sh = connect()
    supp_ws = sh.worksheet("Suppression")
    date_added = datetime.now(IST).strftime("%Y-%m-%d")

    all_vals = supp_ws.get_all_values()
    headers = [h.strip() for h in all_vals[0]] if all_vals else SUPPRESSION_COLUMNS
    col_map = {h: i for i, h in enumerate(headers) if h}

    payload = {
        "Email or Domain": email_or_domain.strip().lower(),
        "Reason": reason,
        "Date Added": date_added,
    }

    row = [""] * len(headers)
    for k, v in payload.items():
        if k in col_map:
            row[col_map[k]] = v

    supp_ws.append_rows([row], value_input_option=ValueInputOption.user_entered)


@retry_on_429()
def is_suppressed(
    email: str,
    sh: Optional[gspread.Spreadsheet] = None,
) -> bool:
    """Check if an email or its domain is on the Suppression list."""
    if sh is None:
        sh = connect()
    try:
        supp_ws = sh.worksheet("Suppression")
    except WorksheetNotFound:
        return False

    all_vals = supp_ws.get_all_values()
    if not all_vals or len(all_vals) <= 1:
        return False

    headers = [h.strip() for h in all_vals[0]]
    col_idx = None
    for i, h in enumerate(headers):
        if "email" in h.lower() or "domain" in h.lower():
            col_idx = i
            break

    if col_idx is None:
        return False

    email_clean = email.strip().lower()
    domain_clean = extract_domain(email_clean)

    for row in all_vals[1:]:
        if col_idx < len(row):
            entry = row[col_idx].strip().lower()
            if entry and (entry == email_clean or (domain_clean and entry == domain_clean)):
                return True
    return False


@retry_on_429()
def is_paused(sh: Optional[gspread.Spreadsheet] = None) -> bool:
    """Check if sending is paused via checkbox in Run Log!I1."""
    if sh is None:
        sh = connect()
    try:
        run_ws = sh.worksheet("Run Log")
    except WorksheetNotFound:
        return False

    val = run_ws.acell("I1").value
    if isinstance(val, bool):
        return val
    return str(val).strip().upper() in ("TRUE", "1", "YES")
