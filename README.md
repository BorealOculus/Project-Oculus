# Oracle

A Discord bot for a single server: a semi-troll hacker-gremlin persona that chats and moderates. Gemini is the brain.
- **helix:** `gemini-3.5-flash-lite`, used for chat.
- **hydrogen:** `gemini-3.5-flash`, used for judging, memory and rule wordings.

## Running it (Docker, the normal way)

```powershell
docker compose up -d          # start bot + database (also after code changes: add --build)
docker compose logs -f bot    # watch the log
docker compose ps             # status (bot shows "healthy" once connected to Discord)
docker compose restart bot    # restart only the bot
docker compose down           # stop everything (data is kept in Docker volumes)
```

- Both containers use `restart: unless-stopped`, so they come back after crashes and whenever Docker Desktop starts.
- **To start with Windows:** Docker Desktop → Settings → General → **Start Docker Desktop when you sign in**. Also check Task Manager → Startup apps → Docker Desktop is **Enabled**.
- **Only run one copy of the bot.** Don't run `run.ps1` while the container is up; both would answer on the same token.
- **After changing code**, run `docker compose up -d --build`. **After changing only settings**, use `/dev setting` (no rebuild needed).
- **Data lives in Docker volumes:** `oracle_pgdata` (database), `oracle_images` (stored images), `oracle_logs` (logs).
- **The container database** is reachable from this PC only, on port **5433** (user `oracle`; password `DB_PASSWORD` in `.env`).

### Running without Docker (fallback)
`.\run.ps1` uses `.venv` and the local PostgreSQL 18 on port 5432. That's the original setup; its data stays as it was when we moved to Docker.

## Secrets (`.env`, never commit it)
| Key | What |
|---|---|
| `DISCORD_TOKEN`, `GUILD_ID`, `DEVELOPER_IDS` | Discord bot token, your server ID, your user ID |
| `GEMINI_API_KEY`, `MODEL_FAST`, `MODEL_STRONG` | Gemini key and model IDs |
| `ENCRYPTION_KEY` | Encrypts sensitive columns. **Back it up.** If you lose it, encrypted data (evidence, memory notes, facts, report reasons) is unreadable. |
| `DB_PASSWORD`, `DB_RO_PASSWORD`, `POSTGRES_SUPERUSER_PASSWORD` | Container database accounts |
| `DATABASE_URL`, `DATABASE_RO_URL` | Local-Postgres URLs for `run.ps1` (Docker overrides them) |

## Commands

**Everyone**
- `/oracle me`, `/oracle roast on|off`, `/oracle banter on|off`, `/oracle forget`, `/oracle memory`
- `/rules show`, `/rules explain`
- `/report @user`, or right-click a message → Apps → **Report to mods**
- `/img show`, `/img list`

**Helpers and up:** `/faq list`

**Stewards:** case-card buttons for their own channel, and `/mod case` for cases from that channel

**Moderators and up**
- `/mod takeover #channel [minutes] [slowmode]`, `/mod release`
- Case-card buttons (ban included), `/faq add|remove|review`
- `/img add|ref|store|unstore|remove`, `/config show`

**Admins and up:** `/config role|channel set|channel reset|steward|review-channel`, `/rules set|remove|import`

**Owner:** `/config special set|remove`

**Developer:**
- `/dev status|maintenance|reload|logs|sql|scan|say|hold|restart|shutdown`
- `/dev retention`, `/dev user inspect|purge`, `/dev rapport set|score`
- `/dev setting show|set|reset`

## Tuning (`/dev setting`)
`/dev setting show <group>` lists every value; `*` marks the ones you've changed. `/dev setting set <group> <path> <value>` changes one value. The reply tells you which module to `/dev reload`.

| Group | Examples |
|---|---|
| `rapport` | `jab_chance.developer`, `intensity_cap.owner`, `tiers.friend`, `min_friend_days` |
| `moderation` | `friend_affinity`, `reaction_window_seconds`, `ladder`, `auto_ban.min_confidence`, `staff_exempt`, `heat_threshold` |
| `risk` | `sim_floor`, `sim_ceiling`, `mid`, `high` |
| `flood` | `burst_count`, `burst_seconds`, `timeout_minutes`, `slowmode_seconds` |
| `signature_gif` | `random_chance` (0.02), `cooldown_seconds`, `enabled` |
| `knowledge` | `faq_threshold`, `rule_threshold` |
| `conversation` / `pings` / `interject` / `images` / `reports` / `cases` / `decay` / `retention` / `quota` | |

Server-specific words go in `data/lexicon/overrides.json`. The persona is `persona/oracle.md`. Re-run the jailbreak test after editing it:

```powershell
.venv\Scripts\python scripts\redteam.py
```

## How it fits together
| Path | What |
|---|---|
| `cogs/chat.py` | Replies, follow-ups, rapport, jabs, interjections, memory for priority members |
| `cogs/moderation.py` | Flood detection → local risk score → router → wait for the target's reaction → judge → ladder → actions |
| `cogs/casework.py` | Case cards with buttons, reports, takeover |
| `cogs/knowledge.py` | Rules (stored wordings) and the FAQ cache |
| `cogs/images.py`, `cogs/fun.py` | Image library and the signature GIF |
| `cogs/admin.py`, `cogs/dev.py` | Configuration and developer tools |
| `core/` | Logic: llm router, quota, risk, lexicon, judge, ladder, retention, crypto, memory, ... |
| `db/schema.sql` | Schema; applied on every start, safe to re-run |
| `tests/` | Run with `.venv\Scripts\python -m pytest`; needs no API key |

## Out of scope by design
- **Content involving minors:** Oracle doesn't detect or handle it. If the judge flags it, nothing is stored and moderators report it through Discord.
- **Images posted by members** aren't analyzed.
- **No per-user chat limit and no backups** yet (prototype phase).
