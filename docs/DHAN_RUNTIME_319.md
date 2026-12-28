# Stage 319: system runtime and controlled no-sample retry

Observed owner VPS: DNS/TCP/TLS reachable, profile active, zero-sample BLOCKED CONNECT, websocket import missing. Owner installed Ubuntu python3-websocket and verified 1.7.0 with isolated Python -IB.
This launcher retains -IBS, explicitly imports the distro package from the root-owned, non-symlink system package path, with trace off. No package install or credential mutation in launcher.
--probe: exclusive idle owner lock, one authenticated WebSocket upgrade then close, zero subscriptions and no order path. Public output excludes URLs and exception text.
--retry-preflight / --retry: only current-day fully replayed BLOCKED CONNECT with zero samples, no STOP, and no earlier blocked archive that day. New launch archives old journal through existing owner-locked launcher; requires RETRY then SIM and fresh index references. No auto restart. Partial window 09:16–14:59:59.
--full-preflight / --full-start, --partial-preflight / --partial-start: clean prior state or strictly replayed previous-day empty CONNECT terminal failure. Existing normal replay and full-day coverage rules unchanged. Actual exchange calendar remains owner verified.
Existing paper306 and partial318 paths are not modified on VPS; use paper319 to access the fixed runtime. No production claim until owner probe and session evidence.
