"""Default values for settings stored in the settings table (all changeable at runtime)."""
import copy


def merged(default: dict, stored: dict | None) -> dict:
    """Recursively overlay stored values on defaults (unknown keys ignored)."""
    out = copy.deepcopy(default)
    for key, value in (stored or {}).items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = merged(out[key], value)
        elif key in out:
            out[key] = value
    return out


# Free-tier request limits per model role. Google changes these, so check AI Studio
# and adjust with /dev sql or a future /dev quota command. "reserve" = fraction kept
# back so moderation (strong model) still works when chat traffic is high.
MODERATION = {
    # Router
    "friend_affinity": 3.0,        # pair affinity at which mid-risk messages count as banter
    "friend_max_conflict": 2,      # ...unless the pair has this many conflict events
    "reaction_window_seconds": 120,
    "context_messages": 10,        # messages before the flagged one given to the judge
    # Ladder (active offense score AFTER adding this offense)
    "ladder": [
        {"below": 2, "action": "warn"},
        {"below": 4, "action": "timeout", "minutes": 10},
        {"below": 6, "action": "timeout", "minutes": 60},
        {"below": 999, "action": "timeout", "minutes": 1440, "review": True},
    ],
    "min_confidence": 0.6,         # below this, no automatic action: case for humans
    "severe_min_timeout_minutes": 1440,  # severity-3 violations that aren't auto-banned: at least 1 day
    # Automatic bans: only where a mistake is very unlikely. Threats are NOT here: people
    # joke "i know where you live" all the time, so threats get a timeout + urgent case.
    # Doxxing bans also need the local filter to have found a real phone/address/coordinates.
    "auto_ban": {"min_confidence": 0.95,
                 "categories": ["doxxing", "scam_spam"],
                 "require_local_signal": ["doxxing"]},
    # Heat meter / nudges
    "heat_window_minutes": 5,
    "heat_threshold": 2.0,
    "nudge_cooldown_minutes": 10,
    # Staff (moderator and above) are never auto-actioned, only flagged as cases.
    "staff_exempt": True,
}

FLOOD = {
    "burst_count": 6, "burst_seconds": 8,              # one person, one channel
    "duplicate_count": 3, "duplicate_seconds": 60,     # same text repeated
    "cross_channel_count": 3,                          # same text in N channels within duplicate_seconds: spam bot
    "mention_limit": 6,                                # user mentions in one message
    "strike_window_minutes": 10,                       # 1st strike: talk; 2nd within window: timeout
    "timeout_minutes": 5,
    "spam_bot_timeout_minutes": 60,
    "channel_burst_count": 20, "channel_burst_seconds": 10, "channel_burst_users": 3,
    "slowmode_seconds": 5, "slowmode_duration_seconds": 120,
}

SIGNATURE_GIF = {
    "enabled": True,
    "url": "https://klipy.com/gifs/futaba-persona-5-1",
    "match": "klipy.com/gifs/futaba-persona-5-1",   # seen in a message (text or embed) -> Oracle echoes it
    "random_chance": 0.02,                           # per member message in chat-enabled channels
    "echo": True,
    "cooldown_seconds": 0,                           # per channel; 0 = none (raise it if it gets spammy)
}

IMAGES = {
    "max_file_mb": 8,
    "storage_cap_mb": 200,         # guard only: /img store is refused past this; nothing moves automatically
    "show_cooldown_seconds": 30,   # per member, for /img show
    "chat_min_replies_between": 8, # Oracle attaches at most one image per this many replies in a channel
    "chat_list_limit": 30,         # image names shown to Oracle
}

KNOWLEDGE = {
    "faq_threshold": 0.88,         # question similarity needed to answer from the FAQ cache
    "rule_threshold": 0.6,         # similarity needed to add a rule to Oracle's prompt (questions only)
    "rules_in_prompt": 2,
}

REPORTS = {
    "per_hour": 5,                 # reports one person can file per hour
    "low_trust_after_rejected": 5, # reporters with this many rejected reports...
    "low_trust_ratio": 0.3,        # ...and an upheld ratio below this get low priority
}

