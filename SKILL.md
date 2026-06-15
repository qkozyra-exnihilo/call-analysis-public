---
name: call-analysis-report
description: Generate an interactive HTML sales-call analysis report from ANY calling tool's CSV export (Aircall, JustCall, Dialpad, RingCentral, Talkdesk, Twilio, Allo, Attio, custom CRM, etc.). Auto-detects column mappings + outcome vocabulary, normalizes to a canonical schema, optionally classifies raw transcripts into outcomes via the Claude API, then renders a self-contained report (KPIs, 12-week trend, per-rep tables, hour/day activity, outcome mix). Triggers when a user provides a calling-tool CSV and wants this kind of report.
---

# Call analysis report — works with any calling-tool CSV

Produces a single-page interactive HTML report (Chart.js via CDN, no build step,
no server) from a calling / dialer / CRM CSV. It is **tool-agnostic**: it works by
normalizing any input CSV into one canonical schema, then running a fixed renderer
(`report_from_csv.py`) on the normalized file.

## When to use

A user provides a CSV from a calling / dialer / CRM tool and wants a sales-call
analysis report. Sections produced:

1. Team highlights (auto-generated week-over-week insights)
2. Filter bar — range / metric / reps / locations (sticky)
3. KPI cards (last 7 days, with WoW deltas)
4. Per-rep highlights
5. 12-week trend chart (line per rep + team line)
6. Last 7 days per-rep table
7. Range summary table
8. Outcome mix per rep (stacked bar)
9. Weekly volume by outcome
10. Activity by hour & day of week

## How the skill works

| File | Purpose |
|---|---|
| `SKILL.md` (this file) | Instructions for Claude: detect, normalize, decide |
| `report_from_csv.py` | Fixed renderer — consumes a canonical CSV, emits HTML (stdlib only) |
| `classify_outcomes.py` | Optional — classifies call transcripts into outcomes via the Claude API |
| `make_demo_csv.py` | Generates a synthetic demo CSV (100% fake data) for testing |

Claude does the smart part (column detection, deciding whether to classify); the
Python scripts are the deterministic parts (data crunching, rendering).

Two analytical modes depending on what the CSV contains:

- **Mode A — outcomes already in the CSV.** Map columns, normalize, render.
- **Mode B — only raw transcripts, no usable outcome column.** Run
  `classify_outcomes.py` first to label every call via the Claude API, then render.
  Needs `ANTHROPIC_API_KEY`.

## Canonical schema

The renderer expects these columns. Normalize any input to this shape:

| Column | Meaning | Required |
|---|---|---|
| `User Email` | Rep identifier (email preferred; any unique handle works) | yes |
| `Created at` | ISO 8601 timestamp (`2026-06-12T15:04:00Z`) | yes |
| `To number` | E.164 phone number (`+33...`) of the other party | recommended (drives country filter) |
| `Call Outcome` | One of the canonical outcome values below | recommended |
| `Duration` | Free text like `1m 23s`, `45s`, `2h 15m` | optional (drives talk-min) |

Canonical outcome vocabulary (used by all downstream logic):
`Connected`, `Conversation`, `Converted`, `Voicemail`, `No answer`, `Screened`,
`Wrong number`, or blank (no outcome logged). Unknown values are kept in the
dataset but won't surface in the rate columns — best-effort mapping is preferred.

## Steps for Claude when invoked

### Step 1 — Locate the CSV
If the user message includes a path, use it. Otherwise ask once. (No CSV to test
with? Run `python3 make_demo_csv.py` and use `demo_calls.csv`.)

### Step 2 — Inspect the file
```bash
head -6 "<path>"
```
Identify columns mapping to the canonical schema. Common mappings:

| Tool | Rep | Timestamp | Phone | Outcome | Duration |
|---|---|---|---|---|---|
| **Aircall** | `User Name` | `Started at` | `Number` | `Status` / `Disposition` | `Duration (in seconds)` |
| **JustCall** | `Agent Email` | `Start Time` | `Contact Number` | `Disposition Code` | `Duration` |
| **Dialpad** | `Owner` | `Start Date` | `External Number` | `Result` | `Talk Time` |
| **RingCentral** | `User` | `Start Time` | `To` | `Result` | `Duration` |
| **Talkdesk** | `Agent` | `Start time` | `Customer phone` | `Disposition` | `Talk time` |
| **Twilio** | `From` / `User` | `start_time` | `to` | (custom) | `duration` |
| **Attio (Calls Raw)** | `User Email` | `Created at` | `To number` | `Call Outcome` | `Duration` |

