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

## Optional pinned full-session directional research

Add "research_profile": "session-oos" at the top level of coverage.json and
recompute its byte digest before invoking the same command. Each supplied
futures partition must cover 375 one-minute candles across its entire
declared session. Stage59 validates the grid; Stage60 uses the existing fixed
60-bar initial window, 5-bar embargo and eight 30-bar holdouts. Stage61
rechecks evidence. No parameter fitting, cross-session training or options
P&L is performed. The existing structural profile remains the default.

The report shows candidate labels, neutral labels, directional predictions,
correct directions and per-market sample-floor counts. The pooled hit rate
is integer basis points rounded down from total correct / total directional
predictions; a zero denominator yields null. Missing sessions remain exit 2,
including when supplied sessions yield a score. Grid checks are local and
only for inspected futures sessions, not full options coverage or an official
exchange calendar. These diagnostics cannot promote a strategy or authorize
orders. The portable historical-coverage command uses the same implementation.

## Fixed origin-regime weakness review

The session-oos profile includes four diagnostic labels, UP_TREND, DOWN_TREND,
RANGE and FLAT. Each candidate's regime uses only its five completed closes,
ending at the prediction origin. Total absolute price movement of zero means
FLAT; otherwise absolute net movement at least half of total absolute movement
means directional trend. All other windows are RANGE. Targets are used only
for the already existing directional correctness score, not classification.
The fixed five-close and half-efficiency settings are not learned or tuned.

Counts reconcile with the existing Stage60/61 receipt, including neutral
signals, and aggregate by market. Review labels are NO_PREDICTIONS,
INSUFFICIENT_DIAGNOSTIC_SAMPLE (fewer than 30 predictions),
BELOW_HALF_CORRECT_REVIEW (at least 30 predictions and fewer than half correct),
and NO_BELOW_HALF_FLAG (not an approval). These are descriptive review
priorities, not statistical significance or proof of profitability. Repeated
observations can be dependent. This provides evidence for future human or
TITAN EVOLVE research review, not automatic hypothesis generation or training.
No policy, parameters, orders or promotion permission changes. No additional
market data is supplied.

## Weakness-to-hypothesis review on a later cohort

Use two separate private folders containing the existing pinned coverage.json
manifests with research_profile session-oos. Each cohort must cover every
explicitly declared identity. The validation cohort must begin strictly after
the last discovery date, have the same market set, and use distinct source
hashes. These are local checks, not proof of independent sampling or licensing.

```sh
python scripts/review_fo_weakness_hypotheses.py --root /private/review --discovery-directory discovery --discovery-sha256 DISCOVERY_DIGEST
python scripts/review_fo_weakness_hypotheses.py --root /private/review --discovery-directory discovery --discovery-sha256 DISCOVERY_DIGEST --validation-directory validation --validation-sha256 VALIDATION_DIGEST
```

The portable command is weakness-review. A below-half-correct market/regime
with at least 30 discovery predictions proposes one fixed change: abstain in
that regime only. Zero or insufficient predictions produce data-review tasks,
not hypotheses. No parameters are optimized. Every hypothesis has a stable
local digest and records the discovery manifest and counts. Validation compares
unchanged baseline counts against counts with that regime's predictions removed.
It reports retained prediction coverage, not simulated trades, and requires at
least 30 removed and 30 retained predictions before indicating a directional
hit-rate difference. Higher hit rate does not imply profitability or statistically
significant improvement. Candidates never receive approval. Repeated inspection
of validation data, multiple hypotheses, and correlated observations can bias
results. Independently pre-register a future validation plan before inspecting
its data if using this for real research. No automatic EVOLVE policy mutation,
strategy promotion, training, risk change, broker or live authority is added.

## Pinned research registration

The weakness-review command now supports a separate local schedule manifest
with schema titan.fo.registration-schedule.v1 and validation_sessions (1–12
objects containing underlying and session_date). With discovery arguments,
--registration-name schedule.json and --registration-sha256 its exact byte
SHA-256, it outputs a registration JSON containing deterministic candidate
identities, discovery-plan digest and exact later session schedule. Save that
output privately before looking at validation data. For validation, provide
--registration-name registration.json and its new exact byte digest together
with the existing discovery and validation arguments. Any changed candidate
lineage, session substitution, authority field or input digest blocks review.
The code does not establish when a registration was created, whether someone
already saw the later data, or whether the evidence is independently authentic.
Keep an independently timestamped registration for real research. No automatic
training, deployment, strategy promotion, paper order or live trading permission
is added. Existing unregistered diagnostic commands remain research-only.

## Private research experience history

Keep completed registrations and their discovery and validation inputs in separate
private experiment directories. Create a root-level research-memory.json with
schema titan.fo.research-memory-index.v1 and entries (1–4 objects), each having
exactly directory, discovery_directory, discovery_sha256, registration_name,
registration_sha256, validation_directory and validation_sha256. All path names
are plain basenames relative to the appropriate private directory. Each digest
pins the corresponding existing input file. The portable research-memory
command takes --root and --index-sha256 (the exact index byte digest), and an
optional --index basename. It freshly reconstructs every registered review,
rejects duplicate registration IDs and reused declared validation identities,
and rechecks evidence before returning per-candidate comparisons, review counts,
data-review tasks and receipt digests. It does not write or automatically update
a database; preserve the index and input files privately to rebuild the history.
No cross-experiment statistical pooling, learning authority, independent
registration timestamp, source authentication, or financial performance claim.
The inspection is bounded to four experiments; separate indexes do not provide
global deduplication. The local digest is not a signature or proof of chronology.
