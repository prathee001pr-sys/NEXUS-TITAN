# Continuation 157 — causal synthetic F&O execution evidence

Base: exact Continuation 156 commit `80c59d8b927a587235d26f5884e6058c5aca0791`, all eight CI checks green; 5,167 passed, 1 skipped and 5 subtests across Python 3.11–3.13 push logs.

## Corrections
- Stage206 quote freshness starts at observation, not availability. A delayed delivery cannot make stale market depth appear current.
- Stage207 carries observation age through assumed execution latency, including exact limit boundary tests.
- Stage208 rejects malformed quantities, inconsistent fill conservation and average price, nonfinite/unbounded monetary fields, invalid digests and asserted live authorization before cost calculation. Structurally valid partial synthetic fills remain costable.
- Stage210 rejects self-attested exchange calendar verification, preserving the internal-only scope.
- Adds 28 targeted cases and one strict-warning F&O execution group. Existing pinned workflows and risk policy are unchanged.

## Limits
Source-level changes only, pending new CI and Secret Scan. This is deterministic synthetic simulation, not authenticated NSE data, actual fill probability, real broker fees, SPAN/ELM margin, guaranteed capacity or external risk approval. Stage210 still replays execution; Stage208 structural checks alone do not authenticate a receipt. No live trading, broker route, risk-limit changes, main merge, or production approval.
