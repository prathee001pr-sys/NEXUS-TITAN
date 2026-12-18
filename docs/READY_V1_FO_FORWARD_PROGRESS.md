# Private forward-session progress inventory

This is a read-only collection aid for a predeclared single-market forward
research trial, not a paper execution engine, trading recommendation, or
Stage64 final acceptance. Use separate roots and capital for NIFTY and
BANKNIFTY. No actual account or network access. All times and source claims
are operator assertions, not independently timestamped or authenticated.

In a private folder, create `forward-plan.json` with exactly these keys:

```json
{
  "schema": "titan.fo.forward-session-plan.v1",
  "trial_id": "example-research",
  "strategy_sha256": "REPLACE_WITH_STRATEGY_SOURCE_SHA256",
  "underlying": "NIFTY",
  "declared_at": "2026-12-03T18:00:00+05:30",
  "starting_cash_paise": 1000000,
  "sessions": [
    {"session_date": "2026-12-04", "opens_ist": "09:15", "closes_ist": "15:30"}
  ]
}
```

Dates and amounts above are illustrative. Supply your own explicit,
reviewed exchange calendar and strategy pin before the trial. The program
does not verify the calendar or prove a prospective timestamp. Retain the
plan hash independently. Do not silently modify it during the trial.

Create `forward-index.json` with schema `titan.fo.forward-session-index.v1`,
`plan_sha256` (the plan hash) and `records` (initially an empty array).
For each completed session append an object with `session_date` and
`record_sha256` (hash of that day's claim). Keep previous index pins outside
the editable folder if reviewing a history; the current index is not an
append-only journal.

Each date folder contains `claim.json` and `source.bin` (retained evidence
bytes, not parsed). A fabricated example of the claim:

```json
{
  "schema": "titan.fo.forward-session-claim.v1",
  "plan_sha256": "REPLACE_WITH_PLAN_SHA256",
  "session_date": "2026-12-04",
  "underlying": "NIFTY",
  "observed_at": "2026-12-04T16:00:00+05:30",
  "source_class": "FABRICATED_QA",
  "source_document_sha256": "REPLACE_WITH_SOURCE_SHA256",
  "outcome": "NO_TRADE",
  "no_trade_reason": "NO_SIGNAL",
  "opening_cash_paise": 1000000,
  "closing_cash_paise": 1000000,
  "gross_pnl_paise": 0,
  "fees_paise": 0,
  "closed_trades": 0,
  "risk_breaches": 0,
  "unresolved_orders": 0,
  "unvalued_positions": 0
}
```

For traded days use TRADED, a null no_trade_reason, and positive closed
trade count. Gross P&L is before fees; do not subtract slippage again if
already reflected in the declared fill prices. Cash must reconcile in
integer paise. Other no-trade reasons: RISK_VETO, DATA_UNAVAILABLE and
OPERATOR_PAUSED. Use OPERATOR_DECLARED_PAPER only for actual operator
claims; do not label synthetic data as actual. Never upload these files
or private source evidence to a public repository.

For operator-declared traded claims, set `plan.source_class` to
`OPERATOR_DECLARED_PAPER` when preparing the replay. Set
`replay_evidence_sha256` in the claim to the resulting preparation digest.
Forward replay reconciliation requires the same market, declaration and
preparation digest throughout the cash sequence. Keep fabricated QA in
separate sequences. Source declarations record operator attribution.

```sh
python scripts/inspect_fo_forward_progress.py --root PRIVATE_ROOT --plan-sha256 PLAN_SHA --index-sha256 INDEX_SHA --as-of ISO_TIMESTAMP_WITH_OFFSET
python dist/nexus_titan_fo.pyz forward-progress --root PRIVATE_ROOT --plan-sha256 PLAN_SHA --index-sha256 INDEX_SHA --as-of ISO_TIMESTAMP_WITH_OFFSET
```

Rebuild the portable runner first. Exit 0 is local inventory progress only;
3 requires review (missing due day or unsafe claim); 2 blocks malformed
or changed evidence. Metrics are limited to a contiguous clean flat prefix
and stop at missing or unsafe sessions. A future day is not overdue.
The report does not authorize trading, strategy promotion or production.
No actual forward paper results, signed registration, fills, source
authenticity, risk/capital authority, or deployed dashboard are verified.

A DATA_UNAVAILABLE no-trade claim explicitly requires review and ends the
clean contiguous prefix; it is not counted as verified data coverage.
