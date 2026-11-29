"""Build the monthly usage report from the synthetic CSVs.

Steps: load -> drop duplicate call_ids -> hold calls that can't be billed yet -> aggregate
-> reconcile -> write results/metrics.json and docs/index.html (+ CSV downloads).
scripts/verify.py recomputes everything separately. Usage: python3 scripts/build.py
"""
import csv
import html
import json
import os
import shutil
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "report_config.json")))
RM, YEAR, ALLOT = CFG["report_month"], CFG["contract_year"], CFG["annual_allotment_units"]
TEAMS = ["Healthcare", "TMT", "Industrials", "Consumer", "Financial Services", "PE Diligence"]
REGIONS = ["Americas", "EMEA", "APAC"]
STAT = ["completed", "cancelled_late", "cancelled_early", "expert_no_show"]
E = html.escape


def load():
    raw = list(csv.DictReader(open(os.path.join(ROOT, "data", "consultations.csv"))))
    adj = list(csv.DictReader(open(os.path.join(ROOT, "data", "adjustments.csv"))))
    seen, calls, dups = set(), [], []
    for r in raw:
        if r["call_id"] in seen:
            dups.append(r["call_id"])
            continue
        seen.add(r["call_id"])
        r["units"], r["minutes"] = float(r["units"]), int(r["minutes"])
        r["month"] = r["call_date"][:7]
        r["held"] = r["status"] == "completed" and r["minutes"] == 0      # can't bill without minutes
        r["team_out"] = r["team"] or "Unmapped"
        calls.append(r)
    for a in adj:
        a["units"] = float(a["units"])
    return raw, calls, dups, adj


