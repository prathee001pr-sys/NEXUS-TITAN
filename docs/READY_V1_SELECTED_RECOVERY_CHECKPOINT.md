# Private selected-account SQLite recovery rehearsal

The selected ledger binds signed operation scope to the canonical original
database path and boundary. Copying the SQLite file to another path and
constructing a new trading ledger is NOT a valid restore.

The existing host-owned selected book may call
export_checkpoint(book, private_new_directory) and separately retain
the returned checkpoint_sha256. It creates one private checkpoint.sqlite
file, using SQLite's online backup API inside a coherent read transaction
(includes committed WAL state). The copy is checked with SQLite quick_check
and the existing signed original-scope replay verifier; state must match
the captured source snapshot. Page budget 32 MiB; backup progress deadline
15 seconds (not a general hard process timeout). No signing key export.
No existing output overwrite. The checkpoint is NOT encrypted; keep it
outside the repo and protected by local access controls.

rehearse_checkpoint(book, private_checkpoint_path,
expected_sha256=retained_digest) copies exact bytes into a private isolated
directory and verifies read-only using the existing original-scope book
object. The checkpoint can be older than current state; it cannot attest
freshness. It cannot replace or create an active ledger, authenticate
owner identity or recover after loss of original verifier configuration.
No automated restore, failover, OS crash/power-loss test, global account
authority or real trading permission. No source data committed.

Eight fabricated tests cover signed hold and stop persistence, historical
checkpoint state, tamper and scope denial, output collision and budget.
Exact-head regression required.
