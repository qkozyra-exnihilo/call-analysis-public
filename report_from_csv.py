"""
Sales-call analysis report — CSV input variant.

Reads a normalized "Calls" CSV (canonical columns: User Email, Created at,
To number, Call Outcome, Duration) and renders a self-contained interactive HTML
report — no API key needed.

Usage:
    python3 report_from_csv.py <calls.csv> [-o output.html] [--exclude email1 email2 ...]

Caveats:
- There is no `direction` column. All rows are included; if your export mixes
  inbound + outbound, "Call volume" numbers will be slightly inflated.
- Country is derived from the destination phone number's E.164 prefix (+33 → FR etc.)
- Reps shown have ≥ 20 calls in the 12-week window. Display name = first part of the
  email username (e.g. "jane.doe@x.com" → "Jane").
- Colors are auto-assigned from a fixed palette in volume order.
- Timestamps are converted to Europe/Paris time for hour-of-day / day-of-week buckets.
"""
import os, json, sys, csv, re, argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PARIS_TZ = ZoneInfo("Europe/Paris")
DEMO = False  # not used in the CSV variant

TODAY = datetime.now(timezone.utc)
N_WEEKS = 52         # data window covered by the report
DEFAULT_RANGE = 12   # initial range shown in the UI (user can switch)

this_monday = TODAY - timedelta(days=TODAY.weekday())
start_monday = this_monday - timedelta(weeks=N_WEEKS - 1)
since_iso = start_monday.strftime("%Y-%m-%dT00:00:00.000Z")


# E.164 prefix → ISO country code. Longest prefix wins.
COUNTRY_PREFIXES = sorted([
    ("+1", "US"), ("+1242", "BS"), ("+1246", "BB"), ("+1268", "AG"), ("+1284", "VG"),
    ("+1340", "VI"), ("+1345", "KY"), ("+1441", "BM"), ("+1473", "GD"), ("+1649", "TC"),
    ("+1664", "MS"), ("+1670", "MP"), ("+1671", "GU"), ("+1684", "AS"), ("+1721", "SX"),
    ("+1758", "LC"), ("+1767", "DM"), ("+1784", "VC"), ("+1787", "PR"), ("+1809", "DO"),
    ("+1829", "DO"), ("+1849", "DO"), ("+1868", "TT"), ("+1869", "KN"), ("+1876", "JM"),
    ("+20", "EG"), ("+27", "ZA"), ("+30", "GR"), ("+31", "NL"), ("+32", "BE"),
    ("+33", "FR"), ("+34", "ES"), ("+351", "PT"), ("+352", "LU"), ("+353", "IE"),
    ("+354", "IS"), ("+355", "AL"), ("+356", "MT"), ("+357", "CY"), ("+358", "FI"),
    ("+359", "BG"), ("+36", "HU"), ("+370", "LT"), ("+371", "LV"), ("+372", "EE"),
    ("+373", "MD"), ("+374", "AM"), ("+375", "BY"), ("+376", "AD"), ("+377", "MC"),
    ("+378", "SM"), ("+380", "UA"), ("+381", "RS"), ("+382", "ME"), ("+385", "HR"),
    ("+386", "SI"), ("+387", "BA"), ("+389", "MK"), ("+39", "IT"), ("+40", "RO"),
    ("+41", "CH"), ("+420", "CZ"), ("+421", "SK"), ("+423", "LI"), ("+43", "AT"),
    ("+44", "GB"), ("+45", "DK"), ("+46", "SE"), ("+47", "NO"), ("+48", "PL"),
    ("+49", "DE"), ("+501", "BZ"), ("+502", "GT"), ("+503", "SV"), ("+504", "HN"),
    ("+505", "NI"), ("+506", "CR"), ("+507", "PA"), ("+51", "PE"), ("+52", "MX"),
    ("+53", "CU"), ("+54", "AR"), ("+55", "BR"), ("+56", "CL"), ("+57", "CO"),
    ("+58", "VE"), ("+60", "MY"), ("+61", "AU"), ("+62", "ID"), ("+63", "PH"),
    ("+64", "NZ"), ("+65", "SG"), ("+66", "TH"), ("+7", "RU"), ("+81", "JP"),
    ("+82", "KR"), ("+84", "VN"), ("+852", "HK"), ("+853", "MO"), ("+855", "KH"),
    ("+856", "LA"), ("+86", "CN"), ("+880", "BD"), ("+886", "TW"), ("+90", "TR"),
    ("+91", "IN"), ("+92", "PK"), ("+93", "AF"), ("+94", "LK"), ("+95", "MM"),
    ("+960", "MV"), ("+961", "LB"), ("+962", "JO"), ("+963", "SY"), ("+964", "IQ"),
    ("+965", "KW"), ("+966", "SA"), ("+967", "YE"), ("+968", "OM"), ("+970", "PS"),
    ("+971", "AE"), ("+972", "IL"), ("+973", "BH"), ("+974", "QA"), ("+975", "BT"),
    ("+976", "MN"), ("+977", "NP"), ("+98", "IR"), ("+992", "TJ"), ("+993", "TM"),
    ("+994", "AZ"), ("+995", "GE"), ("+996", "KG"), ("+998", "UZ"),
], key=lambda x: -len(x[0]))


def cc_from_phone(num):
    if not num:
        return None
    num = num.strip()
    if not num.startswith("+"):
        return None
    for pfx, cc in COUNTRY_PREFIXES:
        if num.startswith(pfx):
            return cc
    return None


DUR_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?")


def parse_duration_min(s):
    """Convert duration text like '0 s', '1m 23s', '1h 5m 30s' to minutes (float)."""
    if not s:
        return 0.0
    m = DUR_RE.fullmatch(s.strip())
    if not m:
        return 0.0
    h = int(m.group(1) or 0)
    mi = int(m.group(2) or 0)
    sec = int(m.group(3) or 0)
    return h * 60 + mi + sec / 60.0


def parse_records_from_csv(path):
    """Read a normalized Calls CSV into the internal record shape."""
    records = []
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            email = (row.get("User Email", "") or "").strip()
            ts = (row.get("Created at", "") or "").strip()
            if not email or not ts:
                continue
            to_num = (row.get("To number", "") or "").strip()
            outcome = (row.get("Call Outcome", "") or "").strip()
            duration_text = (row.get("Duration", "") or "").strip()
            rec = {"values": {
                "direction": [{"option": {"title": "OUTBOUND"}, "attribute_type": "select"}],
                "started_at": [{"value": ts, "attribute_type": "timestamp"}],
                "allo_user_email": [{"value": email, "attribute_type": "text"}],
                "duration_minutes": [{"value": parse_duration_min(duration_text), "attribute_type": "number"}],
                "to_number": [{"phone_number": to_num, "country_code": cc_from_phone(to_num), "attribute_type": "phone-number"}],
            }}
            if outcome:
                rec["values"]["call_outcome_1"] = [{"option": {"title": outcome}, "attribute_type": "select"}]
            records.append(rec)
    return records


def first_val(vals, key, sub="value"):
    v = vals.get(key)
    if not v:
        return None
    item = v[0]
    if sub == "select":
        return item.get("option", {}).get("title")
    return item.get(sub)


def display_name(rep):
    return rep.split("@")[0].split(".")[0].capitalize()


def parse_dt(dt_str):
    s = dt_str.replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        frac, tz = rest[:-6], rest[-6:]
        s = f"{head}.{frac[:6]}{tz}"
    return datetime.fromisoformat(s)


def week_monday(dt_str):
    dt = parse_dt(dt_str).astimezone(PARIS_TZ)
    return (dt - timedelta(days=dt.weekday())).date()


_argp = argparse.ArgumentParser(description="Render a sales-call HTML report from a normalized Calls CSV.")
_argp.add_argument("csv_path", help="Path to the normalized Calls CSV (canonical columns)")
_argp.add_argument("-o", "--output", default="call_report.html", help="Output HTML path (default: call_report.html)")
_argp.add_argument("--exclude", nargs="*", default=[], help="Rep email addresses to exclude (e.g., off-team users)")
_argp.add_argument("--min-calls", type=int, default=20, help="Minimum calls in the 12-week window to include a rep (default: 20)")
_ARGS = _argp.parse_args()

records = parse_records_from_csv(_ARGS.csv_path)
print(f"Loaded {len(records)} records from {_ARGS.csv_path}")

CONNECTED = {"Connected", "Conversation", "Converted"}
# Screened (assistant gate, person never reached) and Wrong number (live but wrong party)
# are legitimate attempts with no sales signal — count them in the denominator, not the numerator.
LOGGED = CONNECTED | {"Voicemail", "No answer", "Screened", "Wrong number"}

def empty_metrics():
    return {
        "total": 0, "with_outcome": 0,
        "connected": 0, "conversation": 0, "converted": 0,
        "voicemail": 0, "no_answer": 0, "screened": 0, "wrong_number": 0,
        "talk_min": 0.0,
    }

# stats[rep][wk] = aggregated across all locations
# stats_loc[rep][wk][loc] = per-location breakdown
# stats_hour[rep][wk][loc][hour 0..23] = per-week hour buckets (so range slicing works)
# stats_dow[rep][wk][loc][dow 0..6]    = per-week day-of-week buckets
stats = defaultdict(lambda: defaultdict(empty_metrics))
stats_loc = defaultdict(lambda: defaultdict(lambda: defaultdict(empty_metrics)))
stats_hour = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(empty_metrics))))
stats_dow = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(empty_metrics))))

def to_country(vals):
    to_phone = vals.get("to_number", [])
    if to_phone:
        cc = to_phone[0].get("country_code")
        if cc:
            return cc
    return "Unknown"

