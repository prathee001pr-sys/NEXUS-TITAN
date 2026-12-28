# Stages 326–333: paper-only research and full-session preparation

Parent: stage 325 / PR 303 / fa26da342a0d234a4ac9db91d6a0fad52edd2100.

Owner screenshot, 28 Dec 2026 12:43 IST, from installed paper325:
three partial days, ten closed trades, 3 wins / 7 losses, gross INR 228.50,
fees INR 676.20, net INR -447.70; eligible days 0/3. Latest partial day:
348 accepted samples, five trades, net INR 187.76, maximum accepted-quote
gap 8402 ms, terminal BLOCKED REAUTH; historical failure reason unknown.
No open virtual position, no broker orders. No same-day restart.

- 326: integer-paise realized cost hurdle, spread/slippage/fees and movement.
- 327: mutually exclusive loss buckets and per-leg cost attribution.
- 328: reuse the existing causal independent portfolio replay for ten fixed
  alternatives including reference, cost/combined, early, joint, protect,
  explicit extra-slippage variants and flat. Verify reference against
  canonical journal and exclude non-common dates rather than invent zero P&L.
  Realized attribution remains available even if experimental replay fails.
- 329: bounded read-only profile retry in existing preflight/owner launch path,
  only for the same transient classifications as stage 325, with window and
  monotonic-clock checks. No renewal, repeated process restart or permission
  change. Authentication, TLS, rate-limit and schema failures are not retried.
- 330: read-only next-weekday planning and dependency/prior-journal checklist.
  No exchange calendar verification, no credential check, no launch permit.
- 331: separate full/partial cohorts, common dates, descriptive chronological
  split only with >=3 eligible dates. No independent holdout claim, model
  learning, parameter selection, weight update, strategy promotion or live use.
- 332: server-side Android comparison receipt, owner field checklist, no
  assertion of actual Android delivery. No PWA source modification/deploy.
- 333: local targeted regression and fixed commit install, old wrappers intact.

Commands: paper333 --research (compact audited result); --research-detail
(includes session and trade details); --next-check; --monitor-check.
Existing --summary, --receipt, --match and explicit launch/preflight flags
are preserved. Only operate the new wrapper after pinned install succeeds.

Actual VPS replay of these owner journals and provider reliability still
require owner evidence. No new real-market results from fixture tests.
Readiness stays 8/12; 0/3 actual full-day sessions. Current trading rules
and risk limits are unchanged; no broker orders, no main merge.
