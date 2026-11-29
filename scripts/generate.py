"""Generate SYNTHETIC consultation usage for a fictional consulting client.

Nothing here is Guidepoint data, a real client, or a real rate card. The client
("Halden & Rowe Consulting") is made up, and the unit rules below are
illustrative contract terms written for this sample.

Synthetic contract terms (for this sample only):
  completed call   1 unit per hour, billed in half-hour steps, minimum 1 unit
  late cancel      0.5 unit (client cancels under 24 h before the call)
  early cancel     0 units;  expert no-show  0 units
  annual allotment set in report_config.json

October 2026 (the report month) has deliberate data problems for the checks to catch:
  2 duplicated call rows, 4 completed calls whose CRM project has no team,
  1 completed call with 0 minutes logged, and 2 credit requests (1 approved, 1 pending).

Usage: python3 scripts/generate.py
"""
import csv
import math
import os
import random

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = 23
MONTHS = [f"2025-{m:02d}" for m in (11, 12)] + [f"2026-{m:02d}" for m in range(1, 11)]
TEAMS = {  # base monthly bookings, monthly growth
    "Healthcare": (26, 0.045), "TMT": (24, 0.0), "Industrials": (17, 0.0),
    "Consumer": (15, -0.02), "Financial Services": (12, 0.0), "PE Diligence": (9, 0.08),
}
REGIONS = [("Americas", 0.5), ("EMEA", 0.3), ("APAC", 0.2)]


def units_for(minutes):
    return max(1.0, math.ceil(minutes / 30) * 0.5)


def main():
    rng = random.Random(SEED)
    rows, seq = [], 0
    for i, mo in enumerate(MONTHS):
        for team, (base, g) in TEAMS.items():
            n = max(0, round(rng.gauss(base * (1 + g) ** i, 2.0)))
            for _ in range(n):
                region = rng.choices([r for r, _ in REGIONS], [w for _, w in REGIONS])[0]
                # EMEA demand drops from July 2026
                if region == "EMEA" and mo >= "2026-07" and rng.random() < 0.4:
                    continue
                late_p = 0.10 if (region == "APAC" and mo >= "2026-07") else 0.04
                status = rng.choices(["completed", "cancelled_early", "cancelled_late", "expert_no_show"],
                                     [0.84 - late_p, 0.09, late_p, 0.03])[0]
                minutes = rng.choice([30, 45, 60, 60, 60, 75, 90, 120]) if status == "completed" else 0
                seq += 1
                day = rng.randint(1, 28)
                rows.append({"call_id": f"HR-{seq:05d}", "call_date": f"{mo}-{day:02d}", "team": team, "region": region,
                             "crm_project": f"P-{team[:3].upper()}-{rng.randint(100, 140)}", "status": status,
                             "minutes": minutes, "units": units_for(minutes) if status == "completed" else (0.5 if status == "cancelled_late" else 0.0)})
    # deliberate October data problems
    octo = [r for r in rows if r["call_date"].startswith("2026-10") and r["status"] == "completed"]
    for r in octo[3:5]:
        rows.append(dict(r))                                  # duplicated sync rows
    for r in octo[10:14]:
        r["team"] = ""                                        # CRM project with no team mapping
        r["crm_project"] = "P-NEW-" + r["crm_project"][-3:]
    octo[20]["minutes"] = 0                                   # completed but 0 minutes logged
    octo[20]["units"] = 0.0
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    with open(os.path.join(ROOT, "data", "consultations.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["call_date"], r["call_id"])))
    adj = [
        {"adj_id": "CR-1", "month": "2026-10", "team": "Healthcare", "units": -1.5, "reason": "Call quality complaint", "finance_status": "approved"},
        {"adj_id": "CR-2", "month": "2026-10", "team": "TMT", "units": -1.0, "reason": "Expert left early", "finance_status": "pending"},
    ]
    with open(os.path.join(ROOT, "data", "adjustments.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(adj[0]))
        w.writeheader()
        w.writerows(adj)
    print(f"{len(rows)} call rows, {len(adj)} adjustments")


if __name__ == "__main__":
    main()