for r in records:
    vals = r["values"]
    if first_val(vals, "direction", "select") != "OUTBOUND":
        continue
    started = first_val(vals, "started_at")
    if not started:
        continue
    rep = first_val(vals, "allo_user_email") or "unknown"
    outcome = first_val(vals, "call_outcome_1", "select")
    dur = first_val(vals, "duration_minutes")
    loc = to_country(vals)
    dt = parse_dt(started).astimezone(PARIS_TZ)
    wk = (dt - timedelta(days=dt.weekday())).date()
    hour = dt.hour
    dow = dt.weekday()  # 0=Mon, 6=Sun (Paris time)
    for d in (stats[rep][wk], stats_loc[rep][wk][loc], stats_hour[rep][wk][loc][hour], stats_dow[rep][wk][loc][dow]):
        d["total"] += 1
        if outcome in LOGGED:
            d["with_outcome"] += 1
            if outcome == "Connected":
                d["connected"] += 1
            elif outcome == "Conversation":
                d["conversation"] += 1
            elif outcome == "Converted":
                d["converted"] += 1
            elif outcome == "Voicemail":
                d["voicemail"] += 1
            elif outcome == "No answer":
                d["no_answer"] += 1
            elif outcome == "Screened":
                d["screened"] += 1
            elif outcome == "Wrong number":
                d["wrong_number"] += 1
        if dur:
            d["talk_min"] += float(dur)

weeks = [(start_monday + timedelta(weeks=i)).date() for i in range(N_WEEKS)]
rep_totals = {rep: sum(w["total"] for w in by_wk.values()) for rep, by_wk in stats.items()}
EXCLUDE = set(_ARGS.exclude)
PALETTE = ["#7327f0", "#07a49a", "#1267dd", "#f39c12", "#d44d4d", "#0aa6c2",
           "#aa6500", "#c22cc2", "#48ad48", "#888888"]

reps = sorted([r for r, t in rep_totals.items() if t >= _ARGS.min_calls and r not in EXCLUDE],
              key=lambda r: -rep_totals[r])

COLORS = {rep: PALETTE[i % len(PALETTE)] for i, rep in enumerate(reps)}

datasets = []
for rep in reps:
    label = display_name(rep)
    color = COLORS.get(rep, "#666666")
    datasets.append({
        "label": label,
        "data": [None] * len(weeks),
        "borderColor": color,
        "backgroundColor": color,
        "tension": 0.25,
        "spanGaps": True,
        "pointRadius": 4,
        "pointHoverRadius": 6,
        "borderWidth": 2.5,
        "volumes": [0] * len(weeks),
    })

datasets.append({
    "label": "Team",
    "data": [None] * len(weeks),
    "borderColor": "#080808",
    "backgroundColor": "#080808",
    "borderDash": [6, 4],
    "tension": 0.25,
    "spanGaps": True,
    "pointRadius": 3,
    "pointHoverRadius": 5,
    "borderWidth": 2,
    "volumes": [0] * len(weeks),
})

labels = [wk.strftime("%b %d") for wk in weeks]

# 12-week aggregate per rep (connection rate = Connected / with_outcome)
aggregate = []
for rep in reps:
    den = sum(stats[rep][wk]["with_outcome"] for wk in weeks)
    num = sum(stats[rep][wk]["connected"] + stats[rep][wk]["conversation"] + stats[rep][wk]["converted"] for wk in weeks)
    tot = sum(stats[rep][wk]["total"] for wk in weeks)
    aggregate.append({
        "rep": display_name(rep),
        "color": COLORS.get(rep, "#666666"),
        "total": tot,
        "with_outcome": den,
        "connected": num,
        "pct": round(num / den * 100, 1) if den else 0,
    })
team_den = sum(stats[r][wk]["with_outcome"] for r in reps for wk in weeks)
team_num = sum(stats[r][wk]["connected"] + stats[r][wk]["conversation"] + stats[r][wk]["converted"] for r in reps for wk in weeks)
team_total = sum(stats[rep][wk]["total"] for rep in reps for wk in weeks)

# ---- Last 7 days table ----
last_week_monday = weeks[-1]  # Monday of the current week
last_week_stats = defaultdict(lambda: {
    "total": 0, "with_outcome": 0, "connected": 0, "voicemail": 0,
    "no_answer": 0, "conversation": 0, "converted": 0, "no_outcome": 0,
    "screened": 0, "wrong_number": 0,
    "talk_min": 0.0,
})

for r in records:
    vals = r["values"]
    if first_val(vals, "direction", "select") != "OUTBOUND":
        continue
    started = first_val(vals, "started_at")
    if not started:
        continue
    if week_monday(started) != last_week_monday:
        continue
    rep = first_val(vals, "allo_user_email") or "unknown"
    if rep in EXCLUDE or rep not in set(reps):
        continue
    outcome = first_val(vals, "call_outcome_1", "select")
    dur = first_val(vals, "duration_minutes")
    s = last_week_stats[rep]
    s["total"] += 1
    if outcome is None:
        s["no_outcome"] += 1
    elif outcome in LOGGED:
        s["with_outcome"] += 1
        key = {"Connected": "connected", "Voicemail": "voicemail",
               "No answer": "no_answer", "Conversation": "conversation",
               "Converted": "converted", "Screened": "screened",
               "Wrong number": "wrong_number"}[outcome]
        s[key] += 1
    if dur:
        s["talk_min"] += float(dur)

last_week_rows = sorted(last_week_stats.items(), key=lambda kv: -kv[1]["total"])

def lw_row(rep_email, s, color):
    d = s["with_outcome"]
    rates = {
        "connected":    ((s["connected"] + s["conversation"] + s["converted"]) / d * 100) if d else 0,
        "voicemail":    (s["voicemail"] / d * 100) if d else 0,
        "screened":     (s["screened"] / d * 100) if d else 0,
        "conversation": (s["conversation"] / d * 100) if d else 0,
        "wrong_number": (s["wrong_number"] / d * 100) if d else 0,
        "no_answer":    (s["no_answer"] / d * 100) if d else 0,
    }
    name = display_name(rep_email)
    # WoW delta uses connection rate (connected / with_outcome)
    prev_d = prev_week_stats[rep_email]["with_outcome"]
    prev_n = prev_week_stats[rep_email]["connected"]
    if prev_d >= 5 and d >= 5:
        prev_conn_pct = prev_n / prev_d * 100
        delta = rates["connected"] - prev_conn_pct
        cls = "delta-up" if delta > 0.5 else ("delta-down" if delta < -0.5 else "delta-flat")
        arrow = "&uarr;" if delta > 0.5 else ("&darr;" if delta < -0.5 else "&rarr;")
        delta_cell = f'<td class="num {cls}">{arrow} {abs(delta):.1f} pts</td>'
    else:
        delta_cell = '<td class="num delta-flat">—</td>'
    return (
        f'<tr><td><span class="dot" style="background:{color}"></span>{name}</td>'
        f'<td class="num">{s["total"]}</td>'
        f'<td class="num" style="font-weight:600;color:{color}">{rates["connected"]:.1f}%</td>'
        f'<td class="num">{rates["voicemail"]:.1f}%</td>'
        f'<td class="num">{rates["screened"]:.1f}%</td>'
        f'<td class="num">{rates["conversation"]:.1f}%</td>'
        f'<td class="num">{rates["wrong_number"]:.1f}%</td>'
        f'<td class="num">{rates["no_answer"]:.1f}%</td>'
        f'{delta_cell}'
        f'</tr>'
    )

lw_total = sum(s["total"] for _, s in last_week_rows)
lw_with = sum(s["with_outcome"] for _, s in last_week_rows)
lw_conn = sum(s["connected"] + s["conversation"] + s["converted"] for _, s in last_week_rows)
lw_conv = sum(s["conversation"] for _, s in last_week_rows)
lw_vmail = sum(s["voicemail"] for _, s in last_week_rows)
lw_screened = sum(s["screened"] for _, s in last_week_rows)
lw_wrong = sum(s["wrong_number"] for _, s in last_week_rows)
lw_noans = sum(s["no_answer"] for _, s in last_week_rows)

def pct(n, d):
    return (n / d * 100) if d else 0

lw_conn_pct = pct(lw_conn, lw_with)
lw_conv_pct = pct(lw_conv, lw_with)
lw_vmail_pct = pct(lw_vmail, lw_with)
lw_screened_pct = pct(lw_screened, lw_with)
lw_wrong_pct = pct(lw_wrong, lw_with)
lw_noans_pct = pct(lw_noans, lw_with)

last_week_end = (last_week_monday + timedelta(days=6))

# ---- Previous week (for WoW deltas) ----
prev_week_monday = weeks[-2] if len(weeks) >= 2 else None
prev_week_stats = defaultdict(lambda: {"total": 0, "with_outcome": 0, "connected": 0})
if prev_week_monday is not None:
    for rep in reps:
        s = stats[rep].get(prev_week_monday)
        if s:
            prev_week_stats[rep]["total"] = s["total"]
            prev_week_stats[rep]["with_outcome"] = s["with_outcome"]
            prev_week_stats[rep]["connected"] = s["connected"] + s["conversation"] + s["converted"]

prev_total = sum(prev_week_stats[r]["total"] for r in reps)
prev_with = sum(prev_week_stats[r]["with_outcome"] for r in reps)
prev_conn = sum(prev_week_stats[r]["connected"] for r in reps)
prev_pct = (prev_conn / prev_with * 100) if prev_with else 0

team_wow_pct = (lw_conn_pct - prev_pct) if prev_with else 0
team_wow_vol = (lw_total - prev_total)

# ---- Auto-generated insights ----
insights = []

# Team trend headline
if prev_with:
    direction = "up" if team_wow_pct > 0.5 else ("down" if team_wow_pct < -0.5 else "flat")
    arrow = "&uarr;" if direction == "up" else ("&darr;" if direction == "down" else "&rarr;")
    color = "var(--green)" if direction == "up" else ("#d44" if direction == "down" else "var(--muted)")
    insights.append(
        f'<li><strong>Team connect rate {direction}</strong> '
        f'<span style="color:{color};font-weight:600">{arrow} {abs(team_wow_pct):.1f} pts</span> '
        f'WoW — {lw_conn_pct:.1f}% this week vs {prev_pct:.1f}% last week.</li>'
    )

