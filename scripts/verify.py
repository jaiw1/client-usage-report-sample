"""Independent check of every figure and claim in the usage report.

Re-reads the raw CSVs with its own code (no imports from build.py), recomputes
units from minutes and status using the stated contract rules, and compares with
results/metrics.json and the published page. Exits 1 on any failure.
"""
import csv
import html
import json
import math
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cfg = json.load(open(os.path.join(ROOT, "report_config.json")))
J = json.load(open(os.path.join(ROOT, "results", "metrics.json")))
raw = list(csv.DictReader(open(os.path.join(ROOT, "data", "consultations.csv"))))
adj = list(csv.DictReader(open(os.path.join(ROOT, "data", "adjustments.csv"))))
page_raw = open(os.path.join(ROOT, "docs", "index.html")).read()
page = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<style.*?</style>|<head>.*?</head>", "", page_raw, flags=re.S))))
fails = []
RM = cfg["report_month"]


def eq(name, a, b, tol=1e-9):
    if abs(float(a) - float(b)) > tol:
        fails.append(f"{name}: report {a} vs recomputed {b}")


def rule_units(status, minutes):
    if status == "completed":
        return 0.0 if minutes == 0 else max(1.0, math.ceil(minutes / 30) / 2)
    return 0.5 if status == "cancelled_late" else 0.0


# 1. units stored in the data follow the contract rule (except the deliberately held 0-minute call)
for r in raw:
    if float(r["units"]) != rule_units(r["status"], int(r["minutes"])):
        fails.append(f"{r['call_id']}: stored units {r['units']} break the unit rule")

# 2. dedupe: keep first row per call_id; duplicates must be identical copies
first, dups = {}, 0
for r in raw:
    if r["call_id"] in first:
        dups += 1
        if r != first[r["call_id"]]:
            fails.append(f"duplicate {r['call_id']} differs from the original row")
    else:
        first[r["call_id"]] = r
calls = list(first.values())
eq("duplicates removed", J["dq"]["duplicates_removed"], dups)
eq("distinct calls", J["dq"]["distinct_calls"], len(calls))

# 3. monthly booked / outcome counts / usage
held = lambda r: r["status"] == "completed" and int(r["minutes"]) == 0
for m in J["months"]:
    mc = [r for r in calls if r["call_date"][:7] == m]
    eq(f"{m} booked", J["monthly"][m]["booked"], len(mc))
    for s in ("completed", "cancelled_late", "cancelled_early", "expert_no_show"):
        eq(f"{m} {s}", J["monthly"][m].get(s, 0), sum(r["status"] == s for r in mc))
    usage = sum(rule_units(r["status"], int(r["minutes"])) for r in mc if not held(r))
    eq(f"{m} usage units", J["monthly"][m]["usage_units"], usage)
    if sum(J["monthly"][m].get(s, 0) for s in ("completed", "cancelled_late", "cancelled_early", "expert_no_show")) != len(mc):
        fails.append(f"{m}: outcomes don't add to booked")

# 4. report month: credits, billable, team/region splits
rmc = [r for r in calls if r["call_date"][:7] == RM]
approved = sum(float(a["units"]) for a in adj if a["month"] == RM and a["finance_status"] == "approved")
pending = sum(float(a["units"]) for a in adj if a["month"] == RM and a["finance_status"] != "approved")
usage_rm = sum(rule_units(r["status"], int(r["minutes"])) for r in rmc if not held(r))
eq("approved credits", J["rm"]["approved_credits"], approved)
eq("billable", J["rm"]["billable_units"], usage_rm + approved)
eq("pending credits", sum(p["units"] for p in J["rm"]["pending_credits"]), pending)
teams = {}
for r in rmc:
    if not held(r):
        teams[r["team"] or "Unmapped"] = teams.get(r["team"] or "Unmapped", 0) + rule_units(r["status"], int(r["minutes"]))
for t, v in J["by_team"].items():
    eq(f"team {t}", v, teams.get(t, 0))
eq("teams add to usage", sum(J["by_team"].values()), usage_rm)
eq("regions add to usage", sum(J["by_region"].values()), usage_rm)
for g in ("Americas", "EMEA", "APAC"):
    eq(f"region {g}", J["by_region"][g], sum(rule_units(r["status"], int(r["minutes"])) for r in rmc if r["region"] == g and not held(r)))
eq("held calls", len(J["dq"]["held_zero_minutes"]), sum(held(r) for r in rmc))
eq("unmapped calls", J["dq"]["unmapped_calls"], sum(1 for r in rmc if not r["team"]))

