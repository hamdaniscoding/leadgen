"""Demonstration script for sheets layer with 20 fake leads on example.com."""

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List

import yaml
from dotenv import load_dotenv

from src.sheets import (
    add_leads,
    connect,
    create_daily_tab,
    ensure_tabs,
    get_leads,
)

IST = timezone(timedelta(hours=5, minutes=30))
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_cities() -> List[str]:
    """Load target cities from config.yaml with fallback to NCR cities."""
    config_file = PROJECT_ROOT / "config.yaml"
    if config_file.exists():
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            cities = cfg.get("cities")
            if cities and isinstance(cities, list):
                return [str(c) for c in cities]
        except Exception:
            pass
    return ["Delhi", "Noida", "Gurugram", "Ghaziabad", "Faridabad"]


def run_demo() -> None:
    """Run demonstration workflow."""
    load_dotenv()
    print("Connecting to Google Spreadsheet...")
    sh = connect()

    print("Ensuring tabs exist (Master, Conversations, Suppression, Run Log, Pipeline, Stats)...")
    ensure_tabs(sh=sh)

    cities = get_cities()
    today_str = datetime.now(IST).strftime("%Y-%m-%d")

    # Build 20 fake leads strictly using example.com domains
    rng = random.Random(101)
    fake_leads = []
    for i in range(1, 21):
        city = cities[(i - 1) % len(cities)]
        score = rng.randint(45, 95)
        fake_leads.append({
            "Business Name": f"Demo Clinic {i}",
            "Contact Person": f"Doctor {i}",
            "Role": "Medical Director",
            "Niche": "Healthcare",
            "City": city,
            "Website": f"https://clinic{i}.example.com",
            "Email": f"demo{i}@example.com",
            "Email Check": "valid",
            "Phone": f"+91-98765{i:05d}",
            "Score": score,
            "Key Signals": f"Clinic in {city}, actively taking patients",
            "Hook": f"Noticed your clinic's expansion in {city}",
        })

    print(f"Adding {len(fake_leads)} fake leads to Master...")
    added_ids, skipped = add_leads(fake_leads, sh=sh)
    print(f"Master update complete: {len(added_ids)} leads added, {skipped} leads skipped.")

    # Fetch leads to select top 10 highest-score leads
    all_leads = get_leads(sh=sh)

    def parse_score(val):
        try:
            return float(val)
        except (ValueError, TypeError):
            return 0.0

    # Ensure we only pick safe demo leads from example.com
    example_leads = [
        l for l in all_leads
        if "example.com" in l.get("Email", "").lower() or "example.com" in l.get("Website", "").lower()
    ]
    example_leads.sort(key=lambda l: parse_score(l.get("Score", 0)), reverse=True)
    top_10 = example_leads[:10]

    daily_rows = []
    for lead in top_10:
        lead_id = lead.get("Lead ID")
        b_name = lead.get("Business Name", "Practice")
        c_person = lead.get("Contact Person", "Doctor")
        city = lead.get("City", "your area")

        daily_rows.append({
            "Lead ID": lead_id,
            "Hook": lead.get("Hook", f"Saw your clinic in {city}"),
            "Email Type": "First",
            "Subject": f"Quick question for {b_name}",
            "Draft": f"Hi {c_person}, saw your practice in {city} and had a quick idea for your patient flow.",
            "Approve": "",
            "Send Result": "",
        })

    print(f"Creating / updating daily tab '{today_str}' with top 10 leads...")
    create_daily_tab(today_str, daily_rows, sh=sh)
    print(f"Daily tab '{today_str}' ready with {len(daily_rows)} rows.")
    print("Sheets demo completed successfully.")


if __name__ == "__main__":
    run_demo()
