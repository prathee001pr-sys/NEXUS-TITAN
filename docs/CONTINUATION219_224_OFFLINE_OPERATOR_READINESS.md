# NEXUS TITAN — offline operator release candidate

This is the final continuation-roadmap candidate, not a production release.
Parent corrected Stage218 branch at 96dd1a78; Stage214 725c8b33 is the last
previously verified full CI (5805 passed, 1 skipped, 5 subtests per version).
Stage218 original 8d4e50dd failed recovery regression on all three versions.
The correction normalizes the private SQLite copy to DELETE journal mode,
opens sealed snapshots immutably, and retains checksum, no-overwrite,
sidecar and symlink rejection. The running source ledger remains WAL-aware.
Five new regression cases verify repeated reads, restore, and hostile sidecars.

## Start locally (from the reviewed full repository checkout)

Requires Python 3.11–3.13 on a supported host with a persistent private workspace.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python scripts/run_titan_offline_readiness.py
```

For a full local test plus operator smoke:
```sh
python scripts/run_titan_offline_readiness.py --full
```

The report executes fixed synthetic historical research, manual paper safety,
Python profiling and final offline source/evidence review. Nonzero exit,
timeout, unexpected receipt type or unsupported authority flag blocks the
report. A successful report is LOCAL_SMOKE_PASSED only; it cannot authenticate
GitHub, data licensing, human approval, independent risk, deployment or profitability.
It reports hashes of child output rather than raw logs. Temporary child HOME,
fixed source import path and restricted inherited environment reduce accidental
credential exposure, not a general process sandbox. Default mode does not rerun
the full regression; --full does. A wheel is a library package: the source checkout
is still needed for repository scripts, tests, reports and synthetic sample CSVs.

## Continuation 219–224 acceptance scope

- 219: corrected sealed backup path and dedicated regression tests.
- 220: single-command orchestration reuses existing historical and paper safety flows.
- 221: bounded existing Python profiling in operator smoke, no speedup claim.
- 222: restricted inherited environment, strict report shape, no authority escalation;
  package existing static dashboard assets in wheel.
- 223: fresh wheel installation/import/asset check and actual operator smoke in
  the Python 3.11/3.12/3.13 CI matrix; fourteen runner regression cases.
- 224: documented exact source release-review boundaries and operator instructions.

These are implementation candidates. All exact-head checks must pass before
accepting the stable offline baseline. Do not merge main without owner approval.
No production Rust replacement, risk-cap changes or live/broker permissions.

## Remaining operational acceptance (not solved by more synthetic tests)

1. GitHub metadata reported public repository and unprotected main; owner
   must verify/change privacy and branch rules with explicit approval.
2. Consolidate cumulative PR source and review the exact head.
3. Indian F&O first: licensed point-in-time contract/master, futures/options
   data; verified cost/margin and settlement; real OOS and forward paper trials
   with separate scorecards. The included CSV files are synthetic only.
4. Enforce all-path independent risk/capital and authenticated approval;
   keep production and live orders disabled.
5. Representative host recovery/load, independent security and secret custody.
6. Connect the existing owner-only Android PWA (do not recreate it);
   authenticated data/health/status, logout/revocation, backup and device testing.
7. Crypto after Indian F&O: real data input and mandatory independent risk;
   isolated INR/USDT ledgers. EVOLVE remains proposal-only.
8. Owner-approved release package and actual phone/host installation.

See open issues #131, #134, #135, #136, #137, #142 and #144. Historical issue
descriptions may predate later fixes; close only after current acceptance evidence.


## Ready v1.0: selected F&O lifecycle acceptance

The default operator smoke now has five checks. It includes the fixed
68-case F&O synthetic acceptance suite. Run it directly from the checkout.

```sh
python scripts/run_fo_offline_acceptance.py
```

Requires the full source checkout and installed dev/test dependencies.
The suite exercises fabricated NIFTY/BANKNIFTY CE/PE closed trades, partial
fills, fees, restart, duplicate prevention, protective exits, denied
permissions, missing risk permits, corrupted ledger rejection, per-market
gross commitment, accounting and full-session OOS. Each case must run
and pass, not merely collect or skip. The report retains a local JUnit
digest; it does not assert external CI, global enforcement, licensed market
data, broker reconciliation, real-data paper results or deployment.
No operator capital, provider credentials or real historical data is used.

The fixed cases include local quote replay, partial entry and exit, and zero-cash exits. The receipt checks every selected case and parameter identity. See the [local F&O intake guide](READY_V1_FO_LOCAL_INTAKE.md#replay-one-long-option-against-quoted-depth).


## Combined candidate: expanded 68-case F&O acceptance

The previous 31 fixed cases are retained. The combined branch adds 37
existing regression scenario identities to the same fixed runner:
14 prepared-source/replay and integrity checks, 2 cross-market restart
checks, 11 portfolio quantity/configuration checks, 4 clock/transaction
recovery checks, and 6 read-only selected-account dashboard checks.
The single-command readiness runner requires all 68 identities to pass;
a stale 31-case receipt, skipped case, substitute identity or malformed
receipt is not acceptable. Receipt XML is bounded and UTF-8 only, with
DTD/entity declarations rejected.

These are selected synthetic regression scenarios, not the complete
test suite, an externally authenticated receipt, or real-data trading
acceptance. The exact combined commit must pass hosted regression and
Secret Scan. The existing PWA host attachment, real licensed data,
global risk/capital authority and forward paper-trading trial remain
unverified. No change to risk thresholds, main, or live permission.

## Combined candidate: 103-case acceptance expansion

The previous 68-case combined checkpoint, including the private intake
CLI and monthly descriptive research, passed hosted CI and Secret Scan
at 4cc889310931cf635c591b340d63d215b10e2072 (PR run 47057990325).
The runner now pins 35 additional scenario identities: 8 fixed directional
label diagnostics, 10 independent replay batch cases, 3 private CLI cases,
5 monthly source-profile cases, and 9 numeric/transaction/write hardening
cases. All 103 must pass without missing, substituted or skipped cases.
A stale 31- or 68-case receipt cannot satisfy the current acceptance gate.
The workflow still runs the existing full regression and operator smoke.
No market network request in the added selected tests; all use fabricated
fixtures. No private data, credentials, global risk/capital authority,
real backtest, deployed PWA, strategy promotion or live permission is
certified by this suite. Exact-head CI is required.

## Combined candidate: 127-case acceptance

The previous exact head 275c94479f06b1322606e384c734495a6dceb05a passed
PR regression and Secret Scan (CI 47060140766). The expanded fixed suite
adds 24 scenario identities for serial flat-only cash carry, limits,
open-position rejection, concurrent selected-ledger readers/writers, and
reconciliation of individual modeled fills and fees. Older 103-case
receipts are insufficient. No real trading or portfolio performance is
certified; a successful local smoke remains research-only. Exact-head CI
required. Global multi-ledger risk and deployed owner PWA remain open.

## Combined candidate: 138-case acceptance and private recovery

Previous exact head 9ae113244a75282a5755f3634c83b6f278d9002b passed
push regression on Python 3.11/3.12/3.13 (run 47088267098). This adds
11 mandatory recovery/path safety scenarios. Existing selected book
runtime connections use explicit read-write existing-file mode; only
constructor initialization can create a new DB. Original canonical path
is retained across working-directory changes. Legacy inspect rejects
malformed risk state. A bounded private SQLite backup is verified using
the original book scope and retained digest. Backup is not encrypted;
no overwrite, active restore, new account authorization, cross-ledger
risk or actual host disaster recovery is certified. Exact-head CI required.

## Combined candidate: 145-case recovery acceptance

The 138-case head failed regression on the older Stage82 test expecting a
healthy revision display despite deliberately corrupted risk scope. The
corrected test now asserts blocked public status and independently checks
zero journal mutation; the fail-closed implementation is retained.
Optional AES-256-GCM checkpoint support uses cryptography through the
recovery/dev extra. The 145-case runner adds five encrypted recovery
scenarios and two selected-account restart scenarios. A missing risk row
in an existing signed book (even revision zero) is not reinitialized.
An actual child process exits without commit after modifying local SQLite
rows; reopening must preserve the signed journal and stop state. This is
an uncommitted-transaction process-exit rehearsal, not power-loss or host
disaster recovery. Development extra required for the expanded acceptance.
No active restore, global capital/risk authority, or live trading.
Exact-head CI required.

## Portable combined candidate: 154-case acceptance

Work PR #187 exact head 3aa1fb450411d422ed230bd859b1127ff012bae3
passed all six hosted matrix jobs and full-history credential scans.
This continuation preserves that head and expands mandatory operator
acceptance by nine portable application scenarios, including deterministic
build, isolated executable demo, private end-to-end workflow, notebook
execution and risk-stop handling, private output boundaries, vendor QA,
and linked/nonregular input rejection. The existing full regression and
all five operator checks remain required. A stale 145-case receipt fails.
No live Kaggle deployment, authenticated market data, global capital/risk
control or actual forward paper performance is certified. Exact-head CI
required. No main merge or permission changes.

## Combined candidate: 177-case offline acceptance including agents

The previous portable checkpoint 7278cab288d75f144fc959e26e1ab946ebff0857
passed hosted regression and Secret Scan (PR CI 47096178828). The next
candidate includes 23 additional mandatory test scenarios for approved
ACE workflow integrity, duplicate messages, strict JSON, bounded outputs,
fixed twelve-specialist EVOLVE execution, explicit offline provider mode
and QA claim handling. The complete fixed suite remains required; a
154-case receipt no longer satisfies it. This tests deterministic local
research specialists and fabricated approved runtime tasks, not all
possible or deployed agents, genuine market training, autonomous promotion,
independent owner identity or all-path trading risk. Exact-head CI
required. No main merge or trading permissions changed.

## Combined candidate: 203-case intelligence and ACE scorecard acceptance

Previous 177-case head 6136c73770e97fc5cdaeacb003eb3a724ac2bde1 passed
PR CI 47100224066 and Secret Scan. 26 additional mandatory scenarios
cover symbol alignment, whole-lot and quantity validation, repeated
source labels, contradictory market quality, OHLC and overflow rejection,
and measured local ACE dashboard task accounting. No new order authority,
no global risk cutover, no deployed or trained-agent certification, no
market performance or owner authentication. The selected F&O journal
remains separate from ACE and legacy accounts. A stale 177-case receipt
cannot pass. Exact-head CI required.

## Combined candidate: 217-case data discovery and cooperative recovery acceptance

Previous 203-case head dff3b52b1f8444fdb42473d8f42cb856edb2399c passed
PR CI 47190062849 and Secret Scan. 14 additional mandatory cases cover
structural CE/PE window discovery, absent depth/legs, exact time labels,
bounded portable discovery, stopped-task callback gating, malformed
returned output and persisted inbox integrity. The NSE official sample
was located but download failed; no authentic new market rows verified.
The runtime stop is cooperative, not a process kill or cross-process
lease. No global execution cutover, licensed market evidence, strategy
promotion, deployed agent verification or trading permission is claimed.
Exact-head CI required; stale 203-case receipt rejected.

## Candidate: 239-case acceptance and private reference comparison

Adds 22 mandatory synthetic scenario identities covering closed trade reference
arithmetic, fresh pinned replay, original document digest and multi-session
comparison. The prior 217-case receipt cannot pass. No external source or
transcription authentication, actual fills, licensed data, global risk/capital
control, forward paper trial or live authority is established. Hosted exact-head
CI remains required; parent #188/#189 regression was pending at authoring.

## Candidate: 250-case acceptance and forward progress monitoring

Adds 11 mandatory synthetic scenarios for the private forward evidence
inventory and strengthened Stage64 daily observation coverage and exact
threshold arithmetic. Prior 239-case receipts cannot pass. The plan/calendar,
clock, evidence and daily performance remain operator declarations, not real
forward-trial acceptance. No risk-cap changes, broker access or live permission.

## Candidate: 256-case acceptance and historical coverage

The pinned [historical coverage auditor](READY_V1_FO_HISTORICAL_COVERAGE.md) adds declared session inventory and missing-date reporting, source pin checks, a portable CLI, and six selected synthetic acceptance identities. Real history, authenticated calendar, global risk and forward paper acceptance remain outstanding.

## Candidate: 261-case acceptance and full-session OOS coverage

The historical coverage manifest optionally pins a session-oos profile. Existing Stage59/60/61 validate full declared futures minute grids and fixed session-local directional diagnostics. Missing sessions and zero predictions remain explicit; no real P&L, strategy training or promotion is claimed.

## Candidate: 266-case acceptance and origin-regime diagnostic

Fixed causal five-close regime buckets and review-only weakness labels now reconcile with the session OOS counts, including neutral signals. Per-market pooled counts never authorize promotion or imply returns. See the historical coverage guide. Actual licensed data and learning-loop validation remain outstanding.

## Candidate: 273-case acceptance and weakness review

The weakness-review command creates fixed single-change review hypotheses from a complete discovery cohort and compares them on a strictly later, distinct pinned cohort. Both are re-inspected; no execution, automatic EVOLVE mutation, or promotion is granted. Authentic history and preregistered forward validation remain outstanding.

## Candidate: 279-case acceptance and pinned research registration

Registers candidate lineage and a fixed later session schedule for local evidence review. Schedule substitutions and altered authority claims fail closed. Independent registration timestamps and actual market performance remain unverified.

## Candidate: 284-case acceptance and research history reconstruction

The portable research-memory command rebuilds local review history from pinned registrations and freshly inspected cohorts, denies duplicate registrations and reused validation dates within an index, and records comparison receipts without automatic learning or promotion. Persistent inputs remain operator-owned private files.
