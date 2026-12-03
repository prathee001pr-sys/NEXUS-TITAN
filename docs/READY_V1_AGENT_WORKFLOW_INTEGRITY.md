# Approved ACE runtime workflow integrity

This batch extends the existing runtime, not the trading authority.
Invalid persisted JSON (duplicate keys, nonfinite numbers, malformed/deep
JSON, oversized data) fails the task terminally without invoking an adapter.
Aggregate tool output is bounded; adapter exception messages are not persisted
verbatim. Existing retry-safe adapter semantics are retained.

The workflow coordinator checks every node shape and approved tool before
starting, pins the normalized complete declaration by SHA-256 to its workflow
ID, and gives each dependency message a deterministic identity. New workflow
replays do not resend consumed messages. Changed plans and legacy workflow
IDs without a pinned plan require manual review. Old task rows and messages
are preserved; no automatic migration or re-execution.

These are cooperative local controls, not authenticated owner approval,
tamper-proof storage, cross-process adapter isolation, a complete agent
registry deployment or a global trading risk boundary. Approval is still
rechecked before adapters; revocation races around trusted callbacks are not
eliminated. Fifteen fabricated regression scenarios added; exact-head CI
required. No real market data, automatic agent promotion, or live orders.