def metrics():
    raw, calls, dups, adj = load()
    months = sorted({c["month"] for c in calls})
    M = {m: defaultdict(float) for m in months}
    for c in calls:
        m = M[c["month"]]
        m["booked"] += 1
        m[c["status"]] += 1
        if not c["held"]:
            m["usage_units"] += c["units"]
        m["held"] += c["held"]
    for m in M.values():
        m["completion_pct"] = round(100 * m["completed"] / m["booked"], 1)
        m["late_cancel_pct"] = round(100 * m["cancelled_late"] / m["booked"], 1)
    approved = sum(a["units"] for a in adj if a["month"] == RM and a["finance_status"] == "approved")
    pending = [a for a in adj if a["month"] == RM and a["finance_status"] == "pending"]
    ytd_months = [m for m in months if m.startswith(YEAR) and m <= RM]
    # billable = usage after approved credits; credits only exist for the report month here
    billable = {m: M[m]["usage_units"] + (approved if m == RM else 0.0) for m in months}
    ytd = sum(billable[m] for m in ytd_months)
    n_months = int(RM[-2:])
    pace = ALLOT * n_months / 12
    rr_months = ytd_months[-CFG["run_rate_months"]:]
    run_rate = sum(billable[m] for m in rr_months) / len(rr_months)
    projected = ytd + run_rate * (12 - n_months)
    # report-month breakdowns (usage before credits)
    rmc = [c for c in calls if c["month"] == RM]
    by_team = {t: sum(c["units"] for c in rmc if c["team_out"] == t and not c["held"]) for t in TEAMS + ["Unmapped"]}
    by_region = {r: sum(c["units"] for c in rmc if c["region"] == r and not c["held"]) for r in REGIONS}
    team_month = {t: [sum(1 for c in calls if c["month"] == m and c["team"] == t and c["status"] == "completed") for m in months] for t in TEAMS}
    def win(vals, a, b):
        return sum(vals[a:b])
    # last 3 months (Aug-Oct) vs previous 3 (May-Jul), completed consultations; Unmapped Oct calls belong to no team
    team_trend = {t: (win(team_month[t], -3, None), win(team_month[t], -6, -3)) for t in TEAMS}
    region_month = {r: [sum(1 for c in calls if c["month"] == m and c["region"] == r and c["status"] == "completed") for m in months] for r in REGIONS}
    region_trend = {r: (win(region_month[r], -3, None), win(region_month[r], -6, -3)) for r in REGIONS}
    apac_late = {m: (sum(1 for c in calls if c["month"] == m and c["region"] == "APAC" and c["status"] == "cancelled_late"),
                     sum(1 for c in calls if c["month"] == m and c["region"] == "APAC")) for m in months}
    def late_rate(ms):
        a = sum(apac_late[m][0] for m in ms); b = sum(apac_late[m][1] for m in ms)
        return round(100 * a / b, 1), a, b
    apac_h1 = late_rate([m for m in months if "2026-01" <= m <= "2026-06"])
    apac_h2 = late_rate([m for m in months if "2026-07" <= m <= RM])
    held_calls = [c["call_id"] for c in rmc if c["held"]]
    unmapped = [c for c in rmc if c["team_out"] == "Unmapped"]
    out = {
        "client": CFG["client"], "report_month": RM, "allotment": ALLOT, "months": months,
        "monthly": {m: dict(M[m]) for m in months}, "billable": billable,
        "ytd_units": ytd, "pace_units": pace, "pace_pct": round(100 * ytd / pace, 1),
        "run_rate": run_rate, "projected": projected, "shortfall": ALLOT - projected,
        "rm": {"booked": M[RM]["booked"], "completed": M[RM]["completed"], "cancelled_late": M[RM]["cancelled_late"],
               "cancelled_early": M[RM]["cancelled_early"], "expert_no_show": M[RM]["expert_no_show"],
               "usage_units": M[RM]["usage_units"], "approved_credits": approved, "billable_units": billable[RM],
               "pending_credits": [{k: a[k] for k in ("adj_id", "team", "units", "reason")} for a in pending]},
        "by_team": by_team, "by_region": by_region, "team_month": team_month, "team_trend": team_trend,
        "region_trend": region_trend, "apac_late_h1": apac_h1, "apac_late_h2": apac_h2,
        "dq": {"raw_rows": len(raw), "duplicates_removed": len(dups), "duplicate_ids": dups, "distinct_calls": len(calls),
               "held_zero_minutes": held_calls, "held_unit_if_confirmed": 1.0 * len(held_calls),
               "unmapped_calls": len(unmapped), "unmapped_units": sum(c["units"] for c in unmapped if not c["held"]),
               "unmapped_projects": sorted({c["crm_project"] for c in unmapped})},
    }
    # reconciliation: must all be zero
    rec = {
        "team_sum_vs_usage": round(sum(by_team.values()) - M[RM]["usage_units"], 6),
        "region_sum_vs_usage": round(sum(by_region.values()) - M[RM]["usage_units"], 6),
        "status_sum_vs_booked": max(abs(M[m]["booked"] - sum(M[m][s] for s in STAT)) for m in months),
        "billable_vs_usage_plus_credits": round(billable[RM] - (M[RM]["usage_units"] + approved), 6),
        "ytd_vs_month_sum": round(ytd - sum(billable[m] for m in ytd_months), 6),
        "rows_vs_distinct_plus_dups": len(raw) - len(calls) - len(dups),
    }
    out["reconciliation"] = rec
    if any(v != 0 for v in rec.values()):
        sys.exit(f"reconciliation failed: {rec}")
    return out


def fmt(u):
    return f"{u:,.1f}".rstrip("0").rstrip(".") if u % 1 else f"{u:,.0f}"


