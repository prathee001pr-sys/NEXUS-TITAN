# Dhan maximum utilisation — NEXUS TITAN development register

Scope: Indian F&O first, provider independence, private research and paper only.
No orders, paid upgrades, autonomous strategy promotion, or risk-limit edits.

| Capability | Stage 285 status | Next evidence |
| --- | --- | --- |
| Profile and data entitlement | Existing profile check reused | Owner token expiry and revocation lifecycle |
| Expiry discovery and option chain | Bounded read-only survey, offline tested | Two NSE index responses with ATM contract master match |
| Greeks, IV, OI, spread, volume, PCR | Snapshot summaries, offline tested | Live entitlement, complete schemas, measured timestamps |
| Index intraday OHLCV | Seven-day one-minute capability survey | Coverage, timestamps, missing candles, archive integrity |
| Expired rolling ATM CE and PE | Seven-day monthly rolling capability survey | Real API response, roll identity and missing data study |
| Deep quote and order book | Existing top-of-book feed; extended depth pending | Entitlement and 20-level depth protocol validation |
| Market context | Planned | Multi-timeframe regime, breadth, volatility, futures basis |
| Cost-aware strike and expiry research | Planned | Independent walk-forward study with fixed contract identities |
| EVOLVE | Existing promotion remains blocked | Frozen out-of-sample rules and multi-session validation |
| Pro-only features, 200-level depth, scan/news | Unverified, optional | Plan confirmation and separate explicit approval for paid upgrade |
| Broker trading, automatic order routes | Prohibited | Separate approval and readiness gates |

Sources: official Dhan Python SDK option-chain documentation,
https://dhanhq.co/docs/DhanHQ-py/api/_option_chain/ and official Dhan
reference https://github.com/dhan-oss/dhanhq-skills/tree/main/skills/dhanhq/references.
Raw v2 schemas cross-checked against the archived Dhan documentation at
https://github.com/marketcalls/broker-api-docs/tree/master/dhan-api-docs.
Endpoint compatibility remains unverified until owner runs the survey.

The survey never establishes live quote freshness: receipt time is not exchange
event time. PCR covers returned strikes only. ATM identity is matched with the
current compact master; remaining legs are schema-checked, not independently
master-verified. No trade selection is authorized. Rolling ATM bars can change
strike and cannot be treated as fixed-contract fills. The survey outputs only
summaries; no raw historical archive is yet implemented. Index IDs 13 and 25
are documented identifiers, not manually entered spot quotes. A schema rejection
does not imply that a subscription lacks a feature.

Readiness register remains 8/12 verified (66.67%). Stage 285 offline tests are
not an operational readiness check. Do not count blocked or partial sessions
as complete sessions.
