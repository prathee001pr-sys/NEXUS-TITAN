# Advanced Indian F&O knowledge, first integration (386–395)
Baseline: Stage385 draft PR310, d1086cb8b2efc941e245efc1d444940a625229fe.
Owner screenshot: 624 tests PASS, four partial sessions; no eligible full day.
Risk-only net -4134 paise (2 closes), capital -36167 paise (3 closes), stressed
capital -37416 paise (3 closes). These are descriptive, not strategy selection.

## Duplication audit (pinned tree and relevant source inspection)
- Stage118 LearningEvidenceLibrary: rights, source/page anchors, dedup and
  human evidence status. Reuse without schema change.
- Stage120 propose_learning_hypothesis: existing governed Stage119/EVOLVE
  research bridge; no code execution or promotion. Reuse without modification.
- Stage138 learning evidence: OOS/cost/trade-count checks; retain.
- research/indicators.py: SMA, EMA, RSI, MACD, ATR, Bollinger. Retain.
- research/market_intelligence.py: VWAP, ROC, volatility, ADX, opening range,
  depth imbalance, OI summary, IV skew, gamma exposure. Retain.
- Stage125, option_chain_history, option_chain_ingest: chain snapshots/history;
  retain existing contracts; dynamic ranking integration later.
- Stage130: BSM price, delta, gamma, theta, vega, IV. Retain; advanced Greeks
  and model verification later.
- virtual/microstructure.py: simulated order book execution; retain.
- Stage385: capital-protection study and risk governance. No changes.
No dedicated 26-pattern module was identified in the inspected paths/tree;
not a claim of exhaustive semantic audit of every repository file.
No source regulatory values or unverified performance claims are copied
into engine policy. Actual exchange rules must be independently verified.

## Implemented
386 source catalog/page mapping; 387 bounded closed-bar validity; 388 ten single
patterns; 389 eight double patterns; 390 eight triple/multi patterns;
391 context range/volume and causal next-bar confirmation;
392 Stage118 deduplicated import; 393 Stage120 source-matched explicit
proposal; 394 fixture tests (all 26 positive and flat negatives) and
governance failures; 395 read-only catalog and disposable integration demo.

The geometry conventions are fixed hypotheses, not provider-approved labels
or calibrated alpha. Hammer/hanging and inverted/shooting shapes use strictly
three preceding closes for trend distinction. Other patterns report context
rather than imposing a trend/volume trade rule. Doji includes subclasses, so
matches may overlap. Prior range proximity is not proven support/resistance.
Missing volume is unknown. Gap/duplicate/future/unclosed inputs fail closed;
callers segment sessions and missing bars. Price gaps in piercing/dark cloud
are geometry, not missing-data gaps. Confirmation requires a later closed bar;
it is not a fill. No claim of actual OHLCV feed access, profitability or
independent validation. Rules are not connected to the paper worker.

Use existing LearningEvidenceLibrary with explicit authorized reference and
import_concepts. This stores original short research concept descriptions,
not full PDF pages. Every concept is UNVERIFIED. propose_pattern requires
matching source evidence and user-selected instrument/timeframe; no bulk
proposal or activation. The CLI demo uses only a disposable synthetic DB;
production Stage118 DB is not written. Existing VPS worker remains unchanged.
The source-specific seed is a private handover artifact, not repository data.

## Next scope
Chart patterns/market structure, causal BOS/CHoCH, confirmed pivots,
trendlines, fakeouts, volume profile from actual price-volume observations,
CVD/absorption from signed real trades (no OHLC proxy claims), chain liquidity
ranking with complete as-of coverage, advanced Greeks with units and independent
numerical checks, chronological cost-aware validation and PWA evidence view.
Full-day acceptance remains 0/3; readiness 8/12 (66.67%).