# Volume trend
if prev_total:
    vol_delta_pct = (team_wow_vol / prev_total * 100) if prev_total else 0
    vol_dir = "up" if team_wow_vol > 0 else ("down" if team_wow_vol < 0 else "flat")
    vol_arrow = "&uarr;" if vol_dir == "up" else ("&darr;" if vol_dir == "down" else "&rarr;")
    vol_color = "var(--green)" if vol_dir == "up" else ("#d44" if vol_dir == "down" else "var(--muted)")
    insights.append(
        f'<li><strong>Call volume {vol_dir}</strong> '
        f'<span style="color:{vol_color};font-weight:600">{vol_arrow} {abs(vol_delta_pct):.0f}%</span> '
        f'WoW — {lw_total} calls this week vs {prev_total} last week.</li>'
    )

# Biggest mover (WoW) — based on connection rate (broad: Connected + Conversation + Converted)
movers = []
for rep in reps:
    cur_d = last_week_stats[rep]["with_outcome"]
    cur_n = last_week_stats[rep]["connected"] + last_week_stats[rep]["conversation"] + last_week_stats[rep]["converted"]
    prev_d = prev_week_stats[rep]["with_outcome"]
    prev_n = prev_week_stats[rep]["connected"]  # stored as broad sum below
    if cur_d >= 5 and prev_d >= 5:
        cur_pct = cur_n / cur_d * 100
        prev_pct_rep = prev_n / prev_d * 100
        movers.append((rep, cur_pct - prev_pct_rep, cur_pct, prev_pct_rep))

if movers:
    movers.sort(key=lambda x: -x[1])
    top = movers[0]
    if top[1] > 1:
        insights.append(
            f'<li><strong>Biggest mover up:</strong> '
            f'<span style="color:{COLORS.get(top[0], "#666")};font-weight:600">{display_name(top[0])}</span> '
            f'+{top[1]:.1f} pts ({top[3]:.1f}% &rarr; {top[2]:.1f}%).</li>'
        )
    bot = movers[-1]
    if bot[1] < -1 and bot[0] != top[0]:
        insights.append(
            f'<li><strong>Needs attention:</strong> '
            f'<span style="color:{COLORS.get(bot[0], "#666")};font-weight:600">{display_name(bot[0])}</span> '
            f'{bot[1]:.1f} pts ({bot[3]:.1f}% &rarr; {bot[2]:.1f}%).</li>'
        )

# Coaching flag: low outcome-logging rate (calls without an outcome are coaching opportunities)
no_outcome_flags = []
for rep, s in last_week_rows:
    if s["total"] >= 10:
        no_out_pct = s["no_outcome"] / s["total"] * 100
        if no_out_pct > 25:
            no_outcome_flags.append((rep, no_out_pct, s["no_outcome"], s["total"]))
if no_outcome_flags:
    no_outcome_flags.sort(key=lambda x: -x[1])
    names = ", ".join(
        f'<span style="color:{COLORS.get(r, "#666")};font-weight:600">{display_name(r)}</span> ({p:.0f}%)'
        for r, p, _, _ in no_outcome_flags[:3]
    )
    insights.append(
        f'<li><strong>Outcome-logging gap:</strong> {names} — &gt;25% of calls have no logged outcome '
        f'(coaching: encourage closing the call with an outcome tag).</li>'
    )

if not insights:
    insights.append('<li>Not enough data this week to surface week-over-week insights.</li>')

generated_at = TODAY.strftime("%Y-%m-%d")

all_locations = sorted({
    loc
    for rep in reps
    for wk in weeks
    for loc in stats_loc[rep][wk].keys()
})

# Per-rep per-week per-location raw counts so JS can recompute any metric for any location subset
rep_weekly_loc_payload = {
    display_name(rep): [
        {loc: stats_loc[rep][wk][loc] for loc in stats_loc[rep][wk]}
        for wk in weeks
    ]
    for rep in reps
}

rep_weekly_loc_json = json.dumps(rep_weekly_loc_payload, default=lambda x: round(x, 2) if isinstance(x, float) else x)
all_locations_json = json.dumps(all_locations)

# Hour-of-day data: rep -> [per_week] where each week is { loc: { hour_str: metrics } }
# Sparse: only non-zero buckets are emitted; JS sums across the selected range.
rep_hour_payload = {
    display_name(rep): [
        {
            loc: {h: stats_hour[rep][wk][loc][h] for h in stats_hour[rep][wk][loc]}
            for loc in stats_hour[rep][wk]
        }
        for wk in weeks
    ]
    for rep in reps
}

# Day-of-week data: rep -> [per_week] where each week is { loc: { dow_str: metrics } }
rep_dow_payload = {
    display_name(rep): [
        {
            loc: {d: stats_dow[rep][wk][loc][d] for d in stats_dow[rep][wk][loc]}
            for loc in stats_dow[rep][wk]
        }
        for wk in weeks
    ]
    for rep in reps
}

rep_hour_json = json.dumps(rep_hour_payload, default=lambda x: round(x, 2) if isinstance(x, float) else x)
rep_dow_json = json.dumps(rep_dow_payload, default=lambda x: round(x, 2) if isinstance(x, float) else x)
rep_names_json = json.dumps([display_name(r) for r in reps])
labels_json = json.dumps(labels)
datasets_json = json.dumps(datasets)

HTML = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Sales call analysis - Weekly connect rate</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.js"></script>
<style>
:root {{
  --purple: #7327f0;
  --green: #07a49a;
  --blue: #1267dd;
  --text: #080808;
  --muted: #666666;
  --surface: #fafafa;
  --card: #ffffff;
  --border: #ececec;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 32px;
  font-family: 'Season Sans', Inter, -apple-system, BlinkMacSystemFont, system-ui, sans-serif;
  background: var(--surface); color: var(--text);
  -webkit-font-smoothing: antialiased;
}}
.wrap {{ max-width: 1180px; margin: 0 auto; }}
h1 {{ font-size: 24px; margin: 0 0 4px; letter-spacing: -0.01em; }}
.subtitle {{ color: var(--muted); font-size: 14px; margin-bottom: 24px; }}
.card {{
  background: var(--card); border: 1px solid var(--border);
  border-radius: 16px; padding: 24px; margin-bottom: 20px;
}}
.chart-wrap {{ position: relative; height: 460px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }}
th {{ color: var(--muted); font-weight: 500; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }}
td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
th.num {{ text-align: right; }}
.dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 8px; vertical-align: middle; }}
.method {{ font-size: 13px; color: var(--muted); line-height: 1.55; }}
.method code {{ background: #f3f0fb; color: var(--purple); padding: 1px 6px; border-radius: 4px; font-size: 12px; }}
.footer {{ color: var(--muted); font-size: 12px; margin-top: 16px; text-align: center; }}
.row {{ display: flex; gap: 20px; flex-wrap: wrap; }}
.row > .card {{ flex: 1; min-width: 280px; }}
.kpi-label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }}
.kpi-value {{ font-size: 28px; font-weight: 600; margin-top: 4px; }}

