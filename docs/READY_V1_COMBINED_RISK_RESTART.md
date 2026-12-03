# Combined candidate: portfolio risk and selected-account restart hardening

Previous exact head 5b7d3eeb247447262b0a8089c481b736a0b0dd0e passed
hosted regression and Secret Scan (PR CI run 47039927683).

The existing PortfolioRiskManager previously computed the minimum of a
whole-lot quantity and a freeze ceiling without flooring the result
again. A freeze ceiling of 62 units with lot size 25 could therefore
approve 62 units. The result is now floored to 50 (or rejected when a
whole lot cannot fit). Explicit invalid instrument/risk configurations,
noninteger freeze limits and invalid integer policy counters are denied.
No default thresholds, owner policy, order routing or permissions changed.

Thirty fabricated tests cover sizing, both directions, malformed inputs
and the existing daily loss, drawdown, consecutive loss, concurrent
position and exposure limits. Two additional selected-account tests use
the actual Stage55/86 synthetic ledger with both NIFTY/BANKNIFTY order
sequences. They check restart consistency, stale signed permit rejection,
idempotent retry, shared cash reservation, persistent kill switch and
protective cancellation after data becomes stale. Tests do not use real
funds, market history or external services.

Run from the source checkout with dev dependencies:

```sh
python -m pytest -q tests/test_portfolio_risk_freeze_hardening.py tests/test_fo_cross_market_restart_acceptance.py
```

Scope: existing signed selected synthetic account only. This does not
prove global runtime risk dominance, independent control-plane isolation,
unified capital across separate ledgers, crash/power-loss recovery or
authenticated owner approval. Known legacy direct order surfaces remain
in the Stage56 inventory. No main merge or live authorization. Real
licensed historical same-session data, execution calibration, actual
paper trials and deployed PWA remain outstanding. Exact-head CI required.
