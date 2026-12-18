# Consolidated readiness hardening batch

Changes address existing paths rather than create another execution engine.
The authoritative sizing facade now denies negative, nonfinite or malformed
slippage and invalid symbols/sides. Portfolio sizing denies nonrepresentable
arithmetic and nonpositive rounded entry; deterministic tick rounding does
not inherit the caller's Decimal context. Existing thresholds and normal
legacy symbol fallback are unchanged; fallback is not dated contract evidence.

Selected synthetic journal recovery screens stored proof byte size and type
inside SQLite on fill, close and close retry paths, not only the final history
scan. Deep malformed close authorization JSON is rejected. This is bounded
proof retrieval, not a general adversarial SQLite sandbox.

Private intake uses bounded regular-file reads, refuses linked ancestors,
validates exact date and bounded evidence references, writes an exclusive new
directory and writes intake.json last. Controlled write failure cleans up
only created files/directories; power-loss durability is not claimed.
Successful preparation prints the SHA-256 of preparation-evidence.json;
retain it separately and pass it to verify_prepared_fo_replay.py. No source
data is published. Descriptive source count is validated before iteration.

Run focused tests:
    python -m pytest -q tests/test_ready_v1_consolidated_hardening.py

This batch remains offline research, not a global execution cutover or
production PWA deployment. Licensed historical depth, verified contracts,
cost/margin evidence, out-of-sample and forward paper trial remain open.
No thresholds, main branch, owner approvals or live permissions changed.
Exact-head CI required.