/* Filter dropdown */
.filter-bar {{ display: flex; align-items: center; gap: 12px; margin-bottom: 16px; flex-wrap: wrap; }}
.filter-bar .label {{ font-size: 13px; color: var(--muted); font-weight: 500; }}
.dropdown {{ position: relative; display: inline-block; }}
.dropdown-toggle {{
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
  padding: 8px 14px; font: inherit; font-size: 13px; color: var(--text);
  cursor: pointer; display: inline-flex; align-items: center; gap: 8px;
  min-width: 220px; justify-content: space-between;
}}
.dropdown-toggle:hover {{ border-color: var(--purple); }}
.dropdown-toggle .chev {{ color: var(--muted); transition: transform 0.15s; }}
.dropdown.open .dropdown-toggle .chev {{ transform: rotate(180deg); }}
.dropdown-menu {{
  display: none; position: absolute; top: calc(100% + 4px); left: 0;
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
  box-shadow: 0 8px 24px rgba(0,0,0,0.08); padding: 8px; min-width: 240px; z-index: 10;
}}
.dropdown.open .dropdown-menu {{ display: block; }}
.dropdown-menu label {{
  display: flex; align-items: center; gap: 10px; padding: 8px 10px;
  border-radius: 4px; cursor: pointer; font-size: 13px;
}}
.dropdown-menu label:hover {{ background: #f7f5fd; }}
.dropdown-menu input[type=checkbox] {{ accent-color: var(--purple); }}
.dropdown-actions {{ display: flex; gap: 8px; padding: 4px 10px 8px; border-bottom: 1px solid var(--border); margin-bottom: 6px; }}
.dropdown-actions button {{
  background: none; border: none; padding: 0; font: inherit; font-size: 12px;
  color: var(--purple); cursor: pointer;
}}
.dropdown-actions button:hover {{ text-decoration: underline; }}

.metric-select {{
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
  padding: 8px 12px; font: inherit; font-size: 13px; color: var(--text);
  cursor: pointer; min-width: 180px;
}}
.metric-select:hover {{ border-color: var(--purple); }}
.metric-select:focus {{ outline: none; border-color: var(--purple); box-shadow: 0 0 0 3px rgba(115,39,240,0.1); }}

/* Insights */
.insights {{
  background: linear-gradient(135deg, #f7f5fd 0%, #ffffff 100%);
  border-left: 4px solid var(--purple);
}}
.insights h3 {{ margin: 0 0 12px; font-size: 14px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--purple); }}
.insights ul {{ margin: 0; padding-left: 20px; font-size: 14px; line-height: 1.7; }}
.insights li {{ margin-bottom: 4px; }}

/* WoW deltas */
.kpi-delta {{ font-size: 12px; margin-top: 4px; font-weight: 500; color: var(--muted); min-height: 16px; }}
.kpi-delta .up {{ color: var(--green); }}
.kpi-delta .down {{ color: #d44; }}
.kpi-delta .flat {{ color: var(--muted); }}
.kpi-delta.up {{ color: var(--green); }}
.kpi-delta.down {{ color: #d44; }}
.kpi-delta.flat {{ color: var(--muted); }}

.filter-card {{
  padding: 14px 24px;
  position: sticky;
  top: 12px;
  z-index: 5;
  box-shadow: 0 4px 14px rgba(0,0,0,0.06);
}}
.filter-card .filter-bar {{ margin-bottom: 0; }}

.rep-highlights {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }}
.rep-highlight {{
  border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
  background: var(--surface);
}}
.rep-highlight .name {{ font-weight: 600; font-size: 14px; margin-bottom: 10px; display: flex; align-items: center; }}
.rep-highlight .name .dot {{ margin-right: 8px; }}
.rep-highlight .hl-row {{ display: flex; justify-content: space-between; align-items: baseline; font-size: 13px; padding: 3px 0; }}
.rep-highlight .hl-row .lbl {{ color: var(--muted); }}
.rep-highlight .hl-row .val {{ font-variant-numeric: tabular-nums; font-weight: 500; }}
.rep-highlight .delta {{ font-size: 11px; margin-left: 6px; font-weight: 500; }}
.rep-highlight .delta.up {{ color: var(--green); }}
.rep-highlight .delta.down {{ color: #d44; }}

td.delta-up {{ color: var(--green); font-size: 12px; }}
td.delta-down {{ color: #d44; font-size: 12px; }}
td.delta-flat {{ color: var(--muted); font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Sales call analysis - weekly connect rate</h1>
  <div class="subtitle">Data window: {N_WEEKS} ISO weeks ({weeks[0]} to {weeks[-1]}). Generated {generated_at}. <span id="rangeNote">Showing last {DEFAULT_RANGE} weeks.</span>{' <span style="color:var(--purple);font-weight:600;">[Demo with synthetic data]</span>' if DEMO else ''}</div>

  <div class="card insights">
    <h3>This week's highlights</h3>
    <ul>
      {''.join(insights)}
    </ul>
  </div>

  <div class="card filter-card">
    <div class="filter-bar">
      <span class="label">Range:</span>
      <select id="rangeSelect" class="metric-select">
        <option value="4">Last 4 weeks</option>
        <option value="8">Last 8 weeks</option>
        <option value="12" selected>Last 12 weeks</option>
        <option value="26">Last 26 weeks</option>
        <option value="52">Last 52 weeks</option>
      </select>

      <span class="label">Metric:</span>
      <select id="metricSelect" class="metric-select">
        <option value="conn_pct" selected>Connection rate</option>
        <option value="vmail_pct">Voicemail rate</option>
        <option value="screened_pct">Screened rate</option>
        <option value="conv_pct">Conversation rate</option>
        <option value="wrong_pct">Wrong number rate</option>
        <option value="noanswer_pct">No answer rate</option>
        <option value="volume">Call volume</option>
      </select>

      <span class="label">Reps:</span>
      <div class="dropdown" id="repDropdown">
        <button class="dropdown-toggle" type="button" id="repToggle">
          <span id="repToggleLabel">All reps selected</span>
          <span class="chev">&#9662;</span>
        </button>
        <div class="dropdown-menu" id="repMenu">
          <div class="dropdown-actions">
            <button type="button" id="repSelectAll">Select all</button>
            <button type="button" id="repTeamOnly">Team only</button>
            <button type="button" id="repClear">Clear</button>
          </div>
        </div>
      </div>

      <span class="label">Location:</span>
      <div class="dropdown" id="locDropdown">
        <button class="dropdown-toggle" type="button" id="locToggle">
          <span id="locToggleLabel">All locations</span>
          <span class="chev">&#9662;</span>
        </button>
        <div class="dropdown-menu" id="locMenu">
          <div class="dropdown-actions">
            <button type="button" id="locSelectAll">Select all</button>
            <button type="button" id="locClear">Clear</button>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div class="row">
    <div class="card">
      <div class="kpi-label">Last 7 days — total calls</div>
      <div class="kpi-value" id="kpi-total">—</div>
      <div class="kpi-delta" id="kpi-total-delta"></div>
    </div>
    <div class="card">
      <div class="kpi-label">Last 7 days — connection rate</div>
      <div class="kpi-value" style="color: var(--purple)" id="kpi-conn">—</div>
      <div class="kpi-delta" id="kpi-conn-delta"></div>
    </div>
    <div class="card">
      <div class="kpi-label">Last 7 days — conversation rate</div>
      <div class="kpi-value" id="kpi-conv">—</div>
      <div class="kpi-delta" id="kpi-conv-delta"></div>
    </div>
    <div class="card">
      <div class="kpi-label">Last 7 days — wrong number rate</div>
      <div class="kpi-value" id="kpi-wrong">—</div>
      <div class="kpi-delta" id="kpi-wrong-delta"></div>
    </div>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 12px; font-size: 16px;">Last 7 days — per rep highlights</h3>
    <div id="repHighlights" class="rep-highlights"></div>
  </div>

  <div class="card">
    <div class="chart-wrap"><canvas id="connectChart"></canvas></div>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 4px; font-size: 16px;">Last 7 days per rep</h3>
    <div style="color: var(--muted); font-size: 12px; margin-bottom: 12px;">Week of {last_week_monday} to {last_week_end}. Reflects rep + location filters.</div>
    <table>
      <thead>
        <tr>
          <th>Rep</th>
          <th class="num">Total calls</th>
          <th class="num">Connection</th>
          <th class="num">Voicemail</th>
          <th class="num">Screened</th>
          <th class="num">Conversation</th>
          <th class="num">Wrong #</th>
          <th class="num">No answer</th>
        </tr>
      </thead>
      <tbody id="lastWeekTbody"></tbody>
    </table>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 4px; font-size: 16px;"><span id="rangeSummaryTitle">12-week</span> summary per rep</h3>
    <div style="color: var(--muted); font-size: 12px; margin-bottom: 12px;"><span id="rangeSummarySub">Rolling 12 weeks.</span> Reflects rep + location filters.</div>
    <table>
      <thead>
        <tr>
          <th>Rep</th>
          <th class="num">Total calls</th>
          <th class="num">Connection</th>
          <th class="num">Voicemail</th>
          <th class="num">Screened</th>
          <th class="num">Conversation</th>
          <th class="num">Wrong #</th>
          <th class="num">No answer</th>
        </tr>
      </thead>
      <tbody id="twelveWeekTbody"></tbody>
    </table>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 4px; font-size: 16px;">Outcome mix per rep — last 7 days</h3>
    <div style="color: var(--muted); font-size: 12px; margin-bottom: 12px;">Stacked by outcome (absolute counts). Reflects rep + location filters.</div>
    <div class="chart-wrap" style="height: 380px;"><canvas id="stackChart"></canvas></div>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 4px; font-size: 16px;">Weekly call volume <span id="weeklyVolMetricSuffix">by outcome</span> — <span id="weeklyVolRangeLabel">last 12 weeks</span></h3>
    <div style="color: var(--muted); font-size: 12px; margin-bottom: 12px;">One stacked bar per week (absolute counts). Reflects metric, rep + location filters.</div>
    <div class="chart-wrap" style="height: 380px;"><canvas id="weeklyVolumeChart"></canvas></div>
  </div>

  <div class="card">
    <h3 style="margin: 0 0 4px; font-size: 16px;">Activity by hour of day &amp; day of week — <span id="hourdowMetricSuffix">all outcomes</span></h3>
    <div style="color: var(--muted); font-size: 12px; margin-bottom: 12px;">Aggregated across the <span id="hourdowRangeLabel">last {DEFAULT_RANGE} weeks</span>. Reflects metric, rep + location filters. Hours in Europe/Paris time (DST-aware).</div>
    <div class="chart-wrap" style="height: 280px; margin-bottom: 20px;"><canvas id="hourChart"></canvas></div>
    <div class="chart-wrap" style="height: 240px;"><canvas id="dowChart"></canvas></div>
  </div>

  <div class="card method">
    <strong style="color: var(--text);">Methodology</strong><br>
    Source: normalized calls CSV ({os.path.basename(_ARGS.csv_path)}). No direction filter — all rows in the CSV are counted.
    Weeks = ISO weeks (Mon-Sun), labelled by Monday.<br>
    Rates = outcome count / <code>with_outcome</code>. Call volume = total outbound calls.<br>
    Denominator (for rates) = calls with a logged outcome (excludes calls with no outcome set).
    Reps shown have at least 20 calls over the period.<br>
    Insights at the top show full-team WoW comparison (no filter applied) — useful as a baseline. Requires &ge;5 outcome-logged calls in both weeks for biggest-mover; coaching flag at &gt;25% no-outcome share.<br>
    Filters apply to the KPI cards, the trend chart, the last 7 days table, and the 12-week summary table.
    Metric options: Connection rate, Voicemail rate, Screened rate, Conversation rate, Wrong number rate, No answer rate, Call volume.
  </div>

  <div class="card method">
    <strong style="color: var(--text); font-size: 14px;">Definitions</strong>

    <p style="margin: 12px 0 6px;"><strong style="color:var(--text)">Outcome categories</strong> — the 7 canonical labels form a ladder of reach. Each call gets the highest one the evidence supports.</p>
    <ul style="margin: 0 0 6px 22px; padding: 0;">
      <li><strong>No answer</strong> — nobody and no system was truly engaged. Rang out, busy, dropped, a carrier/network message, a phone-number readout, or a bare greeting with no real exchange ("Hi." / "Okay."). A pickup where only one side speaks and the call ends is still No answer.</li>
      <li><strong>Voicemail</strong> — call reached a voicemail / automated message-taking system (beep, "leave a message after the tone", "vous êtes sur le répondeur de…"). The rep may or may not have left a message. No live person reached.</li>
      <li><strong>Screened</strong> — a virtual assistant or call-screener answered first and asked for the caller's name/reason to check availability, and the target person never came on the line. If the screener hands off to a real person who then talks, classify by that conversation instead.</li>
      <li><strong>Wrong number</strong> — a live human answered but it was the wrong party (they signal wrong number / not them). Not the rep saying they had a bad number during an otherwise real conversation.</li>
      <li><strong>Connected</strong> — a real two-way exchange between two people, but brief or superficial. Both rep and prospect said something with real content, yet the call ended before the prospect's situation or the product/offering was discussed. A greeting-only pickup is NOT Connected (it's No answer); a wrong party is NOT Connected (it's Wrong number).</li>
      <li><strong>Conversation</strong> — a real discussion AND it had substance: the prospect expressed their situation/needs, or the rep discussed the product/offering in a meaningful way. Depth is the test, not length.</li>
      <li><strong>Converted</strong> — a demo or next meeting was actively scheduled DURING this call as a direct result of the conversation. A call that merely confirms, reminds about, or follows up on an existing meeting does NOT qualify.</li>
    </ul>

    <p style="margin: 14px 0 6px;"><strong style="color:var(--text)">Rate metrics</strong> (denominator is always <code>with_outcome</code>):</p>
    <ul style="margin: 0 0 6px 22px; padding: 0;">
      <li><strong>Connection rate</strong> — (Connected + Conversation + Converted) ÷ with_outcome × 100%. Share of logged calls where the rep actually reached the prospect (broad definition — any live exchange with the intended party, regardless of depth).</li>
      <li><strong>Conversation rate</strong> — Conversation ÷ with_outcome × 100%. Share of logged calls that led to a substantive discussion (a quality subset of Connection rate).</li>
      <li><strong>Voicemail rate</strong> — Voicemail ÷ with_outcome × 100%.</li>
      <li><strong>Screened rate</strong> — Screened ÷ with_outcome × 100%. High values often signal a gatekeeper-heavy ICP.</li>
      <li><strong>Wrong number rate</strong> — Wrong number ÷ with_outcome × 100%. High values often signal stale phone data.</li>
      <li><strong>No answer rate</strong> — No answer ÷ with_outcome × 100%.</li>
    </ul>

    <p style="margin: 14px 0 6px;"><strong style="color:var(--text)">Count metrics</strong>:</p>
    <ul style="margin: 0 0 6px 22px; padding: 0;">
      <li><strong>Call volume</strong> (a.k.a. Total calls) — Count of outbound calls placed, regardless of whether an outcome was logged.</li>
      <li><strong>Connections</strong> — Absolute number of Connected outcomes. Complements Connection rate (so you can tell 10% of 10 calls from 10% of 1000 calls).</li>
      <li><strong>with_outcome</strong> — Calls with a logged <code>call_outcome_1</code>. Denominator for every rate. Calls without a logged outcome are excluded from rate denominators but still count in Call volume.</li>
    </ul>

    <p style="margin: 14px 0 6px;"><strong style="color:var(--text)">Comparisons &amp; aggregations</strong>:</p>
    <ul style="margin: 0 0 6px 22px; padding: 0;">
      <li><strong>WoW (week-over-week)</strong> — Current ISO week vs the prior ISO week, expressed in percentage points (for rates) or absolute count (for volume). Requires ≥ 5 outcome-logged calls in both weeks for per-rep deltas.</li>
      <li><strong>Range</strong> — Trend chart, range-summary table, weekly-volume bar, and hour/day-of-week charts all honour the Range selector (4 / 8 / 12 / 26 / 52 weeks).</li>
      <li><strong>Top market</strong> (per-rep highlights) — Country with the highest call count for that rep in the last 7 days, respecting the location filter.</li>
    </ul>

    <p style="margin: 14px 0 6px;"><strong style="color:var(--text)">Other concepts</strong>:</p>
    <ul style="margin: 0 0 6px 22px; padding: 0;">
      <li><strong>Country</strong> — Derived from the destination phone number's E.164 country prefix (e.g. <code>+33</code> → FR). Reflects the line dialed, not necessarily the contact's HQ.</li>
      <li><strong>Hour / day-of-week</strong> — Bucketed in <strong>Europe/Paris</strong> time (DST-aware: UTC+1 in winter, UTC+2 in summer). The week-Monday boundary uses the same timezone.</li>
      <li><strong>ISO week</strong> — Monday → Sunday, labelled by the Monday date.</li>
      <li><strong>Reps shown</strong> — Default threshold is ≥ 20 outbound calls over the 12-week window. Adjust via <code>--min-calls</code>, or drop specific reps with <code>--exclude</code>.</li>
    </ul>
  </div>

  <div class="footer">Sales call analysis - {generated_at}</div>
</div>

<script>
const labels = {labels_json};
const allDatasets = {datasets_json};
const repWeeklyLoc = {rep_weekly_loc_json};
const repHourLoc = {rep_hour_json};
const repDowLoc = {rep_dow_json};
const repNames = {rep_names_json};
const allLocations = {all_locations_json};

const TEAM_LABEL = 'Team';
const VOLUME_LABEL = 'Volume';

const METRICS = {{
  conn_pct:     {{ label: 'Connection rate',    kind: 'pct',   num: ['connected', 'conversation', 'converted'], den: 'with_outcome', yTitle: 'Connection rate' }},
  vmail_pct:    {{ label: 'Voicemail rate',     kind: 'pct',   num: ['voicemail'],    den: 'with_outcome', yTitle: 'Voicemail rate' }},
  screened_pct: {{ label: 'Screened rate',      kind: 'pct',   num: ['screened'],     den: 'with_outcome', yTitle: 'Screened rate' }},
  conv_pct:     {{ label: 'Conversation rate',  kind: 'pct',   num: ['conversation'], den: 'with_outcome', yTitle: 'Conversation rate' }},
  wrong_pct:    {{ label: 'Wrong number rate',  kind: 'pct',   num: ['wrong_number'], den: 'with_outcome', yTitle: 'Wrong number rate' }},
  noanswer_pct: {{ label: 'No answer rate',     kind: 'pct',   num: ['no_answer'],    den: 'with_outcome', yTitle: 'No answer rate' }},
  volume:       {{ label: 'Call volume',        kind: 'count', field: 'total',        yTitle: 'Calls' }},
}};

let currentMetric = 'conn_pct';
let currentRangeWeeks = {DEFAULT_RANGE};
const selectedReps = new Set([...repNames, TEAM_LABEL]);
const selectedLocs = new Set(allLocations);

function rangeLabels() {{ return labels.slice(-currentRangeWeeks); }}
function rangeSlice(arr) {{ return arr.slice(-currentRangeWeeks); }}

const METRIC_FIELDS = ['total', 'with_outcome', 'connected', 'conversation', 'converted', 'voicemail', 'no_answer', 'screened', 'wrong_number', 'talk_min'];

function blankAcc() {{
  const a = {{}};
  for (const f of METRIC_FIELDS) a[f] = 0;
  return a;
}}

function aggregateRep(rep, locSet) {{
  // returns array of per-week summed metrics across selected locations
  const weeklyByLoc = repWeeklyLoc[rep] || [];
  return weeklyByLoc.map(byLoc => {{
    const acc = blankAcc();
    for (const loc of Object.keys(byLoc)) {{
      if (!locSet.has(loc)) continue;
      const s = byLoc[loc];
      for (const f of METRIC_FIELDS) acc[f] += s[f] || 0;
    }}
    return acc;
  }});
}}

function computeMetric(weeklyAgg, metricKey) {{
  const m = METRICS[metricKey];
  return weeklyAgg.map(s => {{
    if (m.kind === 'pct') {{
      const num = m.num.reduce((a, k) => a + s[k], 0);
      const den = s[m.den];
      return den ? Math.round((num / den) * 1000) / 10 : null;
    }} else {{
      const v = s[m.field];
      return v || 0;
    }}
  }});
}}

function weeklyVolume(weeklyAgg) {{
  return weeklyAgg.map(s => s.with_outcome);
}}

function buildVisibleDatasets() {{
  const out = [];
  const m = METRICS[currentMetric];

  if (m.kind === 'pct') {{
    const teamAcc = labels.map(() => 0);
    for (const r of repNames) {{
      if (!selectedReps.has(r)) continue;
      const agg = aggregateRep(r, selectedLocs);
      agg.forEach((s, i) => {{ teamAcc[i] += s.with_outcome; }});
    }}
    const sliced = rangeSlice(teamAcc);
    out.push({{
      type: 'bar',
      label: VOLUME_LABEL,
      data: sliced,
      backgroundColor: 'rgba(115, 39, 240, 0.08)',
      borderColor: 'rgba(115, 39, 240, 0.15)',
      borderWidth: 1,
      yAxisID: 'yVol',
      order: 99,
      volumes: sliced,
    }});
  }}

  for (const d of allDatasets) {{
    if (d.label === TEAM_LABEL) {{
      if (!selectedReps.has(TEAM_LABEL)) continue;
      const teamAgg = labels.map(() => blankAcc());
      for (const r of repNames) {{
        if (!selectedReps.has(r)) continue;
        const agg = aggregateRep(r, selectedLocs);
        agg.forEach((s, i) => {{
          for (const f of METRIC_FIELDS) teamAgg[i][f] += s[f];
        }});
      }}
      const slicedAgg = rangeSlice(teamAgg);
      out.push({{ ...d, type: 'line', data: computeMetric(slicedAgg, currentMetric), volumes: weeklyVolume(slicedAgg) }});
    }} else {{
      if (!selectedReps.has(d.label)) continue;
      const agg = aggregateRep(d.label, selectedLocs);
      const slicedAgg = rangeSlice(agg);
      out.push({{ ...d, type: 'line', data: computeMetric(slicedAgg, currentMetric), volumes: weeklyVolume(slicedAgg) }});
    }}
  }}
  return out;
}}

function formatTick(v) {{
  if (METRICS[currentMetric].kind === 'pct') return v + '%';
  return v;
}}

function formatValue(v) {{
  if (v === null || v === undefined) return 'n/a';
  if (METRICS[currentMetric].kind === 'pct') return v.toFixed(1) + '%';
  if (currentMetric === 'talk_min') return v.toFixed(1) + ' min';
  return v.toLocaleString();
}}

const chart = new Chart(document.getElementById('connectChart'), {{
  type: 'line',
  data: {{ labels: rangeLabels(), datasets: buildVisibleDatasets() }},
  options: {{
    responsive: true,
    maintainAspectRatio: false,
    interaction: {{ mode: 'index', intersect: false }},
    plugins: {{
      legend: {{ position: 'top', labels: {{ usePointStyle: true, padding: 16, font: {{ size: 13 }} }} }},
      tooltip: {{
        backgroundColor: '#080808',
        padding: 12,
        titleFont: {{ size: 13, weight: '600' }},
        bodyFont: {{ size: 12 }},
        callbacks: {{
          label: function(ctx) {{
            const v = ctx.parsed.y;
            const isVol = ctx.dataset.label === VOLUME_LABEL;
            if (isVol) {{
              return ' ' + ctx.dataset.label + ': ' + (v || 0) + ' calls w/ outcome';
            }}
            const display = formatValue(v);
            if (METRICS[currentMetric].kind === 'pct') {{
              const vol = ctx.dataset.volumes ? ctx.dataset.volumes[ctx.dataIndex] : null;
              const tail = vol !== null ? '  (' + vol + ' calls w/ outcome)' : '';
              return ' ' + ctx.dataset.label + ': ' + display + tail;
            }}
            return ' ' + ctx.dataset.label + ': ' + display;
          }}
        }}
      }}
    }},
    scales: {{
      y: {{
        beginAtZero: true,
        position: 'left',
        ticks: {{ callback: formatTick }},
        grid: {{ color: '#ececec' }},
        title: {{ display: true, text: METRICS[currentMetric].yTitle, color: '#666' }}
      }},
      yVol: {{
        beginAtZero: true,
        position: 'right',
        display: METRICS[currentMetric].kind === 'pct',
        grid: {{ display: false }},
        ticks: {{ color: '#aaa' }},
        title: {{ display: true, text: 'Calls w/ outcome', color: '#aaa' }}
      }},
      x: {{
        grid: {{ display: false }},
        title: {{ display: true, text: 'Week (Monday)', color: '#666' }}
      }}
    }}
  }}
}});

function refreshChartFull() {{
  chart.options.scales.y.title.text = METRICS[currentMetric].yTitle;
  chart.options.scales.y.ticks.callback = formatTick;
  chart.options.scales.yVol.display = METRICS[currentMetric].kind === 'pct';
  chart.data.labels = rangeLabels();
  chart.data.datasets = buildVisibleDatasets();
  chart.update();
}}

document.getElementById('metricSelect').addEventListener('change', (e) => {{
  currentMetric = e.target.value;
  refreshChartFull();
  renderWeeklyVolumeChart();
  renderHourDowCharts();
}});

document.getElementById('rangeSelect').addEventListener('change', (e) => {{
  currentRangeWeeks = parseInt(e.target.value, 10);
  refreshChartFull();
  render12WeekTable();
  renderWeeklyVolumeChart();
  renderHourDowCharts();
  document.getElementById('rangeNote').textContent = 'Showing last ' + currentRangeWeeks + ' weeks.';
  document.getElementById('hourdowRangeLabel').textContent = 'last ' + currentRangeWeeks + ' weeks';
}});

// ---- KPIs ----
function pctRate(num, den) {{ return den ? (num / den) * 100 : 0; }}

function deltaHTML(curr, prev, kind) {{
  if (prev === 0 && curr === 0) return '<span class="delta-flat">no data</span>';
  const delta = curr - prev;
  const threshold = kind === 'pct' ? 0.5 : 0;
  let cls = 'flat', arrow = '&rarr;';
  if (delta > threshold) {{ cls = 'up'; arrow = '&uarr;'; }}
  else if (delta < -threshold) {{ cls = 'down'; arrow = '&darr;'; }}
  if (kind === 'pct') {{
    return `<span class="${{cls}}">${{arrow}} ${{Math.abs(delta).toFixed(1)}} pts vs last week (${{prev.toFixed(1)}}%)</span>`;
  }}
  return `<span class="${{cls}}">${{arrow}} ${{Math.abs(delta).toLocaleString()}} vs last week (${{prev.toLocaleString()}})</span>`;
}}

function sumWeek(idx) {{
  const acc = blankAcc();
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = aggregateRep(rep, selectedLocs);
    const s = agg[idx];
    if (!s) continue;
    for (const f of METRIC_FIELDS) acc[f] += s[f];
  }}
  return acc;
}}

function renderKPIs() {{
  const lastIdx = labels.length - 1;
  const cur = sumWeek(lastIdx);
  const prev = lastIdx > 0 ? sumWeek(lastIdx - 1) : blankAcc();

  const curConnNum  = cur.connected + cur.conversation + cur.converted;
  const prevConnNum = prev.connected + prev.conversation + prev.converted;
  const curConn  = pctRate(curConnNum, cur.with_outcome);
  const curConv  = pctRate(cur.conversation, cur.with_outcome);
  const curWrong = pctRate(cur.wrong_number, cur.with_outcome);
  const prevConn  = pctRate(prevConnNum, prev.with_outcome);
  const prevConv  = pctRate(prev.conversation, prev.with_outcome);
  const prevWrong = pctRate(prev.wrong_number, prev.with_outcome);

  document.getElementById('kpi-total').textContent = cur.total.toLocaleString();
  document.getElementById('kpi-total-delta').innerHTML = deltaHTML(cur.total, prev.total, 'count');
  document.getElementById('kpi-conn').textContent = curConn.toFixed(1) + '%';
  document.getElementById('kpi-conn-delta').innerHTML = deltaHTML(curConn, prevConn, 'pct');
  document.getElementById('kpi-conv').textContent = curConv.toFixed(1) + '%';
  document.getElementById('kpi-conv-delta').innerHTML = deltaHTML(curConv, prevConv, 'pct');
  document.getElementById('kpi-wrong').textContent = curWrong.toFixed(1) + '%';
  document.getElementById('kpi-wrong-delta').innerHTML = deltaHTML(curWrong, prevWrong, 'pct');
}}

// ---- Tables ----
function rateCells(s) {{
  const d = s.with_outcome;
  const connNum = s.connected + s.conversation + s.converted;
  const conn = pctRate(connNum, d);
  const vmail = pctRate(s.voicemail, d);
  const screened = pctRate(s.screened, d);
  const conv = pctRate(s.conversation, d);
  const wrong = pctRate(s.wrong_number, d);
  const noans = pctRate(s.no_answer, d);
  return `<td class="num">${{conn.toFixed(1)}}%</td>
          <td class="num">${{vmail.toFixed(1)}}%</td>
          <td class="num">${{screened.toFixed(1)}}%</td>
          <td class="num">${{conv.toFixed(1)}}%</td>
          <td class="num">${{wrong.toFixed(1)}}%</td>
          <td class="num">${{noans.toFixed(1)}}%</td>`;
}}

function buildRepRow(rep, s, color) {{
  return `<tr><td><span class="dot" style="background:${{color}}"></span>${{rep}}</td>
    <td class="num">${{s.total.toLocaleString()}}</td>
    ${{rateCells(s)}}</tr>`;
}}

function buildTeamRow(label, s) {{
  return `<tr style="font-weight:600;"><td>${{label}}</td>
    <td class="num">${{s.total.toLocaleString()}}</td>
    ${{rateCells(s)}}</tr>`;
}}

function renderLastWeekTable() {{
  const lastIdx = labels.length - 1;
  const rows = [];
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = aggregateRep(rep, selectedLocs);
    rows.push({{ rep, s: agg[lastIdx], color: seriesColors[rep] }});
  }}
  rows.sort((a, b) => b.s.total - a.s.total);
  const tbody = document.getElementById('lastWeekTbody');
  const team = sumWeek(lastIdx);
  tbody.innerHTML = rows.map(r => buildRepRow(r.rep, r.s, r.color)).join('') + buildTeamRow('Team', team);
}}

function render12WeekTable() {{
  const rows = [];
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = rangeSlice(aggregateRep(rep, selectedLocs));
    const total = agg.reduce((acc, s) => {{
      for (const f of METRIC_FIELDS) acc[f] += s[f];
      return acc;
    }}, blankAcc());
    rows.push({{ rep, s: total, color: seriesColors[rep] }});
  }}
  rows.sort((a, b) => b.s.total - a.s.total);
  const teamTotal = blankAcc();
  rows.forEach(r => {{ for (const f of METRIC_FIELDS) teamTotal[f] += r.s[f]; }});
  const tbody = document.getElementById('twelveWeekTbody');
  tbody.innerHTML = rows.map(r => buildRepRow(r.rep, r.s, r.color)).join('') + buildTeamRow('Team', teamTotal);
  document.getElementById('rangeSummaryTitle').textContent = currentRangeWeeks + '-week';
  document.getElementById('rangeSummarySub').textContent = 'Rolling ' + currentRangeWeeks + ' weeks.';
}}

// ---- Per-rep highlights ----
function deltaInline(delta, kind, suffix) {{
  if (Math.abs(delta) < (kind === 'pct' ? 0.1 : 1)) return '';
  const cls = delta > 0 ? 'up' : 'down';
  const arrow = delta > 0 ? '&uarr;' : '&darr;';
  const val = kind === 'pct' ? Math.abs(delta).toFixed(1) + ' pts' : Math.abs(delta).toLocaleString();
  return `<span class="delta ${{cls}}">${{arrow}} ${{val}}${{suffix || ''}}</span>`;
}}

function renderRepHighlights() {{
  const lastIdx = labels.length - 1;
  const prevIdx = lastIdx - 1;
  const container = document.getElementById('repHighlights');
  const blocks = [];
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = aggregateRep(rep, selectedLocs);
    const cur = agg[lastIdx];
    const prev = prevIdx >= 0 ? agg[prevIdx] : blankAcc();
    const curConnNum  = cur.connected  + cur.conversation  + cur.converted;
    const prevConnNum = prev.connected + prev.conversation + prev.converted;
    const connRate = pctRate(curConnNum, cur.with_outcome);
    const prevConnRate = pctRate(prevConnNum, prev.with_outcome);

    const byLoc = repWeeklyLoc[rep][lastIdx] || {{}};
    let topLoc = null, topLocCount = 0;
    for (const loc of Object.keys(byLoc)) {{
      if (!selectedLocs.has(loc)) continue;
      if (byLoc[loc].total > topLocCount) {{ topLoc = loc; topLocCount = byLoc[loc].total; }}
    }}

    const color = seriesColors[rep];
    blocks.push(`<div class="rep-highlight">
      <div class="name"><span class="dot" style="background:${{color}}"></span>${{rep}}</div>
      <div class="hl-row"><span class="lbl">Total calls</span><span class="val">${{cur.total.toLocaleString()}}${{deltaInline(cur.total - prev.total, 'count')}}</span></div>
      <div class="hl-row"><span class="lbl">Connections</span><span class="val">${{curConnNum.toLocaleString()}}${{deltaInline(curConnNum - prevConnNum, 'count')}}</span></div>
      <div class="hl-row"><span class="lbl">Connection rate</span><span class="val">${{connRate.toFixed(1)}}%${{deltaInline(connRate - prevConnRate, 'pct')}}</span></div>
      <div class="hl-row"><span class="lbl">Top market</span><span class="val">${{topLoc || '—'}}${{topLoc ? ' (' + topLocCount + ')' : ''}}</span></div>
    </div>`);
  }}
  container.innerHTML = blocks.length ? blocks.join('') : '<div style="color:var(--muted);font-size:13px;">No reps selected.</div>';
}}

// ---- Stacked outcome bar chart ----
const OUTCOME_SEGMENTS = [
  {{ key: 'connected',    label: 'Connection',   color: '#07a49a' }},
  {{ key: 'conversation', label: 'Conversation', color: '#1267dd' }},
  {{ key: 'voicemail',    label: 'Voicemail',    color: '#7327f0' }},
  {{ key: 'screened',     label: 'Screened',     color: '#f39c12' }},
  {{ key: 'no_answer',    label: 'No answer',    color: '#aaaaaa' }},
  {{ key: 'wrong_number', label: 'Wrong #',      color: '#d44' }},
];

function buildStackData() {{
  const lastIdx = labels.length - 1;
  const rows = [];
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = aggregateRep(rep, selectedLocs);
    const s = agg[lastIdx];
    rows.push({{ rep, s }});
  }}
  rows.sort((a, b) => b.s.with_outcome - a.s.with_outcome);
  const repsAxis = rows.map(r => r.rep);
  const datasets = OUTCOME_SEGMENTS.map(seg => ({{
    label: seg.label,
    backgroundColor: seg.color,
    data: rows.map(r => r.s[seg.key]),
    borderWidth: 0,
  }}));
  return {{ labels: repsAxis, datasets }};
}}

const stackChart = new Chart(document.getElementById('stackChart'), {{
  type: 'bar',
  data: buildStackData(),
  options: {{
    responsive: true,
    maintainAspectRatio: false,
    indexAxis: 'y',
    plugins: {{
      legend: {{ position: 'top', labels: {{ usePointStyle: true, padding: 14, font: {{ size: 12 }} }} }},
      tooltip: {{
        backgroundColor: '#080808',
        padding: 10,
        callbacks: {{
          label: function(ctx) {{
            const total = ctx.chart.data.datasets.reduce((s, d) => s + (d.data[ctx.dataIndex] || 0), 0);
            const v = ctx.parsed.x;
            const pct = total ? ((v / total) * 100).toFixed(0) + '%' : '0%';
            return ' ' + ctx.dataset.label + ': ' + v + ' (' + pct + ')';
          }}
        }}
      }}
    }},
    scales: {{
      x: {{ stacked: true, beginAtZero: true, grid: {{ color: '#ececec' }}, title: {{ display: true, text: 'Calls w/ outcome', color: '#666' }} }},
      y: {{ stacked: true, grid: {{ display: false }} }}
    }}
  }}
}});

function renderStackChart() {{
  stackChart.data = buildStackData();
  stackChart.update();
}}

// ---- Weekly volume by outcome (vertical stacked bars, respects range + metric) ----
function buildWeeklyVolumeData() {{
  const totals = labels.map(() => blankAcc());
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const agg = aggregateRep(rep, selectedLocs);
    agg.forEach((s, i) => {{
      for (const f of METRIC_FIELDS) totals[i][f] += s[f];
    }});
  }}
  const slicedLabels = rangeLabels();
  const slicedTotals = rangeSlice(totals);

  const m = METRICS[currentMetric];
  let segments = OUTCOME_SEGMENTS;
  if (m.kind === 'pct' && m.num) {{
    segments = OUTCOME_SEGMENTS.filter(seg => m.num.includes(seg.key));
  }}

  return {{
    labels: slicedLabels,
    datasets: segments.map(seg => ({{
      label: seg.label,
      backgroundColor: seg.color,
      data: slicedTotals.map(s => s[seg.key]),
      borderWidth: 0,
    }})),
  }};
}}

