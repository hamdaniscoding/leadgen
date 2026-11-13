# Lead Generation and Cold Mail Pipeline: Design Spec

## Overview

The pipeline finds up to 50 new NCR leads a day in one niche, emails them, follows up automatically, and logs every reply in Google Sheets, all on free tiers.

- **Volume:** 50 new leads a day, ramped over four weeks. With follow-ups, that is up to about 150 sends a day at full speed.
- **Region:** Delhi, Noida, Gurugram, Ghaziabad, Faridabad.
- **Niche, offer, target client:** set later in `config.yaml`, so no code is niche-specific.
- **Cost:** 0 rupees (Google Sheets, Gmail API, Gemini free tier, GitHub Actions, OpenStreetMap). The only optional spend is a domain for sending.

Design principles:

1. **One source of truth.** The Master tab, keyed by Lead ID, holds every lead's current state.
2. **Safe to re-run.** Every step checks state first, so a repeated run never double-sends.
3. **Human first, automatic later.** Dry-run, then manual approval, then auto-send once drafts are trusted.
4. **Stop on signal.** A reply, bounce or unsubscribe ends that lead's sequence immediately.
5. **Config over code.** Niche, cities, templates, caps and delays live in one config file.

## Architecture (text version)

Data flows in one direction through stages, and every stage reads and writes the Google Sheet:

sourcing -> enrich -> score -> draft (Gemini) -> daily tab and approval -> send (Gmail) -> replies check (Gmail) -> label (Gemini) -> follow-ups -> stats

State lives only in the Sheet. The scheduler (GitHub Actions, or a laptop scheduler) just calls `run_daily.py` with a stage name.

## Project structure

The code is one Python package with a module per stage, a config file and a scheduled workflow. There is no local database: GitHub Actions wipes its runner after every run, so all state lives in the Google Sheet.

```text
leadgen/
├── config.yaml              niche, cities, keywords, offer, send caps, delays, follow-up days
├── .env                     local API keys (never committed)
├── credentials/             service-account JSON, Gmail OAuth token (never committed)
├── templates/
│   ├── first_email.md       prompt + fallback text for the first email
│   ├── followup_1.md        day-3 nudge
│   └── followup_2.md        day-7 close-the-loop
├── src/
│   ├── run_daily.py         single entry point; runs the stages below in order
│   ├── config.py            loads config.yaml and environment variables
│   ├── sheets.py            all Sheet reads and writes (batched), Lead ID sync
│   ├── sourcing.py          OpenStreetMap, directory CSVs, optional Places top-up
│   ├── enrich.py            website fetch, email and phone extraction, MX check
│   ├── scoring.py           rule-based score 0-100 and the send threshold
│   ├── llm.py               Gemini calls: summary, hook, draft, reply label
│   ├── mailer.py            build, approve-check, send, thread ID capture
│   ├── replies.py           read Gmail threads, log messages, detect bounces/unsubscribes
│   ├── followups.py         decide who is due today and build the queue
│   ├── stats.py             refresh the Stats tab
│   └── safety.py            caps, quiet hours, suppression list, dedupe
├── tests/                   unit tests with fake leads and a fake Gmail client
└── .github/workflows/
    └── daily.yml            cron schedule; secrets come from GitHub encrypted secrets
```

## Google Sheet structure

One spreadsheet holds seven kinds of tab, all joined by Lead ID, and the Master tab is the only place a lead's status is stored.

| Tab | Purpose | Written by |
| --- | --- | --- |
| Master | Every lead ever found, with current status | Script, you |
| Daily (one per date, e.g. 2026-11-12) | Today's queue: new leads plus due follow-ups, with drafts and an Approve column | Script; you set Approve |
| Conversations | One row per email sent or received | Script |
| Pipeline | CRM view: Master grouped by status, with counts and values | Formulas |
| Stats | Monthly and per-niche, per-city, per-template numbers | Formulas |
| Suppression | Emails and domains never to contact again | Script, you |
| Run Log | One row per stage per run, with counts and errors. Also holds the `PAUSE_SENDING` cell | Script |

**Master columns**

