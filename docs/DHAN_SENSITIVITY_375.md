# TITAN 366–375: offline liquidity sensitivity and veto attribution

## Scope
Stage 365 owner receipt on 2026-12-29: four partial journal days, zero eligible
full days; reference 15 closed, net -112065 paise; strict liquidity and joint
candidates closed none. Zero trades do not prove profitability. Actual reason
for the strict liquidity veto counts still requires running this audit on the
owner's VPS. This release is a read-only study; no broker calls, paper worker
changes, token changes, signal weights, policy selection, or promotion.

| Stage | Implementation |
|---|---|
| 366 | Unique base-liquid quote opportunity funnel, separate from account trades |
| 367 | Strict depth-only ablation |
| 368 | Strict spread-only ablation |
| 369 | One-lot and bounded spread sensitivity |
| 370 | Prior-only rolling spread/depth limits and warmup |
| 371 | Confirmation-time veto recheck |
| 372 | Half-cost and option-pair regime hypotheses |
| 373 | Causal protect exit and stress comparison |
| 374 | Pair-matched date sets, journal hash/reference parity and lock |
| 375 | Frozen prospective numeric gate and CLI |

Spread limits 10–30 bps and depth limits 1–2 lots are research hypotheses,
not production recommendations. Rolling thresholds use at most eight prior
accepted quotes within 15 seconds, minimum four. Gaps reset history. Current
and previous quotes must satisfy the bounded thresholds. Account-level
capital, fees, risk halt, entry cutoff and existing next-quote logic remain
unchanged. The half-cost filter does not remove or discount execution costs.
Stress adds five paise/unit as in the previous research. Comparisons have
pair-specific common valid days; absent comparisons are null. The prospective
gate requires at least three common full sessions, ten closed in each candidate,
positive nominal and stressed net and both matched references beaten, no halt.
Even passing this numeric gate does not establish independent holdout or
authorize selection or promotion.

The funnel counts quote-level unique opportunities regardless of account state,
so it cannot be equated with Stage 365 per-account reject counts. Partial days
are discovery-only; the boundary is 2026-12-29. No actual feed repair or market
recovery is claimed. Existing paper worker remains guarded. No same-day retry
after fills. Actual readiness remains 8/12 (66.67%); eligible full days 0/3.

## Owner commands
After installing the pinned wrapper, once the prior session is terminal:
- `~/titan-research/paper375 --filter-audit`
- `~/titan-research/paper375 --sensitivity`
- `~/titan-research/paper375 --sensitivity-detail` (optional long output)
- `~/titan-research/paper375 --sensitivity-design`

No credentials in chat or output. Commands above only read verified journals
under a shared nonblocking lock; active sessions prevent study execution.
