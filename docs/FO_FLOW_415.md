# Stage 406–415: F&O signed trade-print research
Base: Stage405 draft PR312, commit ca371771d42796f57d1b91bc491a7b7d5bd4e6c6.
Owner Stage405 VPS screenshot: 660 tests PASS, isolated WebSocket 1.7.0,
setup and synthetic structure demo PASS; no production library write or promotion.
TG01 remains separate draft PR313, not merged into this batch.

## Scope and decisions
406 audit existing candle/structure/flow-related paths; 407 explicit trade-print
and as-of window data contracts; 408 exact price-volume profile; 409 deterministic
POC/contiguous value area; 410 rational VWAP; 411 explicit signed delta and
local CVD; 412 per-price signed delta; 413 constrained absorption hypothesis
and missing-data veto; 414 original Stage118 concept records and Stage120
governed proposal; 415 CLI, tests and offline seed.
Existing files inspected include Stage395 candle and Stage405 structure, the
quote-based paper runtime and existing learning/governance interfaces. No
duplicate dedicated signed-trade module located by named-file/keyword scan;
not an exhaustive semantic audit of the entire repository.

Each window covers one declared contract and an externally supplied inclusive
trade-sequence range. The caller must segment sessions/gaps and use an actual
trade sequence, not quote or mixed-message sequence. The program verifies
internal continuity, time ordering, tick alignment, bounds, declared provenance
fields and sealed availability, not exchange-feed completeness or authenticity.
Trade timestamps are event time and receipt time; receipt must be at or after
event, before or at seal. End time exclusive. Nonmonotonic arrival or event
time, missing sequence, mixed contract or unknown coverage fail closed.
No production market feed adapter, entitlement, provider completeness or
actual signed aggressor provenance verified. No quote, tick-rule or OHLCV
inference of true aggressor. Unknown aggressor anywhere disables every signed
metric for that window, while unsigned trade volume/profile remain usable
as descriptive values. No cumulative stitching across different windows.
VWAP is exact numerator/denominator in paise. POC tie lower. Value area
begins at POC and expands one adjacent price tick at a time toward higher
volume, tie lower, including zero-volume intermediate bins until 70% of
total quantity is covered. These are explicit conventions, not exchange
requirements. Max 20,000 prints, 10,000 tick span, eight-hour window.
Absorption is a research label for >=4 prints, >=100 units total, >=60%
absolute signed imbalance and <=2 ticks total span, with net displacement
at most one tick in the pressure direction. Fixed illustrative thresholds
not calibrated or recommended trading rules; not proof of hidden liquidity,
icebergs or future direction. Signed CVD outputs are available only after
window seal; individual intermediate values must not be backdated.
No claims of predictive edge, no orders, actual feed repair, policy selection,
new readiness gates, or live trading. Production Stage118 database untouched.

The Stage118 library gains ten original specification concepts, 52 total
(including prior 42), UNVERIFIED, rights/reference required. Stage120
source-matched proposal remains PROPOSED, not a strategy or validation.
The private seed is a copy of prior seed appended locally; not production.
CLI demo uses disposable synthetic DB, synthetic dated trade prints and
no external network. Existing paper wrappers and vault remain unchanged.

## Commands
- ~/titan-research/paper415 --flow-demo
- ~/titan-research/paper415 --flow-catalog

## Next
Point-in-time option chain normalized snapshots, strike/liquidity ranking and
coverage/gap controls; advanced Greeks with explicit model, units and finite
difference verification. Actual feed entitlement and independent out-of-sample
validation remain pending. Last full-day acceptance 0/3; readiness 8/12 (66.67%).
