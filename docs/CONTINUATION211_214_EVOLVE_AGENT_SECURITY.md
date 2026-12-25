# Continuations 211–214 — EVOLVE, agent and local evidence security

Last fully verified ancestor `723d20bc` (Stage206): push/PR CI and credential scans green; 5743 passed, 1 skipped, 5 subtests recorded in Python 3.11 job 143697091171. Stage210 `05de3d74` failed all three Python versions: repeating average-price precision mismatch caused partial-fill fee rejection and two strict group failures. Corrected fee validation and capacity arithmetic to match fixed precision 50, without relaxing the original test; four added precision regressions. Corrected parent `2c2cea0f` requires full exact-head verification.

- 211: reject hidden/control text in candidate descriptions, reviewer alias collisions and nonliteral autonomy requests.
- 212: require runtime registry specification, version and approver to match its local approved creation record. This is local consistency only; coordinated tampering, external identity and atomic revocation remain unverified.
- 213: reject malformed holdout timezone conversions without escaping the review boundary; no loss cap changes.
- 214: reject integer/float coercion of replayed NO-GO receipt flags and counts; keep all authority flags denied.

27 focused cases plus strict group. No main merge, risk-cap changes, generated code execution, broker access, live trading or promotion. Existing skip remains visible. Fixed precision numerical representation changes require downstream regression checks. Continuation numbers are a roadmap proxy, not production readiness.
