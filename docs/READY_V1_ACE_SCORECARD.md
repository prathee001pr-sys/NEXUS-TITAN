# ACE measured local runtime scorecard
Optional AgentRuntimeReadModel attaches only to a host-supplied existing
AgentRuntime, using a read-only SQLite transaction. Displays bounded
registered identities (presence is not verified human approval) plus
recorded task identities, all five task states, attempts, completion
percentage and terminal success including blocked tasks. Zero task
evidence has no success percentage. This is separate from the 12 EVOLVE
built-in specialists and selected F&O journal. No raw task data,
messages, errors, private paths, credentials or approver names.
Invalid/missing evidence returns blocked without stale figures or DB
creation. The limits are 100 agent identities and 100000 task rows;
query progress deadline is cooperative. No task execution, network,
owner authentication, real market performance or trading authority.
Seven fabricated regression scenarios, exact-head CI required.
