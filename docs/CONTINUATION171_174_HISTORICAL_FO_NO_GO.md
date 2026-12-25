# Continuations 171–174: historical F&O intake and causal alignment

Exact verified parent 8b55a8c2ce23af21da6514deaba47c46886f239e: 5394 passed, 1 skipped, 5 subtests, 8/8 checks.

171: common descriptor-based bounded reads for futures and options. Reject symlinks/nonregular sources, growth, truncation and metadata changes. Read at most initial file size plus one byte. Hard ceilings on option file and row budgets.
172: charge actual imported bytes to bundle and catalog limits; bounded final rehash within each bundle; refuse invalid dataset IDs and exhausted catalog budget before importing the next partition.
173: reject ambiguous contract lookup, detach calendar maps from caller-owned objects, honor explicit empty special sessions, validate weekday/date keys. Calendar is still local mutable configuration, not official evidence.
174: verify nested preflight flags, source digest inventory and grid counts and reject overlapping futures bars and replayed option digests in completed-bar as-of pipeline.

22 targeted test entries plus one strict-warning group. Existing APIs preserved with defaulted additive byte-count fields; no data download or licensed data authenticated. Read checks do not guarantee immutable whole filesystem, vendor identity, real market coverage or profitable backtest. No trading or permissions change, no main merge. New CI pending.
