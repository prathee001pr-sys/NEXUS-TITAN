# TITAN 341–347 — owner evidence tools

Paper-only successor to 340. No change to strategy, broker order paths, token storage, PWA, or existing worker. No automatic starts, renewal, promotion or gate changes.

- 341: `--auth-plan` checks owner lock and IST safety window without reading credentials. Lifecycle proof requires exclusive owner lock and data lock, no market window, explicit owner confirmation, and all other token users stopped. `--auth-expiry` / `--auth-revoke` only in a planned off-market owner exercise; revocation is manual, potentially invalidates other apps; fresh token input hidden, never persisted. No actual provider lifecycle proof by local tests. Do not run during active paper.
- 342: `--recovery-drill` forks only a synthetic child in an isolated temporary directory, writes real SQLite journal rows, checks lock, sends SIGKILL to its own child, waits, verifies interrupted open/flat prefixes and denied next-day launch. No production worker or market recovery proof.
- 343: `--monitor-watch` eight server receipts at two-second intervals; compare same sample in Android, including leg, units, cash, net, fees, risk state and timestamp. No phone verification claim.
- 344: `--daily-evidence` compact read-only accepted/partial evidence, denies active worker.
- 345: `--gate-audit` keeps existing owner-verified 8/12 register fixed; 3 full-day threshold requires owner review; no automatic gates.
- 346: `--history-check` local archive audit only, no historical downloads or live quotes.
- 347: `--evolve-check` summarizes eligible/partial/excluded research days; no selection, weight changes, independent holdout claim, or promotion.

After 29 Dec session ends, install pinned wrapper and run recovery drill, daily evidence and gate audit. Do not stop a live worker or revoke during a session. The reported 29 Dec start was partial; does not qualify for full-day credit. Reported token expiry 30 Dec 09:21 IST does not span next full session. Verify calendar, import fresh token before next full preflight, obtain explicit owner start. The original 09:00–09:14:59 IST full-session start window remains. 
