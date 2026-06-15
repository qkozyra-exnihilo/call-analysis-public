# Call Analysis Report

Turn any calling-tool CSV export into a polished, interactive HTML report on your
SDR team's call performance — connection rates, trends, per-rep tables, best hours
to dial, outcome mix. Self-contained single file (Chart.js via CDN, no server, no
build step). Open it in any browser, share it as one `.html`.

It's a **Claude Code skill**: hand Claude your raw export and it auto-detects the
columns, normalizes them, optionally uses the Claude API to classify call
transcripts into outcomes, and renders the report. Works with Aircall, JustCall,
Dialpad, RingCentral, Talkdesk, Twilio, Attio, or any custom CRM export.

![what you get: KPIs, 12-week trend per rep, per-rep tables, outcome mix, activity-by-hour heatmap]

## What's in the report
- Team highlights with week-over-week movers and coaching flags
- KPI cards (last 7 days, WoW deltas)
- 12-week trend chart, line per rep
- Per-rep tables (last 7 days + rolling window) across 6 outcome rates
- Outcome mix per rep + weekly volume by outcome
- Activity by hour and day of week
- Filters: date range, metric, reps, destination country

## Quick start
```bash
git clone <this repo>
cd call-analysis-public
python3 make_demo_csv.py                              # synthetic sample data
python3 report_from_csv.py demo_calls.csv -o demo_report.html
open demo_report.html
```

To use it on your own data, see **[SETUP.md](SETUP.md)** — install it as a Claude
Code skill and let Claude do the column mapping and classification for you, or run
the scripts directly.

## Files
| File | Purpose |
|---|---|
| `SKILL.md` | Skill instructions Claude follows (detect → normalize → classify → render) |
| `report_from_csv.py` | The renderer — canonical CSV in, HTML out (stdlib only) |
| `classify_outcomes.py` | Optional AI outcome classifier (Claude API) |
| `make_demo_csv.py` | Generates synthetic demo data |

## Privacy
Everything runs locally. The renderer makes **no** network calls. The only optional
network call is the Claude API in `classify_outcomes.py`, and only if you choose to
classify transcripts (it sends call text to Anthropic for labeling). No data in this
repo is real — the demo CSV is fully synthetic.

---
Built with [Claude Code](https://claude.com/claude-code).
