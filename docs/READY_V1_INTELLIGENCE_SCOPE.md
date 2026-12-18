# Trading-intelligence scope hardening
Risk requests must refer to the same market-state symbol (case-insensitive)
and an explicit bounded integer lot size. Approved quantities must be
positive bounded multiples of that lot. A repeated directional evidence
reference cannot count as confirmation; identity strings do not prove
independent sources. Contradictory state quality flags and invalid OHLC
ranges or unrepresentable numeric fields fail closed. These checks are on
the existing research pipeline, not authenticated market state, independent
contract verification, wall-clock feed freshness or global broker risk.
Nineteen fabricated scenarios added. Exact-head CI required. Existing
manual virtual simulation surfaces remain; no permission change.
