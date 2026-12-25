# Continuation 161 — repair Stage160 strict SQLite regression

Parent is the failed (not accepted) Continuation160 head `13fbec4ccfe02ec0c9138e447a4f4d34c46bc604`.

## Evidence
Stage160: Python 3.11 and 3.12 each logged 5,305 passed, one skipped and five subtests. Both Python 3.13 jobs failed the strict F&O capital-chain regression with an unclosed SQLite connection warning, reported during a later Stage83 test. The warning's reported location can reflect delayed garbage collection. Exact failed job: https://github.com/prathee001pr-sys/NEXUS-TITAN/actions/runs/46830320924/job/143285480173 .

## Correction
The Stage83 journal-corruption test used sqlite3.Connection as a transaction context without closing it. Wrap it in contextlib.closing while preserving the transaction commit semantics. The production-like synthetic book already closes its connections in a finally block; no runtime ledger change is necessary for this candidate. Add three deterministic tests proving that opened connections cannot execute after normal use, rejected initialization, or interrupted transactions, and that an interrupted transaction rolls back.

Retain the same strict warning group and all existing CI workflows. No warning suppression, skip, risk change, broker operation, live trading or main merge. Exact correction and full CI must pass before moving to unrelated EVOLVE work. The identified fixture leak is a concrete defect; CI must establish whether it fully resolves the observed warning.
