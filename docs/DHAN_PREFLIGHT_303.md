# Stages 301–303: owner-operated paper readiness

Owner evidence on 27 Dec 2026: direct profile HTTP 200, WEB token imported,
PROFILE_ACTIVE verified twice, usable until 28 Dec 22:14 IST. Earlier
TRANSPORT/DH-906 not proven resolved permanently. P07 still requires measured
expiry and revocation followed by fresh login. Fixed readiness remains 8/12.

- 301: read-only current-day preflight. Weekday 09:00–15:19 IST, token/data
  coverage through 15:30 IST, owner lock, clean prior replay, no orphan or
  duplicate date, no interrupted or unresolved position. Never starts a worker.
  Conservative: same-day retry is not eligible here. Does not validate holidays.
- 302: current vault health and one bounded 2-second retry of the read-only
  profile check on timeout/transport only. No retry on TLS, HTTP rejection,
  validation, or token mutation. No renewal, storage mutation or auto-start.
- 303: expose existing replay, interrupted prefix and monitor projection via
  a single read-only CLI. No actual disconnected live worker recovery proved.

Preflight is advisory and is not a launch authorization; conditions may change.
Existing auth300, sim280, vault and journals are unchanged by deployment.
PWA remains unchanged; active position comparison and three full sessions
require actual VPS and Android owner evidence. No strategy promotion/live orders.