If unclear:
```bash
python3 -c "import csv,sys; r=csv.DictReader(open(sys.argv[1])); print(r.fieldnames); print(next(r))" "<path>"
```

### Step 3 — Inspect outcome values
```bash
python3 -c "
import csv; from collections import Counter
c = Counter(row['<OUTCOME_COL>'] for row in csv.DictReader(open('<path>')))
[print(f'  {k!r:40} {n}') for k, n in c.most_common(20)]
" "<path>"
```
Map non-canonical values: `Answered`/`Picked up` → `Connected`; `Missed`/`Rang out`
→ `No answer`; `VM` → `Voicemail`; `Bad number` → `Wrong number`; `Gatekeeper` →
`Screened`; `Won`/`Qualified` → `Converted`; anything else → blank.

### Step 3b — (optional) Classify outcomes from transcripts
Run **only when** the CSV lacks a usable outcome column but has a transcript column.
```bash
python3 classify_outcomes.py "<input.csv>" \
    --context "We sell <product> to <buyer>; a real call covers <their pain/topic>." \
    --transcript-col "<transcript col>" \
    --duration-col "<duration col>" \
    --outcome-col "Call Outcome" \
    -o "<input>.classified.csv"
```
`--context` is optional but strongly recommended — it tells the model what a
"substantive" call looks like for this business. Other flags: `--only-empty`
(classify only blank rows), `--max-rows N` (cost-capped testing), `--concurrency 8`,
`--model claude-haiku-4-5-20251001` (cheaper/faster). Requires `ANTHROPIC_API_KEY`.
Then continue with the **classified** CSV.

### Step 4 — Normalize
Write a small Python transform emitting the canonical columns:
```python
import csv, sys
src, dst = sys.argv[1], sys.argv[2]
OUTCOME_MAP = {"Answered": "Connected", "Missed": "No answer"}  # extend per Step 3
with open(src) as fin, open(dst, "w", newline="") as fout:
    r = csv.DictReader(fin)
    w = csv.DictWriter(fout, fieldnames=["User Email","Created at","To number","Call Outcome","Duration"])
    w.writeheader()
    for row in r:
        w.writerow({
            "User Email":   row.get("<rep col>", ""),
            "Created at":   row.get("<ts col>", ""),
            "To number":    row.get("<phone col>", ""),
            "Call Outcome": OUTCOME_MAP.get(row.get("<outcome col>",""), row.get("<outcome col>","")),
            "Duration":     row.get("<duration col>", ""),
        })
```
If duration is **seconds**: `f"{s//3600}h {s%3600//60}m {s%60}s"`. If timestamps
aren't ISO 8601: `datetime.strptime(...).isoformat() + "Z"`. If phones aren't E.164,
best-effort prepend the country code or accept "Unknown" in the location filter.

### Step 5 — Render
```bash
python3 report_from_csv.py <normalized.csv> -o <output.html>
```
Flags: `--exclude a@x.com b@x.com` (drop reps), `--min-calls 50` (inclusion
threshold, default 20).

### Step 6 — Open / report back
`open <output.html>` (macOS) or print the path. Then state concisely: records
loaded, reps included/excluded, output path, any data-quality notes (e.g. "duration
was in seconds, converted"; "no phone column — location filter shows Unknown").

## Notes & limitations
- **No inbound/outbound direction handling** — both are counted. Drop inbound rows
  during normalization if you only want outbound.
- **Country** derives from the `To number` E.164 prefix; non-E.164 → "Unknown".
- **All times convert to Europe/Paris** for the hour/day charts and week boundary.
  Edit `PARIS_TZ` in `report_from_csv.py` to change.
- **Reps with < 20 calls excluded** by default (`--min-calls`).

## Requirements
- Python 3.9+ (stdlib only — no pip install)
- `ANTHROPIC_API_KEY` — **only** if running `classify_outcomes.py`

See `SETUP.md` for installation.