const weeklyVolumeChart = new Chart(document.getElementById('weeklyVolumeChart'), {{
  type: 'bar',
  data: buildWeeklyVolumeData(),
  options: {{
    responsive: true,
    maintainAspectRatio: false,
    plugins: {{
      legend: {{ position: 'top', labels: {{ usePointStyle: true, padding: 14, font: {{ size: 12 }} }} }},
      tooltip: {{
        backgroundColor: '#080808',
        padding: 10,
        callbacks: {{
          label: function(ctx) {{
            const total = ctx.chart.data.datasets.reduce((s, d) => s + (d.data[ctx.dataIndex] || 0), 0);
            const v = ctx.parsed.y;
            const pct = total ? ((v / total) * 100).toFixed(0) + '%' : '0%';
            return ' ' + ctx.dataset.label + ': ' + v + ' (' + pct + ')';
          }}
        }}
      }}
    }},
    scales: {{
      x: {{ stacked: true, grid: {{ display: false }}, title: {{ display: true, text: 'Week (Monday)', color: '#666' }} }},
      y: {{ stacked: true, beginAtZero: true, grid: {{ color: '#ececec' }}, title: {{ display: true, text: 'Calls w/ outcome', color: '#666' }} }}
    }}
  }}
}});

function renderWeeklyVolumeChart() {{
  weeklyVolumeChart.data = buildWeeklyVolumeData();
  weeklyVolumeChart.update();
  const m = METRICS[currentMetric];
  const suffix = (m.kind === 'pct')
    ? '— ' + m.label.replace(' rate', '')
    : 'by outcome';
  document.getElementById('weeklyVolMetricSuffix').textContent = suffix;
  document.getElementById('weeklyVolRangeLabel').textContent = 'last ' + currentRangeWeeks + ' weeks';
}}

