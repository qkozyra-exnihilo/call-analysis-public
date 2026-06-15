# Setup

This is a **Claude Code skill**. It turns any calling-tool CSV into an interactive
HTML sales-call report. Two ways to use it.

## Option A — install as a Claude Code skill (recommended)

1. Clone or download this repo.
2. Copy the folder into your Claude skills directory:
   ```bash
   cp -r call-analysis-public ~/.claude/skills/call-analysis-report
   ```
3. In Claude Code, just say: *"Here's my call export, build me the report"* and
   attach/point to your CSV. Claude reads `SKILL.md` and drives the rest
   (column detection, normalization, optional AI classification, rendering).

## Option B — run the scripts directly (no Claude needed for Mode A)

If your CSV already has an outcome column, you don't need any AI:

```bash
# 1. Normalize your export to the canonical columns (see SKILL.md Step 4), then:
python3 report_from_csv.py your_normalized_calls.csv -o report.html
open report.html
```

### Try it right now with fake data
```bash
python3 make_demo_csv.py                       # writes demo_calls.csv (100% synthetic)
python3 report_from_csv.py demo_calls.csv -o demo_report.html
open demo_report.html
```

## Optional — AI outcome classification (Mode B)

If your CSV has call transcripts but no clean outcome column, label them with the
Claude API:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
python3 classify_outcomes.py your_calls.csv \
    --context "We sell payroll software to HR leaders; a real call covers their current payroll pain." \
    --transcript-col "Transcript" \
    -o your_calls.classified.csv
# then render the classified file with report_from_csv.py
```

Get an API key at https://console.anthropic.com. Cost reference: ~$1 per 1,000 calls
with `--model claude-haiku-4-5-20251001`, ~$11 with the default Sonnet model. Use
`--max-rows 50` first to sanity-check on a small batch.

## Requirements
- Python 3.9+ (standard library only — nothing to `pip install`)
- An Anthropic API key **only** for Mode B (transcript classification)

## Canonical CSV schema
`User Email`, `Created at` (ISO 8601), `To number` (E.164), `Call Outcome`,
`Duration`. See `SKILL.md` for the full mapping table and per-tool column hints.
