# Coherent selected synthetic ledger reads during writer contention

Existing snapshot_local_synthetic_portfolio already uses a read
transaction. The older inspect and inspect_local_synthetic_risk_state
methods read multiple queries in SQLite autocommit mode; a writer could
commit between the head and event reads, producing a false integrity
failure or mixed risk/head revision. Both now explicitly use a read
transaction, matching the existing snapshot model. The two risk views
enforce the same upper revision bound as mutation and reopen paths.

Five fabricated scenarios exercise forced interleaving of reader head
read and a writer commit, two independent book handles with concurrent
signed requests (different and duplicate operation), and malformed risk
revision. The same selected SQLite file remains authoritative for these
tests. No actual parallel broker activity, global multi-ledger control,
OS credential isolation or real crash recovery is claimed. No changes to
risk policy or permissions. Exact-head regression required.