# 5. pacing and projection
ytd_months = [m for m in J["months"] if m.startswith(cfg["contract_year"]) and m <= RM]
bill = {m: sum(rule_units(r["status"], int(r["minutes"])) for r in calls if r["call_date"][:7] == m and not held(r)) + (approved if m == RM else 0) for m in ytd_months}
ytd = sum(bill.values())
n = int(RM[-2:])
pace = cfg["annual_allotment_units"] * n / 12
rr = sum(bill[m] for m in ytd_months[-cfg["run_rate_months"]:]) / cfg["run_rate_months"]
proj = ytd + rr * (12 - n)
eq("ytd", J["ytd_units"], ytd)
eq("pace", J["pace_units"], pace)
eq("pace %", J["pace_pct"], round(100 * ytd / pace, 1))
eq("projected", J["projected"], proj, 1e-6)
eq("shortfall", J["shortfall"], cfg["annual_allotment_units"] - proj, 1e-6)

# 6. trends (completed calls, last 3 months vs previous 3)
last3, prev3 = J["months"][-3:], J["months"][-6:-3]
def cnt(key, val, ms):
    return sum(1 for r in calls if r[key] == val and r["status"] == "completed" and r["call_date"][:7] in ms)
for t, (a, b) in J["team_trend"].items():
    eq(f"trend {t} now", a, cnt("team", t, last3)); eq(f"trend {t} prev", b, cnt("team", t, prev3))
for g, (a, b) in J["region_trend"].items():
    eq(f"trend {g} now", a, cnt("region", g, last3)); eq(f"trend {g} prev", b, cnt("region", g, prev3))
def apac(ms):
    b = [r for r in calls if r["region"] == "APAC" and r["call_date"][:7] in ms]
    return sum(r["status"] == "cancelled_late" for r in b), len(b)
h1 = apac([m for m in J["months"] if "2026-01" <= m <= "2026-06"]); h2 = apac([m for m in J["months"] if "2026-07" <= m <= RM])
eq("apac h1 late", J["apac_late_h1"][1], h1[0]); eq("apac h1 all", J["apac_late_h1"][2], h1[1])
eq("apac h2 late", J["apac_late_h2"][1], h2[0]); eq("apac h2 all", J["apac_late_h2"][2], h2[1])

# 7. written claims
T = J["team_trend"]; R = J["region_trend"]
claims = {
    "behind pace": ytd < pace,
    "Healthcare and PE Diligence grew": T["Healthcare"][0] > T["Healthcare"][1] and T["PE Diligence"][0] > T["PE Diligence"][1],
    "TMT fell": T["TMT"][0] < T["TMT"][1],
    "EMEA slowed": R["EMEA"][0] < R["EMEA"][1],
    "APAC late cancels doubled": (h2[0] / h2[1]) >= 2 * (h1[0] / h1[1]),
    "projection below allotment": proj < cfg["annual_allotment_units"],
    "pending credit not applied": abs(J["rm"]["billable_units"] - (usage_rm + approved)) < 1e-9 and pending != 0,
}
for k, ok in claims.items():
    if not ok:
        fails.append(f"claim false: {k}")

# 8. figures appear on the page
fm = lambda u: (f"{u:,.1f}".rstrip("0").rstrip(".") if u % 1 else f"{u:,.0f}")
must = [f"{round(100*ytd/pace):.0f}%", f"{fm(ytd)} of {fm(pace)}", f"{fm(round(proj))} projected", fm(round(cfg['annual_allotment_units'] - proj)),
        f"{int(len(rmc))} calls booked", f"{fm(usage_rm)}", f"{fm(usage_rm + approved)}", f"{h2[0]/h2[1]*100:.1f}% of APAC bookings since July ({h2[0]} of {h2[1]})",
        f"{h1[0]/h1[1]*100:.1f}% in Jan–Jun", f"{dups} duplicate rows removed", f"{fm(pace - ytd)} behind pace", "SYNTHETIC SAMPLE", "No real client, Guidepoint or rate-card data",
        "No Excel or Power Query workbook was made for it", "synthetic contract term"]
for s in must:
    if s not in page:
        fails.append(f"missing on page: {s}")

if fails:
    print("FAILED")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print(f"OK: unit rule on {len(raw)} rows, {len(J['months'])} months x 6 counts, report-month splits and credits, pacing and projection, "
      f"{len(T)+len(R)} trends, {len(claims)} claims, {len(must)} page strings")
