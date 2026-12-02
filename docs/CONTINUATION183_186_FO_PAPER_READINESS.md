# Continuations 183–186 — brokerless Indian F&O paper readiness

Exact Stage182 parent: `7a71de11ac9e327b44e4634b56de11a0b4d984bd`, Draft PR #167. Push and PR CI and Secret Scan reported success on that parent.

- 183: explicit broker-connect and credential-load actions denied; enum and literal boolean validation. No adapter, key access, credential storage or network connection added.
- 184: selected synthetic Risk & Veto requires typed clock/revisions/stop state and canonical ASCII risk signatures; indicative long-option margin below premium debit is reported as a blocker. Not authenticated exchange margin or process-isolated risk custody.
- 185: existing selected NIFTY/BANKNIFTY CE/PE signed paper pipeline bounds slipped prices and isolates fee conversion from ambient Decimal precision. No new engine or exposure path.
- 186: existing accounting review rejects inconsistent realized/remaining fees, flat cost basis, malformed quantities, and nonpositive initial capital. Existing signed lifecycle integration exercises both markets and CE/PE. Profit factor, expectancy, drawdown remain unavailable without an approved completed-trade and valuation-history protocol.

Adds targeted regression tests and a strict-warning regression group; new CI must pass before verification. No main merge, real orders, live enablement, official fee/margin certification, strategy promotion, or risk-cap changes. Global legacy bypass closure and actual licensed data/market shadow evidence remain unresolved.
