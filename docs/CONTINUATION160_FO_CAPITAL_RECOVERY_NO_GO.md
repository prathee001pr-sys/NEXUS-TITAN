# Continuation 160 — synthetic capital and recovery reconciliation

Base: exact Continuation159 commit `b8f0808c980bef1fb7935ba34b91f54084887526`. Publish only after all eight base checks are green.

- Stage91 refuses malformed exploratory metrics, invalid checkpoint bounds and non-integer broker order counters.
- Stage92 checks nonnegative monetary components, typed counters, internal-only authority flags, entry/exit fee conservation, remaining cost basis, gross entry commitment and realized fee consistency.
- Stage93 requires typed bounded history counts, nonnegative revisions and proper SHA256 metadata even if two supplied values match; malformed metadata cannot be accepted merely through equality.
- Adds 32 targeted regression entries plus one strict-warning group for local capital reconciliation, recovery boundary and the existing F&O data-to-sandbox integration test.

These are read-only consistency checks on synthetic evidence, not an independent authentication of caller-supplied snapshot/history or a broker reconciliation. No changes to ledger writes, trading permissions, risk budgets, pinned workflow definitions, or main. Real market data, costs/margins, global risk acceptance, PWA deployment and owner acceptance remain open.
