# Stages 334–340: audited cost-adjusted signal research

Parent PR 304, e3d911610b9ef1ea356a830c0ebcb5143c4d8fe7.

Owner screenshot 28 Dec: paper333 --research verified all three partial
session comparisons. Ten realized simulated trades, INR -447.70 net,
3 winners, 3 gross wins erased by fees, 4 nonpositive movement.
All trading policy variants net negative in these partial days;
flat control zero. No eligible full days, no independent holdout.
No actual results from the new module until owner journal replay.

334: next accepted quote hypothetical entry and four subsequent observations
exit; modeled bid/ask, integer paise, fees and additional 5 paise per side
stress. Labels only, not executable trade advice.
335: fixed causal cost hurdle at decision (prior two-observation bid movement
versus immediate round-trip cost), optional 2-lot displayed depth; no
optimization or change to existing strategy.
336: identical universe and prospective label for baseline, premium, depth,
consensus and fixed cost/strict consensus subsets. Count opportunities,
calls, labels, wins/losses, and missing/veto labels, not just accuracy.
337: rising/falling/mixed option-bid context and leg breakdown. This is not
underlying-index market regime inference.
338: common independent single-lot entry capital, debit cap, immediate
loss and quote veto, using existing limits. This is not full-path risk
simulation. No change to production risk/strategy.
339: split full vs partial and chronological descriptive earlier/final
eligible dates only if >=3; no independent holdout claim, model training,
weights, promotion, selection or evidence of predictive edge.
340: read-only next-session planning/checklist, actual calendar and
owner preflight remain required. No worker start or token renewal.

For a decision, three consecutive accepted snapshots in the same segment
are required. Any pause or >5-second accepted interval splits the segment.
The next and horizon exit snapshots must be within that segment and
time boundaries. Entries with a nonpositive stress exit price have no
common paired label. Missing horizons and vetoes are not counted as zero
returns. Across roles all labels share the same entry gate; the isolated
probe does not reimplement a portfolio's cooldown, max daily trades,
position history or intrahorizon loss handling. Labels overlap and are
not independent trades; aggregate label net is not portfolio P&L.
Rows are reconstructed read-only after canonical journal replay under
the shared owner lock. No prices, instrument tokens or credentials output.

Commands: paper340 --signals; --signals-detail (per-leg/regime details);
--session-check. Existing paper333 commands remain available in paper340.
No main merge, trading rule/risk change, PWA deploy, order, or auto restart.
Verified readiness 8/12; actual full eligible sessions 0/3.
