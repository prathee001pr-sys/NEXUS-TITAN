# TITAN 310–312 — paper operations evidence

- 310: local pulse receipt, sample age, date freshness, bounded six-observation watch (2s between checks). Stale open-position marks remain masked; no Android delivery assertion.
- 311: replay-audited terminal sessions, accepted-snapshot per-leg trade age and spread maxima (spread bps rounded up relative to bid), pause reasons, and paise reconciliation of simulated movement, spread, slippage, gross and fees. Trade age is not network latency. Rejected and missing feed observations cannot be represented by accepted-quote maxima.
- 312: separate verified, eligible and partial session aggregates; invalid journals excluded and visibly counted. Full-day eligibility uses existing exact 375-minute coverage and normal flat end; this alone does not prove continuous feed. No performance promotion.
- CLI: daily312 --health, --watch, --report. Report requires an idle owner lock. Watch is local and bounded; it never calls the provider, starts/rearms a worker, writes credentials, or changes the strategy. Report performs no auto-export or PWA update. The existing launch remains paper306 --start after owner preflight.
- Synthetic regression fixtures do not establish real session evidence. Three eligible full sessions, actual lifecycle/recovery and Android comparison remain owner gates.
