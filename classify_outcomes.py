"""
Classify sales-call outcomes from transcripts using the Claude API.

Reads a CSV with transcript + summary columns and labels each row with one of
the canonical outcomes used by the report generator. Writes the result to a
new CSV.

Canonical outcomes (the "ladder" — pick the highest one the evidence supports):
    No answer, Voicemail, Screened, Wrong number, Connected, Conversation, Converted
    (empty string when genuinely ambiguous)

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    python3 classify_outcomes.py <input.csv> \\
        [--context "We sell <product> to <buyer>; a meaningful call covers <topic>."] \\
        [--transcript-col "Transcript"] \\
        [--summary-col "Summary"] \\
        [--quick-summary-col "Quick summary"] \\
        [--duration-col "Duration"] \\
        [--dialer-col "dialer"] \\
        [--call-status-col "Call status"] \\
        [--outcome-col "Call Outcome"] \\
        [-o <output.csv>] \\
        [--concurrency 8] \\
        [--only-empty] \\
        [--model claude-sonnet-4-6] \\
        [--max-rows 5000]

--context is optional but strongly recommended: a one-line description of your
business so the model knows what a "substantive" call looks like for you. Without
it, classification falls back to generic call mechanics (connected / voicemail /
wrong number / etc.).

Column-name defaults match common dialer/CRM exports; override with --*-col flags
if your CSV uses different headers.

Cost reference (Sonnet 4.6, USD): ~$3 / 1M input tokens, ~$15 / 1M output tokens.
For 5000 calls at ~700 input / 5 output tokens each: ~$10.50 + $0.38 = ~$11.
With --model claude-haiku-4-5-20251001 the same workload is ~$1.

Requires: Python 3.9+, stdlib only.
"""
import os, sys, csv, json, argparse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

CANONICAL = ["No answer", "Voicemail", "Screened", "Wrong number",
             "Connected", "Conversation", "Converted"]