// ---- Hour-of-day and day-of-week charts ----
const HOUR_LABELS = Array.from({{length: 24}}, (_, i) => i.toString().padStart(2, '0') + 'h');
const DOW_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function buildBucketedData(payload, bucketCount, bucketLabels) {{
  const acc = Array.from({{length: bucketCount}}, () => blankAcc());
  const startIdx = Math.max(0, labels.length - currentRangeWeeks);
  for (const rep of repNames) {{
    if (!selectedReps.has(rep)) continue;
    const weeks = payload[rep] || [];
    for (let wi = startIdx; wi < labels.length; wi++) {{
      const byLoc = weeks[wi] || {{}};
      for (const loc of Object.keys(byLoc)) {{
        if (!selectedLocs.has(loc)) continue;
        const buckets = byLoc[loc];
        for (const bk of Object.keys(buckets)) {{
          const i = parseInt(bk, 10);
          if (i < 0 || i >= bucketCount) continue;
          const s = buckets[bk];
          for (const f of METRIC_FIELDS) acc[i][f] += s[f] || 0;
        }}
      }}
    }}
  }}
  const m = METRICS[currentMetric];
  if (m.kind === 'pct' && m.num) {{
    const sumKeys = (s) => m.num.reduce((a, k) => a + (s[k] || 0), 0);
    let color = '#7327f0';
    let labelPrefix = m.label.replace(' rate', '');
    if (m.num.length === 1) {{
      const seg = OUTCOME_SEGMENTS.find(s => s.key === m.num[0]);
      if (seg) {{ color = seg.color; labelPrefix = seg.label; }}
    }}
    return {{
      labels: bucketLabels,
      datasets: [
        {{
          label: labelPrefix + ' (count)',
          backgroundColor: color,
          data: acc.map(sumKeys),
          borderWidth: 0,
          yAxisID: 'y',
          stack: 'volume',
        }},
        {{
          label: m.label,
          backgroundColor: '#080808',
          data: acc.map(s => s.with_outcome ? Math.round((sumKeys(s) / s.with_outcome) * 1000) / 10 : 0),
          borderWidth: 0,
          yAxisID: 'yRate',
          stack: 'rate',
        }},
      ],
    }};
  }}
  // Call volume: stacked outcomes (no rate axis)
  return {{
    labels: bucketLabels,
    datasets: OUTCOME_SEGMENTS.map(seg => ({{
      label: seg.label,
      backgroundColor: seg.color,
      data: acc.map(s => s[seg.key]),
      borderWidth: 0,
      yAxisID: 'y',
      stack: 'volume',
    }})),
  }};
}}

