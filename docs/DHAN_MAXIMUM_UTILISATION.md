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

## Stage 285 owner evidence (23 December 2026, after hours)

VPS: 308/308 tests passed, 10 data requests, zero broker orders, simulator unchanged.
Three capability checks passed schema: both index expiry lists and BANKNIFTY
option chain. BANKNIFTY reported 440 strikes, 225 pairs with non-crossed positive
quotes, ATM 63000, lot 30, PCR 0.8440; receipt around 21:47 IST. Snapshot
freshness is unverified. NIFTY chain and both intraday responses remained
SCHEMA_OR_TRANSPORT; all four expired rolling requests returned HTTP 400.
Neither response incompatibility nor HTTP 400 proves lack of entitlement.

## Stage 286

Use numeric interval as sent by the official Dhan Python SDK:
https://github.com/dhan-oss/DhanHQ-py/blob/main/src/dhanhq/_historical_data.py.
Retain rolling near-month expiry code 1. This is a targeted compatibility
experiment, not a verified repair. Report bounded internal schema stage labels,
known response array lengths and DH-numeric error codes without raw error text.
Index OHLC may be valid without volume; missing is not zero, and supplied
index volume is not assumed to represent executable trade volume.

The owner-invoked survey now saves schema-validated index OHLC arrays under a
private owner-only history286 directory with SHA-256 filenames, no credentials,
no raw errors, and no replacement of existing files. Archive coverage reports
interior missing minutes and counts of 375-bar days, not proof of every exchange
session. Raw rolling-option arrays are not archived yet; no model training or
strategy changes until actual data and instrument semantics are verified.
Existing sim280 process and journals remain untouched. No new readiness check.

## Stage 287 setup hotfix (24 December 2026)

Owner setup #286 stopped during test_permission (316/317 tests passed).
The production archive correctly enforces 0700. The test fixture used mkdir
0755, which becomes 0700 under the setup's umask 077. The fixture now explicitly
chmods its temporary directory to 0755, asserts the actual mode, demands the
specific archive rejection, and checks that no files were created. Production
permissions and archive logic are unchanged. Run targeted regression under both
022 and 077 before delivery. No change to readiness or account API evidence.

## Stage 288 follow-up (24 December 2026)

Owner #287 completed VPS installation with 317/317 tests, zero broker orders.
Both expiry lists and BANKNIFTY option-chain snapshots passed schema again.
Each index intraday response contained 1,875 timestamp, OHLC and volume
elements, but timestamp validation blocked archival. NIFTY returned 315
paired strike objects, yet at least one option leg failed strict validation.
Four rolling responses remained HTTP 400 DH-905. None of those seven checks
is promoted on response shape alone.

Exact integral JSON Decimal epochs/counts are now accepted without rounding,
and archived timestamps are canonical integer seconds. Non-integral, string,
millisecond, duplicate, out-of-window and off-minute epochs remain rejected.
Report timestamp type counts, specific failing leg field, and only fixed
request-field names mentioned in provider error messages. For rolling, test
string securityId (SDK describes this argument as string) without changing
the expiry code or data requirements. No claim that this resolves DH-905.
No raw provider error text or credential exposure. Data remains local.
VPS #288 verification pending; no strategy change or readiness increase.

## Stage 289 history expansion (24 December 2026)

Owner #288 output confirms schema validation and private archival of 1,875
one-minute rows per index, 3,750 total, from 17 to 23 December, five observed
375-minute days each and zero interior gaps. Archive filenames and SHA-256
were displayed. Volume semantics remain unverified. BANKNIFTY chain and
both expiry lists also passed; NIFTY chain failed LEG_ID and four expired
rolling requests returned HTTP 400 DH-905, not resolved. Snapshot still has
unverified freshness. No live orders.

Add independent owner-only archive audit: verify file permissions, content
hash, exact archive metadata, timestamp/OHLC schema, and overlapping rows.
Deduplicate matching observations for reporting; detect conflicting rows and
refuse promotion. No historical value overwritten or invented. Collect only
84 completed calendar days (three bounded 28-day windows for both indices,
six read requests), after successful audit and explicit HISTORY confirmation.
Rate/auth stop; private content-addressed records. No raw error or credentials
output. Coverage reports observed full 375-minute days, not exchange-calendar
completeness, not strategy or paper session verification. No increase to fixed
readiness checks. No repeated rolling request until input issue is clarified.

## Stage 291: causal index regime research (26 December 2026)

Owner screenshot #289: eight archive files, 45,890 rows, 42,140 unique
observations, 3,750 matching duplicates, zero conflicts. Each index has
21,070 unique rows, 57 observed days, 56 full 375-minute days and one 70-row
day. Range 1 October to 23 December 2026. These are owner-reported archive
counts, not independently executed on this development machine. The saved
#290 standalone SMA prototype has synthetic tests only; no actual archive
evaluation is evidenced.

Stage 291 loads the verified private archive with the existing integrity
checks; exact 09:15–15:29 IST minute grids only, common dates, no volume
features, no cross-session target, and at least 15 complete paired days.
Freeze rules before seeing outcomes: SMA20, 5/15/30 minute momentum,
agreement, cross-index agreement, and fixed always-up/down controls.
At minute i, features end at i-1; target is open i to horizon-end close.
Report 5/15/30-minute directional classification with opportunity counts,
including abstention; chronological 60/20/20 split by entire days, no
fitting. Overlapping horizons are not independent trades. No options P&L,
profit claims, raw data export, strategy changes, promotion, or broker
orders. Actual private VPS results pending. Keep readiness at 8/12.
