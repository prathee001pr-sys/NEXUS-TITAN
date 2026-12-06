# Private multi-session F&O calibration

Use the existing vendor header/row screening and private session intake before
building two separate pinned coverage directories. Each coverage manifest must
use research_profile session-oos, contain complete declared session coverage,
and contain one market only. Each phase needs 2–12 distinct sessions.
Keep files, learning DB, pins and outputs private; never commit them.

Fit schedule (example dates only):
```json
{"schema":"titan.fo.calibration-schedule.v1","validation_sessions":[
 {"underlying":"NIFTY","session_date":"2026-11-04"},
 {"underlying":"NIFTY","session_date":"2026-11-05"}]}
```
```sh
python scripts/fo_runner.py session-calibration fit --root PRIVATE_ROOT --memory PRIVATE_DB --discovery-directory discovery --discovery-sha256 SHA --schedule-name schedule.json --schedule-sha256 SHA
python scripts/fo_runner.py session-calibration evaluate --root PRIVATE_ROOT --memory PRIVATE_DB --validation-directory validation --validation-sha256 SHA --fit-id ID --fit-sha256 SHA
```

The fit learns Laplace-smoothed probabilities of Stage60 directional-call
correctness by regime, with at least 30 discovery calls spanning at least two
discovery sessions per supported regime. New fits pin the selected evaluator
sources and can also pin the exact later coverage manifest through an optional
`validation_coverage_sha256` field in the schedule. Fit requires the digest
only. Keep the later session files outside discovery access.
It does not train the trading decision rule or estimate option profit. Save
the fit pin independently before reviewing the later dates. Evaluation
compares Brier error against frozen pooled and neutral baselines, both per day
and pooled. It also records directional accuracy, signal coverage and regime
counts. A rejected result
is retained. Changed schedules or results cannot replace existing local
receipts. The portable runner supports the same command after rebuilding.

This is retrospective local research unless a genuinely blind schedule and
independent external timestamp are provided outside this tool. Local source
hashes do not authenticate vendors, exchange metadata, licences, label
correctness or unseen-data status. No real data is bundled or fetched.
No weights deployed, orders, promotion or release authorization.

## Cross-batch calibration

Use a complete pinned `session-oos` index for each phase. An index supports
up to 16 batches and 192 declared sessions. Each phase needs at least two
sessions for the selected underlying. Supply the later index digest at fit
and keep its files outside discovery access.

```sh
python scripts/fo_runner.py cross-batch-calibration fit --root DISCOVERY_ROOT --memory PRIVATE_DB --underlying NIFTY --discovery-sha256 DISCOVERY_SHA --holdout-sha256 HOLDOUT_SHA
python scripts/fo_runner.py cross-batch-calibration evaluate --root HOLDOUT_ROOT --memory PRIVATE_DB --holdout-sha256 HOLDOUT_SHA --fit-id FIT_ID --fit-sha256 FIT_SHA
```

Each market has its own fit and result. The evaluator rejects repeated
normalized futures closes within each market, including re-encoded and
re-dated copies. Store both phase receipts privately. The holdout digest
establishes local file identity. Independent custody and timestamps require
external evidence.

Stored cross-batch fits are also checked for exact schema, bounded sample counts,
regime support, chronology, unique source pins, pooled probability consistency and
no-authority flags before holdout evaluation. A locally recomputed content hash
alone does not authenticate a fit. The evaluator source pin changes with this
revision; earlier frozen fits remain archival and cannot be evaluated with a
changed evaluator.

From the holdout-consumption register revision onward, each evaluation atomically
records its result and exclusive per-market session-date and normalized-price
keys in the same local LearningStore. Rejected and insufficient evaluations
consume these keys too. Exact replay is idempotent; conflicting new campaigns
are refused. This is a prospective local registry, not a migration of older
receipts or a guarantee of independent custody across databases.

Cross-batch calibration v2 requires one declared dataset class throughout each
selected market's discovery and holdout. The portable runner derives the class
from the pinned futures and options manifests and records it in both receipts.
A licensed-history declaration still requires independent rights and source
verification. Within one learning database, discovery also checks earlier
holdouts, and holdouts check earlier discovery. The check covers the market date
and normalized futures closes, including archived cross-batch receipts. Keep
earlier fits with their original evaluator when reproducing them.