function bucketedChartOptions(xTitle) {{
  return {{
    responsive: true,
    maintainAspectRatio: false,
    plugins: {{
      legend: {{ position: 'top', labels: {{ usePointStyle: true, padding: 10, font: {{ size: 11 }} }} }},
      tooltip: {{
        backgroundColor: '#080808',
        padding: 10,
        callbacks: {{
          label: function(ctx) {{
            const v = ctx.parsed.y;
            if (ctx.dataset.yAxisID === 'yRate') {{
              return ' ' + ctx.dataset.label + ': ' + v.toFixed(1) + '%';
            }}
            return ' ' + ctx.dataset.label + ': ' + v;
          }}
        }}
      }}
    }},
    scales: {{
      x: {{ stacked: true, grid: {{ display: false }}, title: {{ display: true, text: xTitle, color: '#666' }} }},
      y: {{ stacked: true, beginAtZero: true, position: 'left', grid: {{ color: '#ececec' }}, title: {{ display: true, text: 'Calls', color: '#666' }} }},
      yRate: {{
        beginAtZero: true,
        position: 'right',
        display: METRICS[currentMetric].kind === 'pct',
        grid: {{ display: false }},
        ticks: {{ callback: v => v + '%', color: '#666' }},
        title: {{ display: true, text: 'Rate', color: '#666' }}
      }}
    }}
  }};
}}