# Free-tier request limits PER MODEL, from AI Studio > Rate limits (2026-11-23). Google changes these:
# update with /dev setting set quota models.<model>.rpd <n>. A model missing here uses "default".
# "reserve" = slice of each daily limit only moderation (priority) calls may use.
QUOTA = {
    "models": {
        "gemini-3.5-flash-lite": {"rpm": 15, "rpd": 500},
        "gemini-3.1-flash-lite": {"rpm": 15, "rpd": 500},
        "gemini-3.5-flash": {"rpm": 5, "rpd": 20},
        "gemini-3.6-flash": {"rpm": 5, "rpd": 20},
        "gemini-3.8-flash": {"rpm": 5, "rpd": 20},
        "gemini-4-hydrogen": {"rpm": 5, "rpd": 20},
        "gemini-3-flash-preview": {"rpm": 5, "rpd": 20},
    },
    "default": {"rpm": 5, "rpd": 20},
    "reserve": 0.1,
    # Non-moderation strong work (memory, rule wordings) uses hydrogen only above this much headroom.
    "strong_optional_headroom": 0.5,
}

PINGS = {
    # Reply to someone who addressed Oracle: ping only if the reply took longer than this.
    "reply_after_seconds": 60,
}

RAPPORT = {
    # Minimum score per tier. Friend also needs min_friend_days since first interaction.
    "tiers": {"stranger": 0, "acquaintance": 5, "regular": 20, "friend": 50},
    "min_friend_days": 14,
    "daily_gain_cap": 6,
    # After this many idle days the score fades toward 0 by fade_per_day.
    "fade_after_days": 30,
    "fade_per_day": 0.5,
    # Minimum tier for recognised people (Oracle never treats them as less familiar than this).
    "tier_floor": {"developer": "friend", "owner": "regular"},
    # Maximum troll intensity for recognised people, whatever their tier.
    # Developer: familiar and warm, but light teasing only (never humiliating).
    "intensity_cap": {"developer": 2, "owner": 2},
    # How often a reply may jab at a recognised person (the rest are warm, witty, no
    # jokes at their expense). Never two jabs in a row. Others aren't limited.
    "jab_chance": {"developer": 0.3, "owner": 0.5},
}

INTERJECT = {
    "enabled": True,
    "min_tier": "regular",           # who Oracle may butt in on (stranger < acquaintance < regular < friend)
    "channel_cooldown_minutes": 45,  # at most one attempt per channel in this window
    "topic_filter": False,           # True = only gaming/tech/internet topics; False = any topic
    "chance": 0.08,                  # per eligible message once the cooldown has passed
    "min_fit": 0.8,                  # model's self-rated persona fit; most moments get skipped
}

CONVERSATION = {
    # After Oracle replies to someone, their next messages in that channel count as
    # addressed to Oracle (no mention needed) for this long. Refreshed on every exchange.
    "follow_up_seconds": 90,
    # Wait this long for someone to finish a multi-message thought before replying once.
    "debounce_seconds": 1.5,
    # Saying the name counts like an @mention ("oracle, ...", "..., oracle?"). Add nicknames here.
    "name_triggers": ["oracle"],
    "name_trigger_enabled": True,
    # A reply that can't be produced within this many seconds is dropped instead of arriving late.
    "reply_budget_seconds": 15,
    # Give up on one model after this long (Flash Lite answers in ~1s; Google's stuck 504s take ~15s).
    "model_call_timeout_seconds": 6,
    # Chat never borrows the hydrogen pool (20/day per model): that quota is for moderation and memory...
    "chat_uses_hydrogen": False,
    # ...except as a one-off when helix is overloaded (not out of quota), and only while hydrogen has more
    # than half of today's allowance left.
    "borrow_hydrogen_when_overloaded": True,
    # When the models are down, say so at most once per channel per this many seconds; stay quiet otherwise.
    "error_notice_cooldown_seconds": 120,
}

CONTEXT = {
    "max_messages": 30,
    "max_age_minutes": 15,
}

# Case handling (Stage 3 reads these).
CASES = {
    # Ping the routed role once when a case opens; no repeated or escalating pings.
    "ping_once": True,
    # If nobody claims a case, Oracle may act on it itself, but only when its own
    # verdict is clear. Human reports have no bot verdict, so they always wait for a human.
    "oracle_auto_intervene": {
        "enabled": True,
        "after_minutes": 15,
        "min_confidence": 0.9,
        "min_severity": 2,
    },
    # Who may use /mod takeover.
    "takeover_min_level": "moderator",
    # Tell reporters the outcome (off for now).
    "notify_reporter": False,
}