| Group | Columns |
| --- | --- |
| Identity | Lead ID (L-000123), Business Name, Contact Person, Role, Niche, City |
| Contact | Website, Email, Email Check (found on site, MX valid, unverified), Phone, Social Link, Address |
| Research | Source (OSM, directory, Places, manual), Date Found, Score, Key Signals, Hook |
| Outreach | Status, Date First Sent, Last Contacted, Follow-ups Sent (0 to 2), Next Action Date, Template Used, Gmail Thread ID |
| Outcome | Replied (Y/N), Reply Label, Meeting Date, Converted (Y/N), Deal Value (rupees), Notes |

**Daily tab columns**

| Column | Meaning |
| --- | --- |
| Lead ID, Business Name, Contact Person, Email, City, Score | Pulled from Master by lookup, so fixes are made in Master |
| Hook | The one personalised detail the email is built on |
| Email Type | First, Follow-up 1 or Follow-up 2 |
| Subject, Draft | Generated text you can edit before approving |
| Approve | Dropdown: Yes, No, Edit. Only Yes rows send |
| Send Result | Sent, Skipped, Failed, with the time |

**Conversations columns:** Message ID, Lead ID, Thread ID, Direction (Out or In), Date and Time, Subject, Snippet (first 300 characters), Label (Interested, Question, Not interested, Out of office, Unsubscribe, Bounce, Other), Needs Reply (Y/N).

**Stats rows per month:** leads found, qualified (above score threshold), approached, emails sent, replies, positive replies, meetings, converted, unsubscribes, bounces, plus reply rate, positive-reply rate, bounce rate and conversion rate. A second block repeats these by city and by template.

## Lead lifecycle (statuses)

Active path: New -> Approved -> Sent -> Followed Up 1 -> Followed Up 2 -> Replied -> Meeting Booked -> Converted

Closing statuses: No Response (day 14 with no reply), Not Interested, Bounced, Unsubscribed

Rules:
- A reply, bounce or unsubscribe at any point stops all follow-ups for that lead immediately.
- Bounces and unsubscribes are added to the Suppression tab and are never contacted again.
- Follow-up 1 is due 3 days after the first email, follow-up 2 on day 7, and the lead closes as No Response on day 14.

## Daily run (IST)

Each day runs six steps, and the only human step is a ten-minute review of the daily tab before sending starts.

1. **07:30, replies first.** Read Gmail threads since the last run, log each message to Conversations, and label replies with Gemini. Update Master (Replied, Bounced, Unsubscribed), add bounces and opt-outs to Suppression, and cancel pending follow-ups for those leads.
2. **08:00, source and enrich.** Pull raw leads (about three times the daily cap, since many are filtered out), drop duplicates and suppressed contacts, fetch each website, extract email and phone, check MX records, and score. Keep leads above the threshold, up to today's cap.
3. **08:30, build today's tab.** Add the new leads plus follow-ups due today. Gemini writes each draft and the tab is created with Approve blank.
4. **By 10:00, you review.** Edit drafts, set Approve to Yes or No. After week two, high-score leads with a clean email check can be auto-approved.
5. **10:00 to 17:00, hourly send slices.** Each run sends the next 10 to 20 approved rows with random 20 to 60 second gaps, then writes Thread ID, Sent time, Last Contacted and Next Action Date. It stops at the daily cap or outside quiet hours.
6. **18:00, close out.** Second reply check, Stats refresh, and a Run Log summary. Any failed stage is flagged at the top of the daily tab.

## Module specs

Each module does one job, takes rows in and gives rows out, and can be tested alone with fake data.

