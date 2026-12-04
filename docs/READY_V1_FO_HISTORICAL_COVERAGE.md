# Indian F&O historical coverage inventory — offline only

Stacked on PR #191. This tool reuses the existing single-session local intake
without modifying any trade, broker, strategy, capital or promotion policy.
It counts independently declared expected NIFTY/BANKNIFTY sessions and checks
up to 12 supplied session folders per invocation. The expected schedule is an
operator assertion, not an authenticated NSE calendar. Up to 732 expected
identities are permitted. Each identity is one underlying and IST date.

Keep all manifests, licensed market bytes and provider references in a private
local folder outside GitHub. Each case folder follows
[READY_V1_FO_LOCAL_INTAKE.md](READY_V1_FO_LOCAL_INTAKE.md). Its intake plan must
be named intake.json. Pin the exact bytes of intake.json, followed by its
futures manifest and all options manifests in the same order as the plan.
These are integrity checks, not independent authentication.

Example coverage.json (replace all digest placeholders with real SHA-256
values from the private files; never treat this as historical data):

```json
{
  "schema": "titan.fo.historical-coverage.v1",
  "expected": [
    {"underlying": "NIFTY", "session_date": "2026-11-02"},
    {"underlying": "BANKNIFTY", "session_date": "2026-11-02"}
  ],
  "cases": [{
    "underlying": "NIFTY",
    "session_date": "2026-11-02",
    "directory": "nifty_session",
    "intake_sha256": "REPLACE_WITH_INTAKE_DIGEST",
    "manifest_sha256": ["REPLACE_WITH_FUTURES_DIGEST", "REPLACE_WITH_OPTIONS_DIGEST"]
  }]
}
```

Run from the source checkout:

```sh
python scripts/inspect_fo_historical_coverage.py --root /private/coverage --manifest-sha256 DIGEST
```

Exit 0 means every explicitly listed expected identity passed structural
intake within the batch; exit 2 means incomplete coverage or blocked input.
Missing sessions are reported explicitly per market, not filled or omitted.
For longer histories, partition the declared schedule into bounded batches.
Reports are not aggregated across batches by this tool. The auditor reruns
all case intakes before returning to catch late cooperative source changes.
The underlying intake enforces causal alignment and source checks; the
coverage tool does not assert complete minute grids, independent data rights,
actual historical fills, backtest profitability, paper trading, or live readiness.

The included tests use existing fabricated fixtures, not verified real history.
