# OMEGA: matched specialist performance review

Run `python scripts/run_specialist_performance.py plan.json` to produce a JSON report on stdout; no database, provider, broker, or order submission is used. The existing `SelfAnalysisAgent` also accepts a `specialist_performance_review` payload (call this agent in isolation, not a mixed improvement cycle). This path neither writes shared self-analysis state nor triggers innovation proposals.

The input has exactly `event_definition` (a stable identifier for one predeclared binary outcome), `roles` (2–8 distinct canonical specialist role identifiers), and `events` (up to 10,000). Each event must have `event_id`, `regime`, `predicted_at`, `resolved_at` (timezone-aware ISO timestamps), `outcome` (boolean), `evidence_split` (`OUT_OF_SAMPLE`), and `probabilities` (one numeric probability of that same event per declared role). Example event:

```json
{"event_id":"e-001","regime":"TREND","predicted_at":"2026-01-01T09:15:00+05:30","resolved_at":"2026-01-01T09:16:00+05:30","outcome":true,"evidence_split":"OUT_OF_SAMPLE","probabilities":{"MOMENTUM":0.7,"TREND_REGIME":0.55}}
```

Report includes Brier score, gain relative to fixed neutral 0.5 forecast, expected calibration error, observed frequency and mean forecast, overall and by regime; pairwise loss differences and better/worse/tie event counts use the identical event cohort. At least 30 matched events is the descriptive review gate, separately applied to each regime. Canonical UTC timestamps and sorted input yield an order-independent SHA-256 digest. Duplicate identifiers, unmatched role coverage, overlapping event windows, malformed input, and non-OOS labels are rejected.

This is retrospective review, not training or source authentication. Non-overlap does not establish independence, 30 samples is not proof of significance, and caller-supplied forecast times cannot prove the forecasts were recorded before resolution. A smaller Brier score on this cohort is not proof of profitability or execution quality. No automatic specialist weight change, promotion, risk setting or authorization is possible through this path. Real prospective records and independent review remain necessary.
