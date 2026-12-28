# 313–317: Paper session quality

313: accepted-quote interval P50/P95/max, exact >5-second event count, per-leg trade-age and spread (ceil bps relative to bid) P95. These are not latency or missing-feed measurements.
314: replay-verified consecutive pause groups, observed resumes and unresumed groups, gap labels, forced exits of open positions. No pause-duration estimate without timestamps. Feed resumption is not process recovery.
315: closed simulated trades, realized break-even movement in paise (spread + slippage + fees), per-leg costs and wins, next-bid counts explicitly not evidence of predictive edge.
316: local precheck (prior state and time window), no profile check or market-calendar assertion. Use existing evidence309 --preflight during 09:00–09:14:59 IST before owner paper306 start.
317: per-day evidence, interrupted prefix classification without stale P&L, unverified exclusion, verified full-day count. An eligible day is coverage and normal flat end, not guaranteed continuous feed.
CLI: quality317 --report while worker stopped; quality317 --precheck before preflight. No vault changes, network, worker control, orders, promotion or PWA update. Existing launch unchanged.
