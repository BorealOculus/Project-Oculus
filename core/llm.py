"""Model router: helix ("fast") by default, hydrogen ("strong") as fallback / judge.

Every call asks for structured JSON. A reply is "unusable" if it's empty, blocked,
cut off, not valid JSON, or missing required keys; the router then retries once on
the strong model. Message content is never logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol

from core.ratelimit import QuotaGuard

log = logging.getLogger(__name__)


class Unusable(Exception):
    pass


class QuotaExhausted(Exception):
    pass


@dataclass
class LLMResult:
    data: dict
    role: str
    model: str


class Backend(Protocol):
    async def generate(self, *, model: str, system: str, contents: str, schema: dict,
                       temperature: float, max_tokens: int) -> tuple[str | None, str]:
        """Returns (text, finish_reason)."""


class RateLimited(Exception):
    def __init__(self, daily: bool = False, retry_after: float | None = None) -> None:
        super().__init__("daily quota" if daily else f"rate limited (retry in {retry_after or '?'}s)")
        self.daily = daily
        self.retry_after = retry_after


def parse_rate_limit(details) -> RateLimited:
    """Read Google's 429 details: which quota (per day / per minute) and how long to wait."""
    daily, retry = False, None
    try:
        items = (details or {}).get("error", {}).get("details", []) if isinstance(details, dict) else []
        for item in items:
            kind = item.get("@type", "")
            if kind.endswith("QuotaFailure"):
                for v in item.get("violations", []):
                    qid = (v.get("quotaId", "") + v.get("quotaMetric", "")).lower()
                    if "perday" in qid or "per_day" in qid:
                        daily = True
            elif kind.endswith("RetryInfo"):
                delay = str(item.get("retryDelay", "")).rstrip("s")
                retry = float(delay) if delay else None
    except (AttributeError, TypeError, ValueError):
        pass
    return RateLimited(daily=daily, retry_after=retry)


class ApiError(Exception):
    """Non-retryable API error; message is 'code STATUS' only (never content)."""


class Overloaded(Exception):
    """Model returned 503/504: busy right now, try the other model and back off briefly."""


class GeminiBackend:
    def __init__(self, api_key: str, timeout_seconds: float = 20) -> None:
        from google import genai  # imported lazily so tests don't need it configured
        from google.genai import types

        self._client = genai.Client(api_key=api_key,
                                    http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)))

    async def generate(self, *, model, system, contents, schema, temperature, max_tokens, thinking_level=None):
        from google.genai import errors, types

        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            max_output_tokens=max_tokens,
            response_mime_type="application/json",
            response_json_schema=schema,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            # Thinking tokens count toward max_output_tokens on thinking models. thinking_level is a
            # Gemini 3+ option; older models would reject it.
            thinking_config=(types.ThinkingConfig(thinking_level=thinking_level)
                             if thinking_level and not model.startswith("gemini-2") else None),
        )
        try:
            resp = await self._client.aio.models.generate_content(model=model, contents=contents, config=config)
        except errors.ClientError as exc:
            if exc.code == 429:
                raise parse_rate_limit(getattr(exc, "details", None)) from exc
            raise ApiError(f"{exc.code} {exc.status}") from exc
        except errors.ServerError as exc:
            if exc.code in (503, 504):
                raise Overloaded(f"{exc.code} {exc.status}") from exc
            raise ApiError(f"{exc.code} {exc.status}") from exc
        if resp.prompt_feedback and resp.prompt_feedback.block_reason:
            return None, "BLOCKED"
        if not resp.candidates:
            return None, "NO_CANDIDATES"
        finish = resp.candidates[0].finish_reason
        return resp.text, (finish.name if finish else "UNSPECIFIED")


def parse_structured(text: str | None, finish: str, required: list[str]) -> dict:
    if finish != "STOP":
        raise Unusable(f"finish_reason={finish}")
    if not text or not text.strip():
        raise Unusable("empty")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise Unusable("invalid json") from None
    if not isinstance(data, dict):
        raise Unusable("not an object")
    missing = [k for k in required if k not in data]
    if missing:
        raise Unusable(f"missing keys {missing}")
    return data


