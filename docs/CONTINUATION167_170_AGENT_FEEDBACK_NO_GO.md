# Continuations 167–170 — governed agent runtime and research feedback

Base: exact Continuations 163–166 commit b5bc9dec4c231bcaccdba94f9cdeea93eaac225e. Publish only after all eight baseline checks pass.

167: validate declarative types and bounds; repeat prototype checks at approval and serialize create/review transitions.
168: serialize idempotent submission and runtime task claim across instances; reject conflicting task payloads and unknown states, preserve terminal state, enforce typed retry flag and serialize inbox consumption.
169: serialize research-source registration and content-version numbering; validate digest and source identity. Does NOT implement scheduler worker leasing or atomic ingestion with external fetching.
170: stream complete local learning history in chronological order for bounded result retrieval; test an approved runtime agent retrieving older research feedback.

28 targeted test entries plus one strict-warning group. Existing trusted adapter allowlist and execution boundaries retained. Recovery is operator-controlled and must not be invoked on active workers; no automatic replay of interrupted tasks. Approval identity and stored evidence are still local attestations, not cryptographic authentication. No generated-code execution, broker connectivity, live orders, risk changes, or main merge. New CI required.
