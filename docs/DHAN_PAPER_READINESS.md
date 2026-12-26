# Stage 292–294: paper readiness only

Fixed acceptance register remains 8/12 until owner evidence is independently
reviewed. No strategy changes, no live orders, no PWA deployment.

## 292 — P07 authentication
An interactive owner-operated GET profile lifecycle check keeps secrets only
in memory. Obtain active old token evidence, then observe either expiry
(within five minutes of the provider timestamp) or an owner-attested manual
revocation before expiry. Only explicit HTTP 401/403 qualify as rejection;
transport errors, rate limits and other responses are not accepted. Fresh
distinct token must match the original account and active data plan. Run
each mode separately. Neither mode revokes or generates tokens itself.
Manual revocation may interrupt other applications: only perform after all
token users stop, and only if owner wants to invalidate that token. Provider
rejection alone cannot prove its exact cause. No credential or raw response
is emitted. This is evidence collection, not automatic P07 promotion.

## 293 — P10 operational safety
An explicitly interrupted prefix audit replays a non-terminal journal without
modifying it, retaining positions and showing unknown net for an interrupted
open position. Existing complete audit still demands END and flat balance.
Synthetic Linux subprocess test kills an isolated fixture after a virtual
fill, verifies lock release, independent prefix replay, interrupted
monitoring and actual launch rejection before prompting for credentials.
Existing simulator is not killed, resumed, reset, or changed in operation.
Real operational acceptance requires owner evidence; no fabricated recovery
or forced fill. A failed or interrupted real session remains blocked.

## 294 — P11/P12 evidence
Read-only monitor projection matches existing v278 protocol, for comparison
against the Android display at the same sample timestamp. No UI changes or
active-position test on real quotes yet. Historical session summary verifies
each canonical date journal, excludes archived retries, verifies replay,
session boundaries, minute coverage and normal flat session end. Counts
only distinct dates with all 375 minutes represented, first minute 09:15,
last minute 15:29 and normal SESSION_END. Lists gaps >5s separately;
minute coverage does not establish uninterrupted feed. Owner review of three
full sessions is required; synthetic fixtures do not count. Existing
simulation, risk limits, live order disabling and readiness register unchanged.