class Router:
    """Two pools: "fast" (helix, chat) and "strong" (hydrogen, judge/memory). Each pool is an ordered
    list of models with their own quotas; the router walks the pool and skips busy/exhausted models."""

    def __init__(self, backend: Backend, quota: QuotaGuard, models: dict[str, str | list[str]],
                 persist: Callable[[dict], Awaitable[None]] | None = None,
                 timeout_seconds: float = 20, overload_backoff_seconds: float = 20,
                 overload_retry_delay: float = 1.5, max_concurrent: int = 3) -> None:
        self.backend = backend
        self.max_concurrent = max_concurrent
        self._semaphore: asyncio.Semaphore | None = None
        self.quota = quota
        self.pools: dict[str, list[str]] = {k: ([v] if isinstance(v, str) else list(v)) for k, v in models.items()}
        self.models = {k: v[0] for k, v in self.pools.items() if v}  # primary model per pool (for display)
        self._persist = persist
        self.timeout = timeout_seconds
        self.overload_backoff = overload_backoff_seconds
        self.overload_retry_delay = overload_retry_delay

    def _save(self) -> None:
        if self._persist:
            task = asyncio.get_running_loop().create_task(self._persist(self.quota.snapshot()))
            task.add_done_callback(
                lambda t: not t.cancelled() and t.exception() and log.warning("quota persist failed"))

    async def ask(self, *, system: str, contents: str, schema: dict, role: str = "fast",
                  fallback: bool = True, priority: bool = False, temperature: float = 0.9,
                  max_tokens: int = 512, thinking_level: str | None = None,
                  budget: float | None = None, call_timeout: float | None = None,
                  max_rounds: int = 3, overload_fallback: bool = False) -> LLMResult:
        """Walk the pool(s) until a model answers.

        budget: total seconds this call may take (chat uses ~15s so replies never arrive half a minute
        late). call_timeout: give up on one model after this long (Flash Lite normally answers in ~1s; a stuck
        504 takes ~15s). When every model failed only because Google was overloaded and time is left, the
        overloaded ones get more rounds (up to max_rounds) after short pauses: those spikes clear in seconds.
        overload_fallback: when the pool is only OVERLOADED (not out of quota), borrow the other pool once,
        but hydrogen only while it has more than strong_optional_headroom left (moderation stays protected).
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget if budget else None
        candidates = [(role, m) for m in self.pools[role]]
        if fallback:
            other = "strong" if role == "fast" else "fast"
            # Non-priority work may borrow hydrogen only while it has plenty left; the judge's share stays protected.
            if other == "fast" or priority or self.strong_headroom() >= self.quota.limits.get(
                    "strong_optional_headroom", 0.5):
                candidates += [(other, m) for m in self.pools.get(other, [])]
        required = list(schema.get("required", []))
        last_error: Exception = QuotaExhausted(role)
        overloaded: set[str] = set()

        def remaining() -> float:
            return float("inf") if deadline is None else deadline - loop.time()

        retry_now: set[str] = set()
        borrowed: list[tuple[str, str]] = []
        for round_no in range(1, max_rounds + 1):
            round_candidates = candidates
            if round_no > 1:
                retry_now, overloaded = overloaded, set()
                if overload_fallback and not borrowed and retry_now:
                    other = "strong" if role == "fast" else "fast"
                    if other == "fast" or self.strong_headroom() >= self.quota.limits.get(
                            "strong_optional_headroom", 0.5):
                        borrowed = [(other, m) for m in self.pools.get(other, [])
                                    if (other, m) not in candidates]
                        if borrowed:
                            log.info("%s pool overloaded; borrowing %s once", role, other)
                pause = min(self.overload_retry_delay * (round_no - 1), 3)
                if not retry_now or remaining() < pause + 3:
                    break
                await asyncio.sleep(pause)
                log.info("all models busy; round %s with %s", round_no, sorted(retry_now))
                # Borrowed models get one try (round 2), before the busy ones are retried.
                round_candidates = (borrowed if round_no == 2 else []) + [c for c in candidates if c[1] in retry_now]
            for pool, model in round_candidates:
                if remaining() < 2:
                    last_error = asyncio.TimeoutError()
                    break
                # Later rounds retry models benched for overload; quota limits still apply.
                if not self.quota.available(model, priority=priority,
                                            ignore_bench=round_no > 1 and model in retry_now):
                    if self.quota.only_benched(model, priority=priority):
                        # Benched because ANOTHER request just saw a 503: retry it in the next round
                        # instead of failing this request instantly.
                        overloaded.add(model)
                        last_error = Overloaded("benched after a recent 503")
                    elif not isinstance(last_error, (Overloaded, Unusable, asyncio.TimeoutError)):
                        last_error = QuotaExhausted(model)
                    continue
                self.quota.record(model)
                self._save()
                try:
                    async with self._slots():
                        text, finish = await asyncio.wait_for(
                            self.backend.generate(model=model, system=system, contents=contents, schema=schema,
                                                  temperature=temperature, max_tokens=max_tokens,
                                                  **({"thinking_level": thinking_level} if thinking_level else {})),
                            timeout=max(1.0, min(call_timeout or self.timeout, self.timeout, remaining())))
                    data = parse_structured(text, finish, required)
                except RateLimited as exc:
                    if exc.daily:
                        self.quota.exhaust_for_today(model)
                        log.warning("%s daily quota used up (Google); benched until the Pacific reset", model)
                    else:
                        wait = exc.retry_after or 60
                        self.quota.block(model, wait)
                        log.warning("%s rate limited (Google); benched %ss", model, int(wait))
                    last_error = QuotaExhausted(model)
                    continue
                except (Overloaded, asyncio.TimeoutError) as exc:
                    self.quota.block(model, self.overload_backoff)
                    self.quota.refund(model)  # turned away, no work done: doesn't count toward today
                    overloaded.add(model)
                    last_error = exc
                    log.warning("%s %s; benched %ss", model, str(exc) or "timed out", int(self.overload_backoff))
                    continue
                except Unusable as exc:
                    last_error = exc
                    log.info("%s reply unusable (%s)", model, exc)
                    continue
                except Exception as exc:  # network / API errors
                    last_error = exc
                    log.warning("%s call failed: %s %s", model, exc.__class__.__name__,
                                exc if isinstance(exc, ApiError) else "")
                    continue
                if round_no > 1:
                    self.quota.unblock(model)  # it recovered: don't keep it benched
                return LLMResult(data=data, role=pool, model=model)
        raise last_error

    def _slots(self) -> asyncio.Semaphore:
        """At most `max_concurrent` model calls at once: a burst of messages queues instead of
        hammering Google (and every model's per-minute limit) all at the same moment."""
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrent)
        return self._semaphore

    def strong_headroom(self) -> float:
        return self.quota.headroom(self.pools.get("strong", []))

    def usage_lines(self) -> list[str]:
        lines = []
        for pool, label in (("fast", "helix"), ("strong", "hydrogen")):
            if pool in self.pools:
                left = self.quota.headroom(self.pools[pool])
                lines.append(f"**{label}** ({left:.0%} of today left)")
                lines += [f"  {line}" for line in self.quota.usage(self.pools[pool])]
        return lines
