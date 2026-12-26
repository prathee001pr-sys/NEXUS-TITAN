# Stages 295–297: authentication manager, paper-only

Based on Dhan Support API-key FAQ and the DhanHQ-py auth.py implementation
(https://github.com/dhan-oss/DhanHQ-py/blob/main/src/dhanhq/auth.py).
Individual API-key OAuth is three steps: request consent, user completes
Dhan browser login, consume redirect tokenId. API key validity does not
mean a permanent access token. No unattended browser/2FA automation.
The loopback redirect candidate http://127.0.0.1:8765/titan-dhan-callback
has not been verified as accepted by Dhan. No server is opened; if Dhan
accepts the URL, owner manually copies the exact redirect address into a
hidden prompt. If not accepted, stop; do not substitute a public callback.
Never log the temporary consent URL or callback in screenshots or chat.

Stage 295: fixed HTTPS routes with no redirects or raw response logs; strict
owner and independent profile coverage checks. API key and secret exist only
in memory. No PIN, OTP, TOTP seed or browser credentials collected.

Stage 296: explicit owner-authorized import of manually generated WEB token,
and RenewToken GET per Dhan official SDK, attempted only on a still-active WEB
token. OAuth token renewal not assumed supported. Renewal can invalidate
other users of the old token; wrapper locks shared simulator and survey jobs,
but cannot stop external apps. Store a fail-closed tombstone BEFORE consuming
or renewing, atomic replacement after independently confirming profile and
new token validity. Indeterminate failure requires reauthentication; no
automatic retries. Owner-only 0700 directory and 0600 token file, no backups
created. This is access-control protection, not encryption at rest; VPS root
and owner compromise still pose risk. Key/secret are never persisted.

Stage 297: optional owner-started simulator launcher loads a verified token
only after existing SIM confirmation and owner lock acquisition; validates
coverage through 15:30 IST before creating journal or forking. Original
sim280 launcher, strategy, loss caps, PWA, audit and order prohibitions are
unchanged. No automatic schedules, no unattended renewals enabled. Actual
provider handshake, renewal acceptance, real worker and PWA evidence remain
pending. Fixed readiness 8/12. First deploy only health check; use a manually
generated WEB token first to independently verify renewal. Existing paper
journals not changed by setup.
