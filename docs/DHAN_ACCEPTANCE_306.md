# Stages 304–306 — owner-operated full-day paper acceptance

Stage 303 VPS setup passed 403 tests on 27 Dec, PROFILE_ACTIVE first
attempt; weekend preflight correctly rejected OUTSIDE_START_WINDOW.
This successor retains the previous simulator, data archive, token vault
and all strategy/risk constants. No real orders, auto-renewal or rearm.

304: optional owner-started `--start` uses the existing SIM confirmation,
index reference prompts, worker and owner lock. The credential loader
checks the actual time after prompts and after the provider profile call;
strict 09:00–09:14:59 IST and strictly later than 15:30 token/data coverage,
clean prior replay and no duplicate or orphan day. A single read-only
profile retry on transport/timeout is allowed, never renewal or restart.
This is intentionally more restrictive than auth300/sim280. No exchange
holiday calendar verified; owner must confirm the normal trading day.

305: `--monitor` emits a read-only v278 comparison receipt with IST times,
position, pending, sample count, cash, net after fees, fee paise, closed,
state, reason, and signal scores matching the private Android PWA protocol.
Compare at the same sample and monitoring timestamp, accounting for phone
clock/age-state and formatting (paise vs INR). Stale open-position P&L is
unavailable. This is VPS-side comparison tooling; Android UI, production
hosting, and actual transport delivery have not been changed or verified.

306: `--sessions` independently replays completed date journals, verifies
initial reset, exact 375 regular-session minute buckets and terminal flat
state, gives coverage, pauses, gaps >5s, max gap, and deterministic event
SHA-256. Hash is a content fingerprint, not a signature. Missing/invalid
or interrupted journals are not eligible. No archived retries counted.
Three dates meeting minute coverage are not evidence of continuous feed,
profitability or live readiness. Owner review is still required.

Fixed readiness register 8/12. P07 natural expiry/revocation/fresh login,
P10 operational interruption evidence, P11 Android active position and
P12 three full real sessions still pending. Synthetic tests do not count.
