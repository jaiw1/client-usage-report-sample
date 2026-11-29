# Sample client usage report (synthetic data)

**Live page: https://jaiw1.github.io/client-usage-report-sample/**

This is a two-page monthly usage report for a **fictional** consulting client, Halden & Rowe Consulting. It covers:

- **Page 1:** whether the client will use its 2026 units, with the pace and projection.
- **Page 2:**
  - completed consultations by team and by region
  - how October's bookings ended (completed, late cancel, early cancel, expert no-show)
  - three takeaways
  - a reconciled October billing summary
- **Expandable notes:** definitions, data-quality issues, a proposed refresh routine with Finance sign-off, and how to reproduce the report.

The page prints as two A4 pages, and the synthetic CSVs can be downloaded.

**Everything is synthetic:** the client, usage, contract terms (units per hour, late-cancel charge, annual allotment) and credits. This is not Guidepoint data or a real rate card. It is built in Python from CSV files. No Excel or Power Query workbook was made.

```bash
python3 scripts/generate.py   # seeded synthetic calls + credit requests (with deliberate Oct data problems)
python3 scripts/build.py      # dedupe -> hold -> aggregate -> reconcile -> render docs/index.html
python3 scripts/verify.py     # recomputes every figure and claim from the raw CSVs; exits 1 on any mismatch
```

Standard-library Python 3.8+.

Jai Wadhwa · jai.w8a@gmail.com
