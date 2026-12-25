# Stage155 — GitHub Draft PR ancestry verification

Date: 2026-11-18
Status: **prepared candidate, tests and new CI not yet executed**

## Verified baseline

Stage154 Draft PR #154, head `d7920138a3405a634b3ee5de73f826d1ea2d66fe`.
The configured GitHub CI and full-history Secret Scan passed all 8 check runs.
This work must be isolated on a new feature branch; do not merge to `main`.

## Threat model

Stage154 verifies an open Draft PR, exact head/base SHA and refs before and
after the GitHub CI check-run API sequence. However, an exact matching PR
head and all-green CI alone do not prove the head is actually descended
from the PR base, nor that the candidate is on the intended review
lineage. A diverged/behind or unrelated branch should fail closed.

## Implementation

Before evaluating workflow file hashes and GitHub Actions runs, call
the **authenticated backend-only GitHub Compare REST API** for
`base_sha...head_sha` on the fixed, same GitHub repository. Accept only
a response with:
- `status == "ahead"`
- integer `1 <= ahead_by <= 10000` (exclude booleans)
- integer `behind_by == 0` (exclude booleans)
- integer `total_commits == ahead_by`
- `base_commit.sha` and `merge_base_commit.sha` both exactly equal
  the PR's previously observed base SHA.

The existing Stage154 final PR re-read remains mandatory and rejects any
head/base SHA/ref, open/Draft status or source repository drift that occurs
during the extra GitHub compare request or CI queries.

## Validation

Mocked negative tests cover `behind`, `diverged`, `identical`,
missing/mismatched merge-base identity, unsigned/bool/negative/inconsistent
ahead/behind counts, and tampering that would otherwise reuse green CI.
Existing Stage151/152 offline PWA security, Stage153 trusted GitHub
workflow provenance, Stage154 revision fencing, Stage48/49/57 approval,
Stage147/148 Crypto, Stage201–205 Indian F&O, Stage142 actual crash and
full regression must remain passing.

This is **point-in-time remote ancestry verification**, not a signed or
continuous attestation. It is not a deployed private PWA backend, owner
authentication, a guarantee of real NSE F&O data quality, independently
authorized global Risk & Veto, a broker integration, or live trading.

**Release verdict: NO-GO** until all independent external requirements are
verified. Keep Issue #135 open; do not enable live trading, change
repository visibility or merge `main`.