PROMPT_TEMPLATE = """You are classifying an outbound sales call.{context_block}

Read the ENTIRE call (transcript, summaries, and metadata) and judge it as a whole. Do not pattern-match on isolated keywords — understand what actually happened on the call, then assign exactly ONE outcome.

The outcomes form a ladder. Pick the highest one the evidence genuinely supports, never higher.

- No answer: Nobody and no system was truly engaged — ringing out, busy, a failed/dropped call, or a transcript that is only a fragment, a carrier/network message, a phone-number readout, or a bare greeting with no real exchange ("Hi." / "Okay." / "Hi, if you're..."). A pickup where only one side speaks and the call ends is still No answer.
- Voicemail: The call reached a voicemail / automated message-taking system — a beep or a prompt such as "leave a message after the tone", "you've reached the voicemail of...", "your call has been forwarded to an automated voice messaging system", "vous etes sur le repondeur / la messagerie de...". The rep may or may not have left a message. No live person was reached.
- Screened: A virtual assistant / call-screener answered first and asked for the caller's name and reason to check availability ("record your name and reason, I'll see if this person is available"; "je suis un assistant d'appel... veuillez indiquer qui vous etes et la raison de votre appel"; "enregistrez votre nom et le motif... pour verifier la disponibilite"), and the target person NEVER came on the line — the call ends while still gated, or the assistant says the person is unavailable/busy ("la personne est occupee", "I'll let them know you called", "please stay on the line" with no handoff). If the screener DOES hand off and a real person then talks, ignore the screener and classify by the conversation that followed.
- Wrong number: A live human answered, but it was the wrong party — THEY indicate the caller has the wrong number, or that the intended person is not them / not reachable here ("you've got the wrong number", "no one here by that name", "je me suis trompe de numero", "ce n'est pas le bon numero"). This is about the CALLED party signalling a wrong number, not the rep mentioning they had an old or incorrect number during an otherwise real conversation.
- Connected: A real two-way discussion between two people took place, but it stayed brief or superficial. Both the rep and the prospect each said something with real content, yet the call ended before the prospect's situation or the product/offering was discussed. Typical cases: "who is this? — sales — not interested, bye", a gatekeeper redirect, "not a good time, call me back". A greeting-only pickup is NOT Connected (that is No answer); a wrong party is NOT Connected (that is Wrong number).
- Conversation: A real discussion took place AND it had substance — the prospect got to express their situation or needs, OR the rep discussed the product/offering in a meaningful way. Depth of the exchange is the test, not its length.
- Converted: A demo or next meeting was actively scheduled DURING this call as a direct result of the conversation. A call that merely confirms, reminds about, or follows up on an already-existing meeting does NOT qualify.

THE CORE TEST — reason through it in this order:
1. Was a live human actually reached? No -> No answer, Voicemail, or Screened (per the definitions). Yes -> continue.
2. Was it the wrong party (the called person signals wrong number / not them)? Yes -> Wrong number. No -> continue.
3. Did two people have a real discussion, each contributing at least one content-bearing turn (more than hi / okay / yes / "who's this")? No -> No answer. Yes -> continue.
4. Did the discussion reach substance (the prospect's situation/needs, or a meaningful discussion of the product/offering)? No -> Connected. Yes -> Conversation.
5. Was a NEW meeting booked during the call? -> Converted (overrides Conversation).

READING THE INPUTS — branch on the TRANSCRIPT, not the dialer:
- If the Transcript is substantive TEXT, classify from it directly, whatever the Dialer says. Detect Voicemail, Screened and Wrong number from what is actually said; use Quick summary and Summary as supporting context.
- If the Transcript is a URL or empty, you cannot read the conversation. Use Call status first (if present), then Quick summary / Summary, against the definitions: "Meeting booked" -> Converted; "Voicemail"/"Left voicemail" -> Voicemail; "Missed"/"No answer"/"Busy"/"Failed" -> No answer; "Connected" -> Connected or Conversation depending on whether the summaries describe a substantive discussion (Conversation) or only a brief exchange (Connected); otherwise judge from the summaries directly.
- The Dialer field is advisory only. A blank or "Minari" dialer must NOT stop you from reading a transcript that contains real text.

Duration is a weak tiebreaker only; never use it to override the discussion test. A focused 2-minute call where the prospect states their needs is a Conversation; a rambling 4-minute gatekeeper loop is still Connected.

Call data:
- Dialer: {dialer}
- Duration: {duration}
- Call status: {call_status}
- Quick summary: {quick_summary}
- Summary: {summary}
- Transcript: {transcript}

OUTPUT: Respond with ONLY one of these exact labels and nothing else — no punctuation, no quotes, no explanation:
No answer
Voicemail
Screened
Wrong number
Connected
Conversation
Converted"""


