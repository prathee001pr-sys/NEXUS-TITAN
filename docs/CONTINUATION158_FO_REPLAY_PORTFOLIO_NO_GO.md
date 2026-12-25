# Continuation 158 — bounded historical replay and portfolio integrity

Base: exact Continuation 157 commit `c57e2c64dc19c055b8b49408bed981af8a35f497`; all eight checks green, 5,196 tests passed in Python 3.12/3.13 push logs.

- Stage187 uses observed rather than delivered quote age.
- Stage190 validates bounded Stage188 fill collections before indexing/iteration, uses binary search on the verified monotonic tape, and rejects observations older than the existing 1,500 ms quote age policy at fill time. Duplicate cross-leg events and premature exits remain blocked.
- Stage195 rejects impossible closed-equity, drawdown, trade counts, extra-cost improvements, and unbounded money values. These are structural consistency checks; Stage196 still recomputes portfolio components from caller-supplied synthetic trades.
- Adds 26 targeted regression cases and one strict-warning portfolio replay group. No changes to pinned CI workflows or trading permissions.

Candidate pending CI; no independently authenticated data, fee schedule, actual fills, margin or real-market performance claims. No broker route, live trading, main merge, risk relaxation or production approval.