def pace_chart(D):
    ms = [m for m in D["months"] if m.startswith(YEAR)]
    VW, VH, L, R, T, B = 400, 250, 40, 12, 22, 32
    full = [f"{YEAR}-{i:02d}" for i in range(1, 13)]
    x = {m: L + i * (VW - L - R) / 11 for i, m in enumerate(full)}
    top = 1600
    def y(v): return T + (VH - T - B) * (1 - v / top)
    o = [f'<svg viewBox="0 0 {VW} {VH}" class="pace" role="img" aria-label="Cumulative billable units in {YEAR} against the even pace to the {ALLOT:,}-unit allotment, with a run-rate projection to December.">']
    for g in (0, 500, 1000, 1500):
        o.append(f'<line x1="{L}" x2="{VW-R}" y1="{y(g):.1f}" y2="{y(g):.1f}" class="grid"/><text x="{L-6}" y="{y(g)+4:.1f}" class="ax" text-anchor="end">{g:,}</text>')
    for i, m in enumerate(full):
        if i % 3 == 0 or i == 11:
            o.append(f'<text x="{x[m]:.1f}" y="{VH-B+17}" class="ax" text-anchor="middle">{["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][i]}</text>')
    # even pace line from 0 (start of Jan) to allotment (end of Dec): plotted at month ends
    o.append(f'<line x1="{x[full[0]]:.1f}" y1="{y(ALLOT/12):.1f}" x2="{x[full[-1]]:.1f}" y2="{y(ALLOT):.1f}" class="paceline"/>')
    o.append(f'<text x="{x[full[-1]]:.1f}" y="{y(ALLOT)-8:.1f}" class="lab mut" text-anchor="end">{ALLOT:,} allotment</text>')
    cum, pts = 0, []
    for m in ms:
        cum += D["billable"][m]
        pts.append((x[m], y(cum)))
    o.append('<polyline points="' + " ".join(f"{a:.1f},{b:.1f}" for a, b in pts) + '" class="actual"/>')
    for a, b in pts:
        o.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="2.6" class="dot"/>')
    lx, ly = pts[-1]
    o.append(f'<line x1="{lx:.1f}" y1="{ly:.1f}" x2="{x[full[-1]]:.1f}" y2="{y(D["projected"]):.1f}" class="proj"/>')
    o.append(f'<text x="{x[full[-1]]:.1f}" y="{y(D["projected"])+20:.1f}" class="lab acc" text-anchor="end">{fmt(round(D["projected"]))}</text>'
             f'<text x="{x[full[-1]]:.1f}" y="{y(D["projected"])+34:.1f}" class="lab acc sm" text-anchor="end">projected</text>')
    o.append(f'<text x="{lx+6:.1f}" y="{ly+22:.1f}" class="lab">{fmt(D["ytd_units"])}</text><text x="{lx+6:.1f}" y="{ly+36:.1f}" class="lab sm">used</text>')
    # bracket at the report month between actual and even pace
    py = y(D["pace_units"])
    o.append(f'<line x1="{lx-7:.1f}" x2="{lx-7:.1f}" y1="{py:.1f}" y2="{ly:.1f}" class="gap"/><line x1="{lx-11:.1f}" x2="{lx-3:.1f}" y1="{py:.1f}" y2="{py:.1f}" class="gap"/>')
    o.append(f'<text x="{lx-14:.1f}" y="{(py+ly)/2-10:.1f}" class="lab warn" text-anchor="end">{fmt(D["pace_units"]-D["ytd_units"])} behind pace</text>')
    o.append("</svg>")
    return "".join(o)


def team_rows(D):
    out = []
    mx = max(max(v) for v in D["team_month"].values())
    for t in sorted(TEAMS, key=lambda t: -D["team_trend"][t][0]):
        vals = D["team_month"][t]
        now, prev = D["team_trend"][t]
        ch = (now / prev - 1) * 100 if prev else 0
        bars = "".join(f'<i style="height:{max(2, v / mx * 100):.0f}%" title="{D["months"][j]}: {v}"></i>' for j, v in enumerate(vals))
        cls = "up" if ch >= 10 else ("down" if ch <= -10 else "")
        out.append(f'<tr><th scope=row>{E(t)}</th><td><span class="spark">{bars}</span></td><td class=num>{now}</td><td class="num {cls}">{ch:+.0f}%</td><td class=num>{fmt(D["by_team"][t])}</td></tr>')
    out.append(f'<tr class=flag><th scope=row>Unmapped (CRM)</th><td class=note>{D["dq"]["unmapped_calls"]} Oct calls, project not linked to a team</td><td class=num>–</td><td class=num>–</td><td class=num>{fmt(D["by_team"]["Unmapped"])}</td></tr>')
    return "".join(out)