def _truncate(s, n=6000):
    if not s:
        return "_"
    s = str(s).strip()
    if not s:
        return "_"
    if len(s) <= n:
        return s
    return s[: n // 2] + "\n... [truncated] ...\n" + s[-n // 2:]


def classify(api_key, model, row_fields, context=""):
    """row_fields keys: dialer, duration, call_status, quick_summary, summary, transcript."""
    context_block = f"\n\nContext about the business making these calls:\n{context.strip()}" if context and context.strip() else ""
    prompt = PROMPT_TEMPLATE.format(
        context_block=context_block,
        dialer=_truncate(row_fields.get("dialer"), 100),
        duration=_truncate(row_fields.get("duration"), 100),
        call_status=_truncate(row_fields.get("call_status"), 200),
        quick_summary=_truncate(row_fields.get("quick_summary"), 1500),
        summary=_truncate(row_fields.get("summary"), 3000),
        transcript=_truncate(row_fields.get("transcript"), 8000),
    )

    body = {
        "model": model,
        "max_tokens": 16,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode(),
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        text = data["content"][0]["text"].strip()
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", errors="replace")
        print(f"  HTTPError {e.code}: {msg[:200]}", file=sys.stderr)
        return ""
    except Exception as e:
        print(f"  classify error: {e}", file=sys.stderr)
        return ""

    for label in CANONICAL:
        if text.lower() == label.lower():
            return label
    for label in CANONICAL:
        if label.lower() in text.lower():
            return label
    return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_path", help="Input CSV")
    ap.add_argument("--context", default="", help="One-line description of your business so the model knows what a substantive call looks like (e.g. 'We sell payroll software to HR leads; a real call covers their current payroll pain'). Optional but recommended.")
    ap.add_argument("--transcript-col", default="Transcript")
    ap.add_argument("--summary-col", default="Summary")
    ap.add_argument("--quick-summary-col", default="Quick summary")
    ap.add_argument("--duration-col", default="Duration")
    ap.add_argument("--dialer-col", default="dialer")
    ap.add_argument("--call-status-col", default="Call status")
    ap.add_argument("--outcome-col", default="Call Outcome", help="Column to write classified outcome into (created if missing)")
    ap.add_argument("-o", "--output", default=None, help="Output CSV (default: <input>.classified.csv)")
    ap.add_argument("--concurrency", type=int, default=8, help="Parallel API requests (default: 8)")
    ap.add_argument("--only-empty", action="store_true", help="Only classify rows where the outcome column is blank")
    ap.add_argument("--model", default="claude-sonnet-4-6", help="Anthropic model (default: claude-sonnet-4-6). For lower cost use claude-haiku-4-5-20251001.")
    ap.add_argument("--max-rows", type=int, default=None, help="Stop after N rows (cost-controlled testing)")
    args = ap.parse_args()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ERROR: ANTHROPIC_API_KEY env var required.")

    out_path = args.output or (
        args.csv_path[:-4] + ".classified.csv" if args.csv_path.lower().endswith(".csv")
        else args.csv_path + ".classified.csv"
    )

    with open(args.csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        cols = list(reader.fieldnames or [])
        rows = list(reader)

    # warn (don't fatal) on missing optional fields
    for col_arg, col_name in [
        ("transcript-col", args.transcript_col),
        ("summary-col", args.summary_col),
        ("quick-summary-col", args.quick_summary_col),
        ("duration-col", args.duration_col),
        ("dialer-col", args.dialer_col),
        ("call-status-col", args.call_status_col),
    ]:
        if col_name not in cols:
            print(f"  note: --{col_arg} '{col_name}' not found in CSV — value will be blank for this field", file=sys.stderr)

    if args.outcome_col not in cols:
        cols.append(args.outcome_col)

    to_classify = []
    for i, row in enumerate(rows):
        if args.only_empty:
            existing = (row.get(args.outcome_col, "") or "").strip()
            if existing:
                continue
        to_classify.append(i)
        if args.max_rows and len(to_classify) >= args.max_rows:
            break

    print(f"Classifying {len(to_classify)} of {len(rows)} rows via {args.model}...", file=sys.stderr)

    done = 0
    failures = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futures = {}
        for i in to_classify:
            row = rows[i]
            fields = {
                "dialer":         row.get(args.dialer_col, ""),
                "duration":       row.get(args.duration_col, ""),
                "call_status":    row.get(args.call_status_col, ""),
                "quick_summary":  row.get(args.quick_summary_col, ""),
                "summary":        row.get(args.summary_col, ""),
                "transcript":     row.get(args.transcript_col, ""),
            }
            fut = ex.submit(classify, api_key, args.model, fields, args.context)
            futures[fut] = i
        for fut in as_completed(futures):
            i = futures[fut]
            outcome = fut.result()
            rows[i][args.outcome_col] = outcome
            if not outcome:
                failures += 1
            done += 1
            if done % 25 == 0:
                print(f"  {done}/{len(to_classify)} ({failures} unclassified)", file=sys.stderr)

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        for r in rows:
            writer.writerow({c: r.get(c, "") for c in cols})

    print(f"Done. Wrote {out_path} ({failures} rows unclassified)", file=sys.stderr)


if __name__ == "__main__":
    main()