const hourChart = new Chart(document.getElementById('hourChart'), {{
  type: 'bar',
  data: buildBucketedData(repHourLoc, 24, HOUR_LABELS),
  options: bucketedChartOptions('Hour of day (Paris)'),
}});

const dowChart = new Chart(document.getElementById('dowChart'), {{
  type: 'bar',
  data: buildBucketedData(repDowLoc, 7, DOW_LABELS),
  options: bucketedChartOptions('Day of week'),
}});

function renderHourDowCharts() {{
  const m = METRICS[currentMetric];
  const showRateAxis = m.kind === 'pct';
  hourChart.data = buildBucketedData(repHourLoc, 24, HOUR_LABELS);
  hourChart.options.scales.yRate.display = showRateAxis;
  hourChart.update();
  dowChart.data = buildBucketedData(repDowLoc, 7, DOW_LABELS);
  dowChart.options.scales.yRate.display = showRateAxis;
  dowChart.update();
  const suffix = (m.kind === 'pct')
    ? m.label.replace(' rate', '').toLowerCase() + ' (volume + rate)'
    : 'all outcomes';
  document.getElementById('hourdowMetricSuffix').textContent = suffix;
}}


// ---- Rep dropdown ----
const seriesColors = Object.fromEntries(allDatasets.map(d => [d.label, d.borderColor]));
const repMenu = document.getElementById('repMenu');
const repToggleLabel = document.getElementById('repToggleLabel');
const repDropdown = document.getElementById('repDropdown');
const repToggle = document.getElementById('repToggle');
const repTogglable = [...repNames, TEAM_LABEL];

function clearAfterActions(menu) {{
  const actions = menu.querySelector('.dropdown-actions');
  let next = actions.nextSibling;
  while (next) {{
    const toRemove = next;
    next = next.nextSibling;
    menu.removeChild(toRemove);
  }}
}}

function renderRepCheckboxes() {{
  clearAfterActions(repMenu);
  for (const rep of repNames) {{
    const lbl = document.createElement('label');
    lbl.innerHTML = `<input type="checkbox" data-key="${{rep}}" ${{selectedReps.has(rep) ? 'checked' : ''}}>
      <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${{seriesColors[rep]}};"></span>
      <span>${{rep}}</span>`;
    repMenu.appendChild(lbl);
  }}
  const div = document.createElement('div');
  div.style.cssText = 'height:1px;background:#ececec;margin:6px 4px;';
  repMenu.appendChild(div);
  const lbl = document.createElement('label');
  lbl.innerHTML = `<input type="checkbox" data-key="${{TEAM_LABEL}}" ${{selectedReps.has(TEAM_LABEL) ? 'checked' : ''}}>
    <span style="display:inline-block;width:14px;height:0;border-top:2px dashed ${{seriesColors[TEAM_LABEL]}};"></span>
    <span style="font-weight:500">${{TEAM_LABEL}}</span>`;
  repMenu.appendChild(lbl);
}}

function updateRepToggleLabel() {{
  const repCount = repNames.filter(r => selectedReps.has(r)).length;
  const teamOn = selectedReps.has(TEAM_LABEL);
  if (repCount === 0 && teamOn) repToggleLabel.textContent = 'Team only';
  else if (repCount === repNames.length && teamOn) repToggleLabel.textContent = 'All reps + team';
  else if (selectedReps.size === 0) repToggleLabel.textContent = 'Nothing selected';
  else if (selectedReps.size === 1) repToggleLabel.textContent = [...selectedReps][0];
  else repToggleLabel.textContent = selectedReps.size + ' selected';
}}

function refreshChart() {{
  chart.data.datasets = buildVisibleDatasets();
  chart.update();
  updateRepToggleLabel();
  updateLocToggleLabel();
  renderKPIs();
  renderLastWeekTable();
  render12WeekTable();
  renderStackChart();
  renderRepHighlights();
  renderWeeklyVolumeChart();
  renderHourDowCharts();
}}

renderRepCheckboxes();
updateRepToggleLabel();

repToggle.addEventListener('click', (e) => {{
  e.stopPropagation();
  repDropdown.classList.toggle('open');
}});
repMenu.addEventListener('change', (e) => {{
  if (e.target.matches('input[type=checkbox]')) {{
    const key = e.target.dataset.key;
    if (e.target.checked) selectedReps.add(key); else selectedReps.delete(key);
    refreshChart();
  }}
}});
document.getElementById('repSelectAll').addEventListener('click', () => {{
  repTogglable.forEach(k => selectedReps.add(k));
  renderRepCheckboxes();
  refreshChart();
}});
document.getElementById('repClear').addEventListener('click', () => {{
  selectedReps.clear();
  renderRepCheckboxes();
  refreshChart();
}});
document.getElementById('repTeamOnly').addEventListener('click', () => {{
  selectedReps.clear();
  selectedReps.add(TEAM_LABEL);
  renderRepCheckboxes();
  refreshChart();
}});

// ---- Location dropdown ----
const locMenu = document.getElementById('locMenu');
const locToggleLabel = document.getElementById('locToggleLabel');
const locDropdown = document.getElementById('locDropdown');
const locToggle = document.getElementById('locToggle');

function locCount(loc) {{
  let n = 0;
  for (const r of repNames) {{
    const byWk = repWeeklyLoc[r] || [];
    for (const byLoc of byWk) {{
      if (byLoc[loc]) n += byLoc[loc].total;
    }}
  }}
  return n;
}}
const locCounts = Object.fromEntries(allLocations.map(l => [l, locCount(l)]));
const sortedLocs = [...allLocations].sort((a, b) => locCounts[b] - locCounts[a]);

function renderLocCheckboxes() {{
  clearAfterActions(locMenu);
  for (const loc of sortedLocs) {{
    const lbl = document.createElement('label');
    lbl.innerHTML = `<input type="checkbox" data-key="${{loc}}" ${{selectedLocs.has(loc) ? 'checked' : ''}}>
      <span style="font-variant-numeric:tabular-nums;">${{loc}}</span>
      <span style="margin-left:auto;color:var(--muted);font-size:12px;">${{locCounts[loc]}}</span>`;
    locMenu.appendChild(lbl);
  }}
}}

function updateLocToggleLabel() {{
  if (selectedLocs.size === allLocations.length) locToggleLabel.textContent = 'All locations';
  else if (selectedLocs.size === 0) locToggleLabel.textContent = 'No locations';
  else if (selectedLocs.size === 1) locToggleLabel.textContent = [...selectedLocs][0];
  else locToggleLabel.textContent = selectedLocs.size + ' locations';
}}

renderLocCheckboxes();
updateLocToggleLabel();

locToggle.addEventListener('click', (e) => {{
  e.stopPropagation();
  locDropdown.classList.toggle('open');
}});
locMenu.addEventListener('change', (e) => {{
  if (e.target.matches('input[type=checkbox]')) {{
    const key = e.target.dataset.key;
    if (e.target.checked) selectedLocs.add(key); else selectedLocs.delete(key);
    refreshChart();
  }}
}});
document.getElementById('locSelectAll').addEventListener('click', () => {{
  allLocations.forEach(l => selectedLocs.add(l));
  renderLocCheckboxes();
  refreshChart();
}});
document.getElementById('locClear').addEventListener('click', () => {{
  selectedLocs.clear();
  renderLocCheckboxes();
  refreshChart();
}});

document.addEventListener('click', (e) => {{
  if (!repDropdown.contains(e.target)) repDropdown.classList.remove('open');
  if (!locDropdown.contains(e.target)) locDropdown.classList.remove('open');
}});

// Initial render
renderKPIs();
renderLastWeekTable();
render12WeekTable();
renderRepHighlights();
renderHourDowCharts();
</script>
</body>
</html>
"""

date_tag = TODAY.strftime("%Y-%m-%d")
out_path = os.path.abspath(_ARGS.output)
with open(out_path, "w") as f:
    f.write(HTML)
print(f"Wrote {out_path}")
