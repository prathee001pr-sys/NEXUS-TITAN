# Stage 307–309: owner evidence tools (paper only)

Stage 306 owner VPS audit replayed two partial journals: Dec 22 one minute,
Dec 23 56 minutes / 1,002 samples, 53 intervals over 5s, no real orders. The
full-session threshold is still 0/3; local tests and partial days do not count.

307: strict full-day preflight uses the same credential validation as the
Stage 306 launcher, including 09:00–09:14:59 IST and coverage strictly beyond
15:30. It never launches. The optional `--expiry` / `--revoke` lifecycle
proof uses the existing vault token, no duplicate client ID/old-token entry.
It requires off-market hours, owner consent, an explicit 401/403 denial,
and a separately profile-verified distinct new token for the same account.
It does not import the new token, rotate or revoke anything, or persist
credentials. Owner must stop all external token users before any proof;
manual revoke is optional and can interrupt other applications. Only conduct
expiry within five minutes before and after the provider expiry; do not
interpret HTTP400 or transport failure as denial. Reimport via auth300 only
after successful fresh verification. Both modes remain owner evidence.

308: `--match YYYY-MM-DD SAMPLE_NUMBER` replays the completed journal (or
verified interrupted prefix) after the worker releases its lock, then returns
quote-time fields for that precise sample. Compare against screenshot date,
sample timestamp/count, position, units, pending, cash, fees, net and scores.
A stale screenshot may hide net; the comparator only shows quote-time net.
It cannot recreate polling-time UI state or establish Android delivery.
PWA production, existing proxy and schema are unchanged.

309: `--incident` classifies replayed terminal vs interrupted flat/open state
under the owner lock. Open-position net is intentionally unavailable, STOP
is never cleared and restart is always disallowed by this tool. Invalid or
terminal unresolved replay fails closed; no artificial liquidation or restart.
Do not kill a real paper worker to manufacture evidence. Existing paper306
start and sim280 are unchanged. Real operational loss/recovery evidence is
still pending. Fixed 8/12 readiness, no live or broker orders, no promotion.
