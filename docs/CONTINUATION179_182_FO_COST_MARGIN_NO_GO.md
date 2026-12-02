# Continuations 179–182 — brokerless fill, cost, margin and settlement integrity

Parent: exact verified Stage178 head 27648c52db284fe621d1ab517eb2a04721ff7d81; 8/8 checks, 5447 passed, 1 skipped, 5 subtests on all three push Python jobs.

179: bound synthetic fill collections, IDs, quantity and price, use a private Decimal context to compute weighted price. No real broker connection.
180: validate indicative tariff type, numeric caps, canonical effective date and bounded turnover; no changes to fee-rate defaults or official-rate claims.
181: bounded amount inputs and private Decimal context for margin estimates, reject a zero declared margin as sufficient capital. Limits are defensive numerical bounds, not authenticated broker limits.
182: enforce realized fee bounds and flat-account consistency, check synthetic settlement type/mode/P&L and bounded scenario values. Keep the unrelated expiry scenario separate from the account journal.

54 targeted regression cases plus one strict-warning group. No live or paper orders transmitted, no official broker margin, fee schedule, contract-note authentication, risk change, data licence or main merge. New full CI pending. Broker connectivity and independently verified real costs/margins remain prerequisites, not delivered by this batch.