| Module | Takes | Gives | Key logic |
| --- | --- | --- | --- |
| `sourcing.py` | Niche keywords and cities from config | Raw leads: name, address, website, phone if known, source | Query OpenStreetMap per city and category tag, read directory CSVs from a `data/` folder, optional Places top-up with a hard daily cap. Dedupe by website domain and by normalised name plus city. |
| `enrich.py` | A raw lead | Email, Email Check, Phone, page text | Fetch the homepage and the contact or about page with timeouts, respecting robots.txt. Extract emails, drop no-reply and generic junk, check MX records. Leads with no usable email stay in Master as phone-only. |
| `scoring.py` | An enriched lead | Score 0-100, Key Signals | Weighted rules from config: email found, weak or missing website, active reviews or social presence, target city, niche match. Starting weights are tuned from reply data after the first 100 sends. |
| `llm.py` | Page text or a reply | Summary, Hook, Draft, Reply Label | Gemini Flash-Lite with JSON output, requests batched, exponential backoff on rate limits. If quota runs out, fall back to the plain template and flag it. |
| `mailer.py` | Approved rows | Sent email, Thread ID | Gmail API, plain text, sender name and opt-out line in every email. Re-checks status and Suppression right before each send and writes the result to the Sheet immediately after. |
| `replies.py` | Open Thread IDs | Conversations rows, Master updates | Read each open thread, log new messages, detect bounces and auto-replies, flag opt-out wording, and label real replies through `llm.py`. |
| `followups.py` | Master | Follow-up queue | Due by the day rules above. Skips anyone Replied, Bounced, Unsubscribed, Converted or closed. |
| `sheets.py` | All stages | Batched Sheet reads and writes | Uses batch updates, looks up by Lead ID, retries on rate-limit errors, and creates each daily tab from a template. |
| `stats.py` | Master, Conversations | Stats tab | Formulas live in the Sheet. The script only checks them and adds the monthly rollup row. |
| `safety.py` | Any send | Allow or deny | Enforces the daily cap by ramp week, quiet hours, Suppression, and at most one email per business domain per week. |

## Safeguards

Sending stays safe through a send-cap ramp, a hard stop on any negative signal, and a few compliance basics.

| Week | New leads a day | Max total sends a day (with follow-ups) |
| --- | --- | --- |
| 1 | 10 | 20 |
| 2 | 20 | 50 |
| 3 | 35 | 100 |
| 4 onward | 50 | 150 |

These caps sit well under Gmail's 500-a-day limit for free accounts. If the bounce rate passes 3% over the last 50 sends, or anyone marks an email as spam, the script pauses sending and flags it.

**Deliverability**

- Send from a dedicated address, not your personal or college account. A custom domain is the one optional cost, and the biggest gain.
- Plain text only: no images, no tracking pixels, no link shorteners, at most one link. Skip open tracking, since it is unreliable and hurts delivery. Replies are the signal.
- Use your real name, state who you are and what you offer in the first two lines, and keep emails under 120 words.
- Check MX records before sending, and keep one email per business domain per week.

**Compliance**

- Business contacts only, and only public business information.
- Every email names the sender and carries a one-line opt-out. Opt-outs and bounces go to Suppression at once, and Suppression is checked right before every send.
- Respect robots.txt and site terms. Do not scrape LinkedIn, JustDial or Google Maps pages; use APIs, open data and each business's own site.
- India's DPDP Act applies to personal data, so store the minimum and delete a lead's record on request.

**Failure handling**

- Each stage logs to Run Log and fails alone: the reply check still runs if sourcing breaks.
- Status is checked before each send and written right after, so a retry never double-sends.
- Sheet writes are batched, and Gemini rate limits fall back to template text.
- GitHub Actions can start a scheduled run late, so jobs use time windows, not exact minutes.
- A single `PAUSE_SENDING` cell in Run Log stops every send until it is cleared.

## Free-tier budget

Every service fits its free tier at full volume except GitHub Actions minutes on a private repo, which need checking. Figures marked estimate are rough; limits change often, so re-check before launch.

