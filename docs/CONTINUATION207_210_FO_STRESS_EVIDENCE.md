# Continuations 207–210 — synthetic F&O stress and evidence reliability

Parent candidate `723d20bc4e5e429170570adec314ebad90a2fcb1` (PR #173). Last verified ancestor `66902cce` passed 5714 tests, one skipped, five subtests on all three Python versions; push/PR CI and credential scan green. Parent/new exact-head validation required.

- 207: isolated fixed-precision depth validation and fill calculation; exact integer participation and cross-multiplied spread/slippage policy tests. No real liquidity or fill probability claim.
- 208: Stage76 exact typed policy, packet and allocation fields; policy bounds rechecked, malformed metadata and duplicate packet digest rejected. Does not establish atomic portfolio authority or change risk caps.
- 209: bounded canonical specialist evidence JSON, depth/node/size checks, detached initial payload, strict digest and identity shape. Content digest is not source authenticity; the returned dict is still mutable and must be revalidated before use.
- 210: reject entry/exit identity reuse in read-only synthetic roundtrip replay; reject non-exact independent review receipt type. Caller assertions are not authenticated source or execution evidence.

29 focused adversarial cases plus strict-warning group. No main merge, broker connectivity, credential use, real trades, strategy promotion, risk-cap changes or performance claims. Fixed precision changes synthetic numerical output representation; check downstream fee/benchmark reproduction on full CI before acceptance. Stage labels are a continuation roadmap, not a production-readiness percentage.
