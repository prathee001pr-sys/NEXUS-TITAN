# Stage 320: separate WebSocket upgrade and receive timeouts

Owner VPS verification: Stage 319 477 tests passed, isolated websocket 1.7.0 loaded. Default probe timed out at 5.401 seconds. Manual authenticated upgrade with a 15-second timeout returned HTTP 101; close completed; total 12.05 seconds, no subscriptions or orders.

Set upgrade socket timeout to 15 seconds; immediately set receive timeout to 5 seconds after HTTP 101. Preserve all existing stale-quote checks, quote and risk vetoes, session limits, retry cap and no-order policy. Close is bounded at 2 seconds with shutdown in finally. Upgrade and close timings reported separately by the authenticated probe. Timeouts are socket-operation allowances, not a strict total connection deadline.
New paper320 wrapper pins the source and uses existing isolated runtime and owner locks. Same explicit one-time zero-sample retry only; no journal deletion, automatic restart, strategy promotion or vault edits. Actual market-data subscription and VPS endpoint verification remain owner acceptance.
