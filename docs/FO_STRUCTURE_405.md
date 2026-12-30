# Stage 396–405: causal F&O chart structure research
Baseline: Stage395 draft PR311, commit 3f82aeeaeb10898931a78252b5ea9b4f731475af.
Stage395 local tests passed; owner VPS setup still pending at build time.

## Scope
396 reuse closed Candle validation; 397 strict 2-left/2-right swing pivots;
398 prior confirmed support/resistance/touch counts; 399 bounded 2-pivot
trendline projections; 400 close-cross BOS/CHoCH and initial break;
401 wick rejection, retest hold and failed breakout observations;
402 eight chart geometry hypotheses and causal neckline/boundary crossing;
403 Stage118 original-spec concepts; 404 Stage120 governed source-matched
proposal; 405 CLI, synthetic evidence, chronological tests.

Rules are fixed illustrative hypotheses, not trading recommendations.
Support/resistance is last confirmed swing, not guaranteed reaction; touch
count includes last ten same-side pivots within 0.15% tolerance. A strict
pivot is available two closed bars after formation. Tied extremes or bars
qualifying as both high and low are abstentions. No inferred intrabar ordering.
Projection uses two prior confirmed pivots and is bounded to twenty bars
after the second pivot. BOS is a buffered close break in the existing directional
bias; CHoCH is a close break against it; unknown bias yields initial_break.
Initial bias can derive from higher highs/lows or lower highs/lows. Following
a close-break the bias tracks its direction, even if a later failure is logged;
it is not an independently verified market regime. The most recent confirmed
pivot is the break level. Only one break per anchor/direction is counted.
Wick rejection is an observed wick outside but close back inside. A failed
break is a subsequent buffered close across the frozen level within three bars;
retest hold is a subsequent near-level touch and close outside. Both may occur
on different bars; no claim of profitability or exhaustive classification.
No lookahead, no cross-gap stitching, no same-bar fills.

Eight geometries: double top/bottom; head-and-shoulders and inverse;
ascending, descending, symmetrical triangle; rectangle. Alternating
swings collapse same-side consecutive extremes; earlier outputs are never
rewritten. Relative tolerance and simple neckline/trendline crossings
are hypotheses, not exchange-defined labels. Geometry positive fixtures
for all eight; end-to-end closed-bar confirmation fixtures for double top and
bottom; more real-data validation required for all. Chart event direction and
break level are descriptive. No flag, pennant, wedge or cup-handle detector
claim in this batch.

The existing Stage118 schema stores 16 additional original specification
concepts (8 chart patterns + 8 structure concepts), alongside Stage395's
26 candlestick records. Use explicit rights/reference; no source PDF
republishing. All start UNVERIFIED. Stage120 produces only an explicit
PROPOSED experiment; wrong/stale evidence rejected. The private seed
handover is not a production database. CLI uses a disposable synthetic DB.
No changes to worker, risk settings, broker access, live permission or
strategy activation. No actual market feed repair. Readiness 8/12=66.67%;
full sessions 0/3 at last VPS evidence.

## Commands
- `~/titan-research/paper405 --structure-demo`
- `~/titan-research/paper405 --structure-catalog`

Next: signed-trade volume profile/CVD/absorption with explicit input provenance;
dynamic option chain/strike liquidity ranking and advanced Greeks, followed
by point-in-time OHLCV and cost-adjusted independent validation. Do not infer
real signed flow from regular OHLCV.
