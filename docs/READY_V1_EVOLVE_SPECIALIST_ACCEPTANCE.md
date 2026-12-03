# Fixed local EVOLVE specialist acceptance

Run python scripts/run_evolve_specialist_acceptance.py.
This uses the existing 12 specialist classes with fabricated evidence,
a temporary SQLite store and a tiny research source fixture. It checks
learning, synthesis, weakness analysis, proposal creation, code review
without source modification, built-in strategy comparison, coordinator
status, audit count and the explicit promotion denial. QA intentionally
has no independently executed external test receipt and stays incomplete.
The red-team pass is scoped to the supplied candidate only.

Explicit llm_enabled=False bypasses provider environment discovery.
The existing supervised runner --llm-disabled now selects that mode at
construction. QA no longer accepts truthy nonboolean test claims or
reports PASS without inspecting any source. Its caller-supplied test
claim is still not independent CI verification.

The report does not certify all deployed agents, real-market accuracy,
owner approval, independent security, autonomous self-improvement or
trading permission. Eight fabricated tests; exact-head CI required.
