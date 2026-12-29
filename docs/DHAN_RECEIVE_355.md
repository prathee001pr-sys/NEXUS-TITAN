# TITAN 348–355: receive reliability and evidence

## Owner-observed incident (29 Dec 2026)
At 12:07 IST the VPS receipt and Android PWA agreed: BLOCKED RECEIVE, last sample 11:09:15 IST, 2,386 samples, 5 closed trades, flat, 0 broker orders, cash INR 99,327.05, net -672.95, fees 330.95. A separate read-only profile check at 12:07 showed PROFILE_ACTIVE, usable until 30 Dec 09:21 IST. Summary: complete terminal replay, 9 accepted-sample gaps above 5s, maximum interval 50,081 ms, non-normal end, 0 eligible full days. Historical reason is absent from the journal projection, and the separate profile check does not prove token state at the earlier failure. Do not infer Dhan/network fault or actual cause from these receipts.

Four partial sessions: 15 closed, 4 wins, 11 losses, gross -INR 113.50, fees INR 1,007.15, net -INR 1,120.65. Movement INR 277.25, spread INR 307.25, slip INR 83.50. Observed cost hurdle INR 1,397.90. Descriptive sample only, not holdout evidence or a trading forecast.

## Changes
- 348: Fixed socket timeout/closed/reset labels for recv and send; no upstream error messages or URLs.
- 349: Retry allowed only in existing transport/freshness stages. Same two-reconnect lifetime limit; no automatic process restart. Old session remains terminal. No retry on strategy, validation, journal sink or close errors. Guard checks before and throughout two-second reconnect wait.
- 350: Existing five-second quote freshness, all-four-leg reconfirmation, REST watermark, pause/GAP_EXIT and independent risk rules retained. Test actual journal replay for a fixture with accepted samples on all three connections.
- 351: Terminal reason preserved on exhaustion; allowlisted handshake and protocol disconnect labels surfaced without credential or provider payload. Profile, REST and receive domains separate; no actual provider repair claim.
- 352: `--receive-audit` / `--receive-day YYYY-MM-DD`: audited terminal sample, gaps, pause groups/resumption, retry count, safe reason. Old null reason remains unknown. Read-only owner lock, no active-worker audit.
- 353: `--cost-audit`: reconciled gross/net/fees/spread/slippage and observed hurdle; partial days kept separate from eligible days.
- 354: `--validation-plan`: full-day coverage, independent cost-adjusted holdout needed, no selection or weight changes.
- 355: targeted regression, source integrity and pinned isolated setup. Keep old wrappers, vault, sessions and PWA unchanged. New wrapper may use existing owner-approved full-day preflight/start path only; no retry or partial start through this wrapper. Owner calendar check and fresh profile covering session are mandatory before next start.

## Owner procedure
Today's worker is reported terminal, flat and complete. Install after close or once no active worker; setup refuses active owner lock. Direct setup from verified 355 commit does not require installing 347 first (347 is included). Run `paper355 --receive-audit`, `--cost-audit`, `--validation-plan`, `--gate-audit`. The old day cannot be restarted through the new wrapper. New token reportedly expires next morning at 09:21 IST, insufficient for the next full day; verify calendar and import fresh token before next eligible full-day preflight in 09:00–09:14:59 IST window. No live orders, no main merge, no strategy promotion. Actual VPS verification still required; no increase from the owner baseline 8/12.
