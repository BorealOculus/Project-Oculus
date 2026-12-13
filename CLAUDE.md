# Project Oracle — CLAUDE.md

A Discord bot for a single (Turkish-speaking) server. It has a semi-troll "hacker gremlin" persona named **Oracle**, chats and moderates. Gemini (free tier, AI Studio key) is the brain; PostgreSQL 18 + pgvector stores everything. Python 3.12, discord.py, slash commands.

`README.md` is the user manual (commands, `/dev setting` groups, file map). Read it first. `features.txt` is the original feature list and `persona/oracle.md` is the persona prompt.

## Status
All 7 design stages are done (started 2026-11-22, hardened 2026-12-06). Current phase: live testing in Discord and tuning.

## How the user works
- **Design in stages, get approval before coding.** For each change, present the design, tradeoffs and open questions, wait for a go-ahead, then build.
- The user is the only developer, a power user with full access.
- Don't bring these up again; the user has decided against them: the paid Gemini tier, a per-user chat rate limit, backups (prototype phase), redirecting links/images in #general, and **anything about minors / child safety** (explicitly out of scope: "we are not cops or professionals"). The only safeguard: if the judge labels content csam, nothing is stored and there's no auto action; humans report through Discord.

## Running
- Normal: Docker. `docker compose up -d` (add `--build` after code changes), `docker compose logs -f bot`.
  - `db` = own image from `db/Dockerfile` (postgres:18 Debian 13 + pgvector 0.8.7), port **5433** on 127.0.0.1 only.
  - `bot` = `Dockerfile` (python:3.12-slim). Both containers are hardened: read_only, cap_drop ALL, no-new-privileges, memory and pids limits.
- Fallback: `.\run.ps1` (uses `.venv` + local Windows PG18 on 5432; exit code 3 = restart). **Never run both at once**: they share the bot token.
- Tests: `.venv\Scripts\python -m pytest` (no API key needed).
- Red teams after persona or judge changes: `scripts\redteam.py` (chat, last result 31/31) and `scripts\redteam_judge.py` (6/6).
- Live tuning without a rebuild: `/dev setting show|set|reset`, then `/dev reload <module>`.

## Moving to a new machine
- `.env` holds every secret, including **`ENCRYPTION_KEY`**. Without it, the encrypted columns (evidence, memory notes, facts, report reasons) are unreadable. Never commit, print or rotate it without asking.
- **The database is NOT in this folder.** It lives in the Docker volumes `oracle_pgdata`, `oracle_images` and `oracle_logs`. Copying the folder alone starts with an empty DB. To move the data: `docker compose exec db pg_dump -U postgres -Fc oracle > oracle.dump` on the old PC, then `pg_restore` into the new `db` container. (Or back up the volumes themselves.)
- `.venv` and `data/models` (local bge-small ONNX embeddings) can be rebuilt; recreate `.venv` from requirements on the new machine.
- The old local Windows PG18 has `listen_addresses='*'` (blocked by the firewall and pg_hba). Changing it was waiting for the user's OK; on a fresh machine, just don't copy that setting.

## Architecture (short)
- `cogs/chat.py`: replies, follow-ups, rapport, jabs, interjections, long-term memory for priority members.
- `cogs/moderation.py`: flood check → local risk score → router → wait up to 2 min for the target's reaction → judge (hydrogen) → ladder → actions.
- `cogs/casework.py`: case cards, reports, per-channel stewards, `/mod takeover`.
- `cogs/knowledge.py`: the 12 server rules (cited in chat/warnings) + FAQ cache with moderator-approved candidates.
- `core/`: llm router + quota, risk, lexicon, normalize, judge, ladder, retention, crypto, memory, secrets_filter, settings_registry, ...
- `db/schema.sql` is applied on every start and is safe to re-run.

## Models and quota (free tier)
- **helix** (chat) = `gemini-3.5-flash-lite` only (15 rpm / 500 rpd). 3.1-flash-lite was removed (15s 504 timeouts). Gemini 2.5 models return 404.
- **hydrogen** (judge, memory, rule wording) = pool of 3.5 / 3.6 / 3.8 flash, 4-hydrogen, 3-flash-preview (5 rpm / 20 rpd each).
- Quota is per model and resets at Pacific midnight; 429 details are parsed. Chat never borrows hydrogen; memory uses it only above 50% headroom.
- Chat: 6s per-model timeout, up to 3 retry rounds in a 15s budget, max 3 concurrent model calls, one error notice per channel per 2 min.
- Flash Lite copies quoted persona examples verbatim, so describe the tone in prompts rather than giving example lines.

## Behaviour decisions (approved)
- **Moderation:** never step into friendly banter or rebuttals. Judge by context: pair relationship scores, the target's reaction, rapport. Intervention first (talk it down), bans only for clearly problematic cases. A clean record gets a warning before any timeout. Threats never auto-ban; severe = at least a 1-day timeout + urgent case. Auto-ban only for doxxing with a local phone/address match, and for scam bots. Friendship softens by at most one tier; the judge doesn't see the offense history. Both banter and roast opt-outs exist.
- **Retention:** false positives 7d, minor 30d, moderate/severe 90d, bans until lifted +30d, metadata 1y. Decay half-lives 30/90/180d.
- **Persona:** intensity ladder mischievous → snarky → gremlin → savage (ceiling 4 for friends). English only, no catchphrases, always helps in the end. Never pings (`allowed_mentions` none bot-wide, `mention_author=False`).
- **Developer treatment:** a respectful sidekick. About 30% of replies get an affectionate jab (intensity ≤2, teasing habits, never competence or work), never twice in a row; owner: cap 2, 50%. The user disliked both constant humiliation and perfect respect.
- **Follow-ups:** 90s conversation window, 2.5s debounce. Only when Oracle was the last other speaker and the message looks English. Also answers when addressed by name (`conversation.name_triggers`). Ignores other bots' commands (`!forage` etc.).
- **Interjections:** Regular tier and up, any topic, max one attempt per channel per 45 min, 8% chance, fit ≥ 0.8, intensity per the author's tier.
- **Long-term memory** (developer, owner, admins): hydrogen summarizes finished conversations into encrypted notes. On by default with a one-time notice; deleted after 180 days unused.
- **Images:** manual library via `/img`; signature GIF posted at 2% random and echoed back. Member images aren't analyzed.
- **Security:** `core/secrets_filter.py` stops password leaks from memory. The normalizer strips Cf invisible characters and maps Cyrillic/Greek look-alikes; doxx matching uses NFKC. Scans: Bandit, Semgrep (via Docker), Trivy.
