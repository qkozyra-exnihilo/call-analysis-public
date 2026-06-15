"""
Generate a synthetic, shareable demo CSV in the canonical schema.

100% fake data — deterministic (random.seed(42)), no real phone numbers, emails,
or company data. Lets anyone test `report_from_csv.py` without their own export.

    python3 make_demo_csv.py            # writes demo_calls.csv
    python3 report_from_csv.py demo_calls.csv -o demo_report.html
"""
import csv, random
from datetime import datetime, timedelta, timezone

random.seed(42)

REPS = ["alex.rivera@example.com", "sam.chen@example.com",
        "jordan.kim@example.com", "taylor.morgan@example.com"]

# (outcome, weight) — realistic outbound distribution
OUTCOMES = [
    ("No answer", 38), ("Voicemail", 22), ("Screened", 11),
    ("Connected", 14), ("Conversation", 8), ("Wrong number", 4),
    ("Converted", 3),
]
LABELS = [o for o, _ in OUTCOMES]
WEIGHTS = [w for _, w in OUTCOMES]

# destination country code prefixes (E.164) for the location filter
PREFIXES = ["+33", "+44", "+1", "+49", "+34"]

NOW = datetime(2026, 6, 12, tzinfo=timezone.utc)   # fixed so the file is reproducible
WEEKS = 16


def rand_duration(outcome):
    if outcome in ("No answer", "Voicemail"):
        s = random.randint(0, 35)
    elif outcome == "Screened":
        s = random.randint(20, 90)
    elif outcome == "Converted":
        s = random.randint(240, 900)
    else:
        s = random.randint(40, 480)
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


rows = []
for wk in range(WEEKS):
    week_start = NOW - timedelta(weeks=(WEEKS - 1 - wk))
    for rep in REPS:
        # each rep places 30–80 calls a week, varying by rep skill
        base = {"alex.rivera@example.com": 70, "sam.chen@example.com": 55,
                "jordan.kim@example.com": 45, "taylor.morgan@example.com": 38}[rep]
        n = max(10, int(random.gauss(base, 12)))
        for _ in range(n):
            day = random.randint(0, 4)              # Mon–Fri
            hour = random.choices(range(8, 19),
                                  weights=[2, 4, 6, 7, 5, 3, 4, 6, 6, 4, 2])[0]
            minute = random.randint(0, 59)
            ts = week_start + timedelta(days=day, hours=hour - week_start.hour,
                                        minutes=minute - week_start.minute)
            outcome = random.choices(LABELS, weights=WEIGHTS)[0]
            prefix = random.choices(PREFIXES, weights=[50, 20, 15, 8, 7])[0]
            number = prefix + "".join(str(random.randint(0, 9)) for _ in range(9))
            rows.append({
                "User Email": rep,
                "Created at": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "To number": number,
                "Call Outcome": outcome,
                "Duration": rand_duration(outcome),
            })

random.shuffle(rows)
with open("demo_calls.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=["User Email", "Created at", "To number",
                                      "Call Outcome", "Duration"])
    w.writeheader()
    w.writerows(rows)

print(f"Wrote demo_calls.csv ({len(rows)} synthetic call records)")
