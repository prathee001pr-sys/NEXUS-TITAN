# TITAN 376–385: capital-protection research (offline)

Owner VPS Stage375 receipt: 605 tests passed; four partial sessions, no full-day
credit. Reference net -112065 paise, rolling cost -58281 paise, strict spread
-only -23384 paise (2 closes), all tested active variants negative. The flat
account is a no-trade comparator, not a profitable strategy.

| Stage | Implemented |
|---|---|
| 376 | Freeze risk-only and rolling-cost experiments; cost stress pair |
| 377 | Prior quote age and continuity entry veto |
| 378 | Recheck confirmation and exposure cap |
| 379 | Repriced five-percent bid-shock loss scenario including modeled fees |
| 380 | Per-trade mark trigger, execution on subsequent quote |
| 381 | Non-replenishing gross realized loss and peak drawdown locks |
| 382 | Consecutive-loss lock and actual next-quote gap handling |
| 383 | Record overshoot, risk lock, realized loss and maximum debit |
| 384 | Reference/stress date-matched journal replay and feed evidence |
| 385 | Prospective numeric gate, CLI, evidence pack |

The frozen illustrative hypotheses use initial INR 100000 independent daily
virtual accounts: entry debit cap INR 5000, mark trigger INR 250, gross loss
and drawdown lock INR 500, two consecutive realized losing trades, five-percent
bid shock and four preceding quotes with <=5s gaps and <=3s trade age.
These are research parameters, not recommended trading settings. The shock
is not the maximum possible loss. Actual gaps, latency, price jumps, costs,
and unavailable bids can exceed all modeled limits. The mark trigger is a
decision, never a guaranteed fill or a maximum loss. A gap test intentionally
records an overshoot. The implementation does not change the existing worker,
capital, live permissions, fees model, or production strategy. The risk-only
variant retains the reference exit; rolling-cost adds the existing entry filter,
and its stress variant adds five paise/unit on both sides.

All results are journal-based simulations; full reference parity is checked.
Missing/unresolved days excluded; no zero imputation. Partial days are
discovery-only. The next candidate cohort is full sessions after 2026-12-31;
the gate requires at least three common full sessions, ten closed trades in
both nominal/stress variants, positive net exceeding matched references,
and no recorded risk budget breach. Even then the gate cannot prove an
independent holdout or authorize activation. No actual feed repair or market
recovery is claimed; feed coverage, pauses and gaps are reported only.
No orders, no token changes, no main merge. Readiness remains 8/12, 66.67%.

Run on the VPS after prior paper session is terminal:
- `~/titan-research/paper385 --capital-design`
- `~/titan-research/paper385 --capital-study`
- `~/titan-research/paper385 --capital-detail` (long report)