def render(D):
    rm = D["rm"]
    rt = D["region_trend"]
    h1, h2 = D["apac_late_h1"], D["apac_late_h2"]
    tt = D["team_trend"]
    hc, pe, tm = tt["Healthcare"], tt["PE Diligence"], tt["TMT"]
    em = rt["EMEA"]
    pend = D["rm"]["pending_credits"]
    region_rows = "".join(
        f'<tr><th scope=row>{r}</th><td class=num>{fmt(D["by_region"][r])}</td><td class=num>{rt[r][0]}</td><td class="num {"down" if rt[r][0] < rt[r][1]*0.9 else ""}">{(rt[r][0]/rt[r][1]-1)*100:+.0f}%</td></tr>' for r in REGIONS)
    status_bar = "".join(
        f'<span class="sb {s}" style="width:{rm[s]/rm["booked"]*100:.1f}%"></span>' for s in STAT)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sample client usage report · synthetic</title>
<meta name="description" content="A two-page sample monthly usage report for a fictional consulting client, built from synthetic data with reconciled totals.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Source+Serif+4:opsz,wght@8..60,600&family=Inter+Tight:wght@400;600&family=Roboto+Mono:wght@400;500&display=swap">
<style>
/* Direction: a client-facing monthly statement. Serif headings, plain tables, teal for usage, grey for pace. Prints as two A4 pages. */
:root{{
  --bg:#eceeed; --paper:#ffffff; --ink:#15202b; --ink-2:#5b6670; --rule:#d8dddb; --acc:#0f6e6e; --acc-2:#9cc7c4; --warn:#a4501b; --warn-bg:#fbefe6;
  --serif:"Source Serif 4",Georgia,serif; --sans:"Inter Tight",-apple-system,"Segoe UI",Roboto,sans-serif; --mono:"Roboto Mono",ui-monospace,Menlo,monospace;
  color-scheme:light;
}}
*{{box-sizing:border-box}}
html{{-webkit-text-size-adjust:100%}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 var(--sans)}}
.sheet{{background:var(--paper);max-width:62rem;margin:1rem auto;padding:1.4rem 2rem 1.6rem}}
.synth{{font-family:var(--mono);font-size:.72rem;color:var(--warn);margin:0 0 .9rem;padding-bottom:.6rem;border-bottom:1px solid var(--rule);display:flex;justify-content:space-between;gap:1rem;flex-wrap:wrap}}
.synth span{{color:var(--ink-2)}}
.tools{{display:flex;gap:1rem;font-size:.8rem}}
.tools a,.tools button{{font:inherit;color:var(--acc);background:none;border:0;padding:0;cursor:pointer;text-decoration:underline;text-underline-offset:2px}}
.kick{{font-family:var(--mono);font-size:.74rem;color:var(--ink-2)}}
h1{{font-family:var(--serif);font-weight:600;font-size:2rem;line-height:1.12;margin:.25rem 0 .5rem;max-width:26ch}}
h2{{font-family:var(--serif);font-weight:600;font-size:1.15rem;margin:0 0 .4rem}}
.hero{{display:grid;grid-template-columns:1fr;gap:1rem 2.5rem;align-items:start}}
@media(min-width:860px){{.hero{{grid-template-columns:3fr 2fr}}}}
.pace{{width:100%;height:auto;display:block;max-width:560px;font-family:var(--sans)}}
.pace .grid{{stroke:var(--rule)}} .pace .ax{{font-size:11.5px;fill:var(--ink-2)}}
.pace .paceline{{stroke:var(--ink-2);stroke-width:1.6;stroke-dasharray:5 4}}
.pace .actual{{fill:none;stroke:var(--acc);stroke-width:3}} .pace .dot{{fill:var(--acc)}}
.pace .proj{{stroke:var(--acc);stroke-width:2;stroke-dasharray:2 4}}
.pace .lab{{font-size:12.5px;font-weight:600;fill:var(--ink);paint-order:stroke;stroke:#fff;stroke-width:3px}} .pace .lab.mut{{fill:var(--ink-2);font-weight:400}} .pace .lab.acc{{fill:var(--acc)}} .pace .lab.warn{{fill:var(--warn)}} .pace .lab.sm{{font-size:11px;font-weight:400}} .pace .gap{{stroke:var(--warn);stroke-width:2}}
.big{{display:grid;grid-template-columns:repeat(3,1fr);gap:.6rem;margin:.3rem 0 .8rem}}
.big div{{border-top:3px solid var(--acc);padding-top:.3rem}} .big div.g{{border-color:var(--ink-2)}}
.big b{{display:block;font-family:var(--serif);font-size:1.45rem;line-height:1.1}}
.big span{{font-size:.76rem;color:var(--ink-2);line-height:1.25;display:block}}
.take{{font-size:1rem;line-height:1.45;border-left:4px solid var(--acc);padding-left:.8rem;margin:0}}
.cap{{font-size:.78rem;color:var(--ink-2);margin:.2rem 0 0}}
.cols{{display:grid;grid-template-columns:1fr;gap:1.4rem 2.5rem}}
@media(min-width:860px){{.cols{{grid-template-columns:1.25fr 1fr}}}}
table{{border-collapse:collapse;width:100%}}
th,td{{text-align:left;vertical-align:middle;padding:.38rem .45rem;border-bottom:1px solid var(--rule);font-size:.88rem}}
thead th{{font-size:.7rem;font-weight:600;color:var(--ink-2);border-bottom:1.5px solid var(--ink);white-space:nowrap}}
tbody th{{font-weight:600}}
.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
.up{{color:var(--acc);font-weight:600}} .down{{color:var(--warn);font-weight:600}}
tr.flag th,tr.flag td{{background:var(--warn-bg)}}
.spark{{display:inline-flex;align-items:flex-end;gap:2px;height:24px;width:96px}}
.spark i{{display:block;flex:1;background:var(--acc-2)}} .spark i:nth-last-child(-n+3){{background:var(--acc)}}
.status{{display:flex;height:16px;margin:.4rem 0 .3rem}}
.sb.completed{{background:var(--acc)}} .sb.cancelled_late{{background:var(--warn)}} .sb.cancelled_early{{background:#c9cfd2}} .sb.expert_no_show{{background:#8e979e}}
.key{{font-size:.76rem;color:var(--ink-2);display:flex;flex-wrap:wrap;gap:.2rem .9rem}}
.key i{{display:inline-block;width:10px;height:10px;margin-right:.3rem;vertical-align:-1px}}
ol.tk{{margin:.3rem 0 0;padding-left:1.2rem}} ol.tk li{{margin:.4rem 0}}
.recon td:last-child{{font-family:var(--mono);font-size:.78rem}}
.note{{font-size:.82rem;color:var(--ink-2)}}
.pg{{font-family:var(--mono);font-size:.7rem;color:var(--ink-2);text-align:right;margin:.8rem 0 0}}
.scroll{{overflow-x:auto}}
details{{border-top:1px solid var(--rule)}} details:last-of-type{{border-bottom:1px solid var(--rule)}}
summary{{cursor:pointer;padding:.8rem 0;font-weight:600;list-style:none;display:flex;justify-content:space-between;gap:1rem}}
summary::-webkit-details-marker{{display:none}}
summary::after{{content:"+";font-family:var(--mono);color:var(--ink-2)}}
details[open] summary::after{{content:"−"}}
summary small{{font-weight:400;color:var(--ink-2);margin-left:.5rem}}
summary:focus-visible{{outline:2px solid var(--acc);outline-offset:2px}}
.in{{padding:0 0 1.1rem}} .in p{{margin:.4rem 0 0}} ul{{margin:.4rem 0 0;padding-left:1.15rem}} li{{margin:.2rem 0}}
code{{font-family:var(--mono);font-size:.82em}}
pre{{font-family:var(--mono);font-size:.76rem;background:#f3f5f4;padding:.7rem .8rem;overflow-x:auto}}
footer{{max-width:62rem;margin:0 auto;padding:.5rem 2rem 2rem;font-size:.8rem;color:var(--ink-2)}}
a{{color:var(--acc);text-underline-offset:2px}}
@media(max-width:600px){{
  body{{font-size:14.5px}} .sheet{{padding:1rem 1rem 1.2rem;margin:.5rem 0}} footer{{padding:.5rem 1rem 1.5rem}}
  h1{{font-size:1.5rem}} .big b{{font-size:1.2rem}} .take{{font-size:.94rem}}
  .spark{{width:64px}}
}}
@media print{{
  @page{{size:A4 portrait;margin:12mm}}
  body{{background:#fff;font-size:11px}} .sheet{{margin:0;padding:0;max-width:none;page-break-after:always}}
  .tools,.more,footer{{display:none}} .hero{{grid-template-columns:3fr 2fr}} .cols{{grid-template-columns:1.25fr 1fr}}
}}
</style>
</head>
<body>
<main>
<section class="sheet" aria-label="Page 1: summary">
  <p class="synth"><span><b style="color:var(--warn)">SYNTHETIC SAMPLE</b> · fictional client, made-up usage and contract terms. No real client, Guidepoint or rate-card data.</span>
    <span class="tools"><button type="button" onclick="window.print()">Print (2 pages)</button><a href="consultations.csv" download>Data (CSV)</a></span></p>
  <div class="kick">Monthly usage report · {E(D['client'])} · October 2026</div>
  <h1>Will Halden &amp; Rowe use its 2026 units?</h1>
  <div class="hero">
    <figure style="margin:0">
      {pace_chart(D)}
      <p class="cap">Cumulative billable units in 2026. The dashed grey line is an even pace to the {ALLOT:,}-unit allotment. The dotted teal line projects the last {CFG['run_rate_months']} months' average.</p>
    </figure>
    <div>
      <div class="big">
        <div><b>{D['pace_pct']:.0f}%</b><span>of even pace ({fmt(D['ytd_units'])} of {fmt(D['pace_units'])})</span></div>
        <div><b>{fmt(round(D['projected']))}</b><span>projected by Dec at run rate</span></div>
        <div class="g"><b>{fmt(round(D['shortfall']))}</b><span>units likely unused</span></div>
      </div>
      <p class="take"><b>Takeaway:</b> usage is slightly behind pace. Growth in Healthcare and PE Diligence hasn't made up for lower TMT and EMEA usage since July. Unless usage picks up, about {fmt(round(D['shortfall']))} units go unused. That's worth raising at the Q4 account review.</p>
    </div>
  </div>
  <p class="pg">Page 1 of 2</p>
</section>

<section class="sheet" aria-label="Page 2: where usage comes from">
  <p class="synth"><span><b style="color:var(--warn)">SYNTHETIC SAMPLE</b> · fictional client and data</span><span>Page 2 of 2</span></p>
  <div class="cols">
    <div>
      <h2>Completed consultations by team</h2>
      <div class="scroll"><table>
        <thead><tr><th>Team</th><th>Nov–Oct</th><th class=num>Aug–Oct</th><th class=num>vs May–Jul</th><th class=num>Oct units</th></tr></thead>
        <tbody>{team_rows(D)}</tbody>
      </table></div>
      <p class="cap">Bars show completed calls per month, with the last 3 months darker. Units are October usage before credits.</p>
    </div>
    <div>
      <h2>October bookings, by outcome</h2>
      <div class="status" role="img" aria-label="{int(rm['booked'])} booked: {int(rm['completed'])} completed, {int(rm['cancelled_late'])} late cancels, {int(rm['cancelled_early'])} early cancels, {int(rm['expert_no_show'])} expert no-shows">{status_bar}</div>
      <div class="key"><span><i style="background:var(--acc)"></i>{int(rm['completed'])} completed</span><span><i style="background:var(--warn)"></i>{int(rm['cancelled_late'])} late cancel</span><span><i style="background:#c9cfd2"></i>{int(rm['cancelled_early'])} early cancel</span><span><i style="background:#8e979e"></i>{int(rm['expert_no_show'])} expert no-show</span></div>
      <p class="note">{int(rm['booked'])} calls booked for October. Only completed calls and late cancels use units.</p>
      <h2 style="margin-top:1rem">By region</h2>
      <table>
        <thead><tr><th>Region</th><th class=num>Oct units</th><th class=num>Aug–Oct calls</th><th class=num>vs May–Jul</th></tr></thead>
        <tbody>{region_rows}</tbody>
      </table>
    </div>
  </div>

  <div class="cols" style="margin-top:1.2rem">
    <div>
      <h2>Three takeaways</h2>
      <ol class="tk">
        <li><b>The mix is shifting</b>: Healthcare and PE Diligence grew {(hc[0]/hc[1]-1)*100:.0f}% and {(pe[0]/pe[1]-1)*100:.0f}% in Aug–Oct against May–Jul, while TMT fell {(1-tm[0]/tm[1])*100:.0f}% ({tm[0]} vs {tm[1]} completed calls).</li>
        <li><b>EMEA has slowed</b>: {em[0]} completed calls in Aug–Oct against {em[1]} in May–Jul ({(em[0]/em[1]-1)*100:+.0f}%). Worth asking the EMEA leads whether projects moved or ended.</li>
        <li><b>APAC late cancels doubled</b>: {h2[0]:.1f}% of APAC bookings since July ({h2[1]} of {h2[2]}), against {h1[0]:.1f}% in Jan–Jun. They use units without delivering a call. A scheduling reminder could help.</li>
      </ol>
    </div>
    <div>
      <h2>October, reconciled</h2>
      <table class="recon">
        <tbody>
          <tr><th scope=row>Usage units (completed + late cancels)</th><td class=num>{fmt(rm['usage_units'])}</td><td>= teams = regions</td></tr>
          <tr><th scope=row>Approved credits</th><td class=num>{fmt(rm['approved_credits'])}</td><td>CR-1</td></tr>
          <tr><th scope=row>Billable units</th><td class=num><b>{fmt(rm['billable_units'])}</b></td><td>to Finance</td></tr>
          <tr><th scope=row>Pending credit (not applied)</th><td class=num>{fmt(sum(p['units'] for p in pend))}</td><td>{', '.join(p['adj_id'] for p in pend)}</td></tr>
          <tr><th scope=row>Held: completed, 0 min logged</th><td class=num>{len(D['dq']['held_zero_minutes'])} call</td><td>+{fmt(D['dq']['held_unit_if_confirmed'])} if confirmed</td></tr>
        </tbody>
      </table>
      <p class="note">Before totals: {D['dq']['duplicates_removed']} duplicate rows removed ({D['dq']['raw_rows']:,} rows → {D['dq']['distinct_calls']:,} calls).</p>
    </div>
  </div>
  <p class="pg">Page 2 of 2</p>
</section>

<section class="sheet more" aria-label="Notes">
  <details>
    <summary><span>Definitions<small>units, statuses, denominators</small></span></summary>
    <div class="in"><ul>
      <li><b>Booked</b>: every distinct call with a call date in the month, whatever its outcome.</li>
      <li><b>Completed</b>: the call happened. Units: 1 per hour in half-hour steps, minimum 1 (<b>synthetic contract term</b>).</li>
      <li><b>Late cancel</b>: the client cancelled under 24 h before the call. 0.5 unit (synthetic term). <b>Early cancel</b> and <b>expert no-show</b>: 0 units.</li>
      <li><b>Usage units</b> = completed units + late-cancel units. <b>Billable units</b> = usage units + Finance-approved credits.</li>
      <li><b>Even pace</b> = allotment × months elapsed ÷ 12. <b>Projection</b> = units to date + last 3 months' average × months left.</li>
      <li>Team and region trends count <b>completed calls</b>, not units, so a long call doesn't look like extra demand.</li>
    </ul></div>
  </details>
  <details>
    <summary><span>Data quality this month<small>what was fixed or held</small></span></summary>
    <div class="in"><ul>
      <li><b>{D['dq']['duplicates_removed']} duplicate call rows</b> ({', '.join(D['dq']['duplicate_ids'])}) from a CRM re-sync were removed before any total.</li>
      <li><b>{D['dq']['unmapped_calls']} October calls</b> sit on CRM projects not linked to a team ({', '.join(D['dq']['unmapped_projects'])}). They are billed ({fmt(D['dq']['unmapped_units'])} units) and shown as "Unmapped" until the account team fixes the mapping.</li>
      <li><b>{len(D['dq']['held_zero_minutes'])} completed call with 0 minutes</b> ({', '.join(D['dq']['held_zero_minutes'])}) is held out of billing until the duration is confirmed.</li>
      <li><b>Credit {', '.join(p['adj_id'] for p in pend)}</b> ({', '.join(p['reason'] for p in pend)}) is pending Finance approval, so it isn't applied.</li>
    </ul></div>
  </details>
  <details>
    <summary><span>Monthly refresh and Finance sign-off<small>proposed routine</small></span></summary>
    <div class="in"><ol class="tk">
      <li>Pull the month's calls and credit requests once the month has closed. Remove duplicate call IDs.</li>
      <li>Run the checks: teams and regions add up to usage, outcomes add up to bookings, and months add up to year to date. Anything that doesn't tie stops the refresh.</li>
      <li>List held calls, unmapped projects and pending credits for the account team.</li>
      <li>Send billable units with the exceptions list to Finance. The invoice goes only after approval.</li>
      <li>Publish this report to the client after sign-off. Unapproved credits are never shown as applied.</li>
    </ol>
    <p class="note">The steps are a proposal. This sample is built in Python from CSV files. No Excel or Power Query workbook was made for it.</p></div>
  </details>
  <details>
    <summary><span>How it's built and checked<small>reproducible</small></span></summary>
    <div class="in">
<pre>python3 scripts/generate.py   # synthetic calls + credit requests (seed 23)
python3 scripts/build.py      # dedupe, hold, aggregate, reconcile, render
python3 scripts/verify.py     # recomputes every figure separately; exits 1 on any mismatch</pre>
      <p class="note">Code and data: <a href="https://github.com/jaiw1/client-usage-report-sample">github.com/jaiw1/client-usage-report-sample</a>. Downloads: <a href="consultations.csv" download>consultations.csv</a>, <a href="adjustments.csv" download>adjustments.csv</a>.</p>
    </div>
  </details>
</section>
</main>
<footer>
  <p>Work sample by Jai Wadhwa · <a href="mailto:jai.w8a@gmail.com">jai.w8a@gmail.com</a>. The client, usage, contract terms and credits are all synthetic. Not affiliated with Guidepoint, and no real client or company data was used.</p>
</footer>
</body>
</html>
"""


def main():
    D = metrics()
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    json.dump(D, open(os.path.join(ROOT, "results", "metrics.json"), "w"), indent=1)
    open(os.path.join(ROOT, "docs", "index.html"), "w").write(render(D))
    for f in ("consultations.csv", "adjustments.csv"):
        shutil.copy(os.path.join(ROOT, "data", f), os.path.join(ROOT, "docs", f))
    print(f"built: YTD {D['ytd_units']} pace {D['pace_pct']}% projected {D['projected']:.1f} shortfall {D['shortfall']:.1f}")
    print("teams", D["team_trend"], "regions", D["region_trend"], "apac", D["apac_late_h1"], D["apac_late_h2"])
    print("rm", D["rm"], "dq", {k: v for k, v in D["dq"].items() if k != 'duplicate_ids'})


if __name__ == "__main__":
    main()
