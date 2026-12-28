# Paper-only batches 321–325

Parent: stage 320, c00c2e05dee49f2b8d1d621b7db65e2ba8af70d6.

Observed on owner screenshots, 28 December 2026 IST: the partial simulation
accepted 348 quotes and closed five virtual trades, then ended BLOCKED REAUTH.
The 12:08 VPS profile check returned PROFILE_ACTIVE; this does not establish
what caused the earlier failure. Replay completed, net INR 187.76 after INR
319.24 fees, flat, zero transmitted orders. 8.402 s maximum accepted-quote
interval, one interval over five seconds. Do not retry this executed session.

- 321: fixed, non-secret profile HTTP/TLS/DNS/timeout/transport/validation
  reason labels. Historical missing reason stays unknown.
- 322: during an existing in-process reconnect only, one additional read-only
  profile request for a timeout, connection failure, temporary DNS, or
  HTTP 502/503/504, with two 1-second guard checks. No retry for auth denial,
  generic validation, TLS, rate limit or other HTTP errors. No token renewal.
  Previously accepted expiry/clock/session limits and STOP checks remain in
  force. A successful profile must still validate and cover the session.
- 323: check guard/session bounds immediately before subscription and receive;
  retain all existing quote validation, per-leg watermarks, recovery limits,
  virtual positions, fees, and risk rules. No additional process restart.
- 324: compact read-only replay totals, separate eligible/partial, integer
  paise, exact profit-factor and expectancy ratios (null if denominator zero).
  Interrupted, unresolved or unverified journals are excluded from results.
  No prediction or promotion claim.
- 325: compact monitor receipt, offline historical sample comparison. Android
  delivery and active-position/reconnect evidence remain owner-verification
  tasks. No PWA protocol change.

Owner commands: paper325 --summary (only while no worker owns the lock);
paper325 --receipt (live or terminal); paper325 --match YYYY-MM-DD SAMPLE
(post-session audit). Existing probe and full/partial/retry preflight flags
retain their original behavior. Do not run retry on a session with trades.

No broker trading, automatic rearm, secret logging, vault modification,
main merge or PWA publish. Actual provider/network reliability, owner VPS
installation, Android active-position comparison, process-loss recovery,
and three eligible full sessions are not established by local fixture tests.