| Service | Used for | Free allowance | Expected use | Watch out for |
| --- | --- | --- | --- | --- |
| Google Sheets API | All data, CRM, stats | Free, with per-minute request quotas | A few dozen batched calls a day (estimate) | Batch every write |
| Gmail (free account) | Sending, reading replies | 500 recipients a day | Up to 150 a day at full ramp | The cap counts recipients, not messages |
| Gemini API | Summaries, hooks, drafts, reply labels | Free tier for Flash and Flash-Lite models, rate-limited | About 200 to 400 calls a day (estimate) | Free-tier content may be used to improve Google products; check AI Studio for current per-model limits |
| OpenStreetMap Overpass | Lead sourcing | Free, fair-use | A few queries per city a day | Coverage of small Indian businesses is uneven; cache results |
| Google Places API | Optional top-up | Free monthly caps per SKU, billing account required; the tier returning phone and website listed 1,000 free calls a month | 30 a day at most | Set a budget alert and a quota, or skip it |
| GitHub Actions | Scheduler | Free minutes; private-repo allowance is limited | About 80 to 90 minutes a day, roughly 2,500 a month (estimate) | If short, make the repo public (secrets stay encrypted, data stays in the private Sheet) or run send slices from a laptop scheduler |
| Antigravity | Building the code | Free tier with weekly rate limits | Build phase only | Give it small, scoped tasks |
| Sending domain | Deliverability | Not free | Optional, later | The only likely real cost |

## Build plan

The build runs in eight phases, each ending in a check you can see in the Sheet.

### Phase 1: Accounts and keys
Create a new Gmail for outreach; Google Cloud project with the Sheets and Gmail APIs; a service account JSON key saved as `credentials/service_account.json`; a Google Sheet named `Lead Pipeline` shared with the service account as Editor; an OAuth Desktop client saved as `credentials/gmail_client.json` (publishing status: In production); a free Gemini API key in `.env`; Python 3.11+, Git, a private GitHub repo, Antigravity.
**Done when:** a ten-line script writes "hello" into the Sheet.

### Phase 2: Sheets layer
Build `sheets.py`: create the tabs and headers, add leads without duplicates, and generate a daily tab with an Approve dropdown, all with 20 fake leads.
**Done when:** the fake leads appear in Master, today's tab shows the dropdown, and running it twice adds nothing new.

### Phase 3: Sourcing, enrichment, scoring
Pick one city and one category for the test. Build `sourcing.py`, `enrich.py` and `scoring.py`.
**Done when:** 100 raw leads give at least 30 with a valid email, and the top 20 by score look right when checked by hand.

### Phase 4: Gemini drafting
Write the three templates and the prompts for hooks, drafts and reply labels in `llm.py`.
**Done when:** at least 8 of 10 drafts are ones you would send, and the reply labeller gets at least 8 of 10 sample replies right.

### Phase 5: Sending
Start in dry-run (drafts are written to the Sheet, nothing sends). Then send live to your own two addresses, then to 5 real leads approved by hand.
**Done when:** Sent time and Thread ID appear in Master, and test emails reach the inbox, not spam.

### Phase 6: Replies and follow-ups
Build `replies.py` and `followups.py`. Reply to your own test email from a second account, and set dates back to test follow-up timing.
**Done when:** the reply appears in Conversations with a label, Master shows Replied, that lead's follow-up disappears, and a silent lead gets follow-up 1 on its due date.

### Phase 7: Automate
Add the GitHub Actions workflow and store the service account JSON, Gmail token and Gemini key as encrypted secrets. Run it once by hand, then switch on the schedule at 10 new leads a day.
**Done when:** two scheduled days run with no manual help, and Run Log shows every stage.

### Phase 8: Stats and tuning
After 100 sends, compare reply rates by template and city, and adjust scoring weights and wording. After about 150 to 200 logged outcomes, consider a small prediction model.

### Working in Antigravity
- Keep this file as `SPEC.md` in the repo root so every session starts from the same context.
- Give one module per prompt and end each prompt with that phase's "done when" check.
- Never paste keys into prompts. Keys live in `.env`, which is in `.gitignore`.

## Open decisions

- [ ] Niche, one-sentence offer, target client, and which cities come first
- [ ] Orchestration: Python with GitHub Actions or n8n on a laptop
- [ ] Sending address: a fresh Gmail now, and a custom domain later or not at all
- [ ] Repo visibility: private (limited free Actions minutes) or public
- [ ] Approval: hand-approve every draft for the first two weeks (recommended) or auto-approve sooner
- [ ] Leads with a phone number but no email: skip them, or export to a separate list for manual calling
