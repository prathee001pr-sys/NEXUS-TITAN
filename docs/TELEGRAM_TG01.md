# TITAN TG01 — Telegram research foundation
Base: Stage 405. Independent integration branch; no changes to existing trading or learning pipelines.
Owner is a subscriber/member, not a channel administrator. Goal: permitted channel-call paper research evaluation, not alerts.
## Scope
- Telegram ingestion, AI development/validation on Telegram content, history access, user account sessions, channel joins, sending and trading are disabled.
- Subscriber membership or administrator permission alone is not sufficient consent. Telegram content licensing terms prohibit AI development/validation use except where an applicable exception is granted with explicit, informed, affirmative, continued scope-specific consent from all relevant users. Establish authorization and applicable platform terms before any actual ingestion or learning. No export or manual-copy workaround.
- Bot API channel updates require bot membership. A subscriber cannot assume that membership or access to channel histories. Optional dedicated bot getMe authentication is independent of channel access and does not verify delivery or membership.
- The local example parser accepts only synthetic examples and independently authored owner notes (not Telegram-derived). No production signals, scoring, evaluation, strategy change, live or broker orders.
- Optional bot check: create a dedicated bot via official @BotFather /newbot; never paste its token in a chat, shell argument, GitHub, or PWA. The VPS hidden prompt uses the token solely to call getMe on the official host, without storing or displaying it. Do not use a personal account OTP or password.
- Next stage: document permitted scope, source provenance, revocation and retention. Only after authorization design a non-executing evaluation with chronological holdout, timestamp integrity, realistic costs and independent risk gates. No profit or loss-free guarantee.
- Readiness remains 8/12 (66.67%); synthetic tests are not operational evidence.
## Official references
https://telegram.org/tos/content-licensing
https://core.telegram.org/api/terms
https://core.telegram.org/bots/faq
https://core.telegram.org/bots/api#getme
https://core.telegram.org/bots/features#botfather
