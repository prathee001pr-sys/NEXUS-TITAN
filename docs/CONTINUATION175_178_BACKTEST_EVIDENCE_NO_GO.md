# Continuations 175–178 — backtest evidence and execution hardening

Exact verified parent 1b20ccbd46ff3a53ab9438fff7985744b872c62b: 5417 passed, one skipped, five subtests, 8/8 checks.

- 175: bounded financial input and at most one-paisa reconciliation tolerance; private decimal arithmetic.
- 176: scenario quote age includes assumed arrival latency, rejects after-close arrivals and oversized depth/queue values.
- 177: deterministic fixed-MA directional replay, rational mean comparison without rounded division or full-prefix copies; include research config and candle times in local evidence. Source authority flags remain false.
- 178: scorecard replays predictions, labels, folds, sample sufficiency and digest from local candles and checks fragment notional, average price, signed/adverse friction totals.

29 targeted test cases plus one strict-warning group. Digest schema changes to V2; previously stored V1 evidence must be regenerated. These checks do not authenticate source data, guarantee market fills, calculate realistic joint futures/options P&L, or authorize strategy promotion, risk changes or live orders. No main merge. New CI required.
