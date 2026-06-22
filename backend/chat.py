"""0G Direct/Advanced chat primitive for Buddies-on-Reachy.

Async-first (so motion + FastAPI never block on inference), lifted from the
proven spike_inference.py. Reasoning models on 0G (GLM-5-FP8) need max_tokens
>= 2000 — the enable_thinking:false kwarg is stripped by the 0G proxy, so a high
token budget is the real workaround.
"""

import time

from openai import (
    AsyncOpenAI,
    APIStatusError,
    APIConnectionError,
    APITimeoutError,
)

from config import ModelConfig
import demo_limits


class ChatError(Exception):
    pass


class DemoBudgetError(ChatError):
    """#93 — raised when the public demo's daily 0G call cap is reached.
    Subclasses ChatError so existing `except ChatError` handlers degrade
    gracefully instead of 500-ing."""
    pass


# #103 — when a reasoning model spends the whole budget thinking, the API
# returns empty content. One retry at a bigger budget usually recovers (live
# failure: a short prompt like bare "track this" made GLM-5 reason past 2000
# tokens and the user saw "(Buddy is unavailable: empty content)"). The floor
# keeps mid-size-budget callers (e.g. the 600-token Buddy relay) from
# retrying at a budget that's still all-reasoning. Latency-sensitive callers
# where the failure fallback is acceptable should pass retry_on_empty=False
# instead (the 32-token triage classifier does — its empty-content fallback
# IS the designed default, fall to Buddy).
EMPTY_RETRY_MIN_TOKENS = 3000


async def async_chat_once(
    cfg: ModelConfig,
    prompt: str,
    *,
    system: str | None = None,
    timeout: float = 90.0,   # GLM-5 reasoning at max_tokens=2000 runs ~30s and
                              # longer prompts exceed 30s; 90s avoids false timeouts.
                              # Fast instruct models return in <2s so this only
                              # matters in the GLM-only fallback.
    max_tokens: int = 2000,
    retry_on_empty: bool = True,
) -> str:
    """One chat completion against an agent's 0G provider. Returns reply text.

    Empty content retries ONCE at max(max_tokens * 2, EMPTY_RETRY_MIN_TOKENS)
    because the cause is budget-shaped (#103). Transport/HTTP errors and a
    choiceless response raise immediately — retrying can't fix those, and the
    OpenAI client's own `max_retries` stays 0 on purpose."""
    client = AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key,
                         timeout=timeout, max_retries=0)
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    async def attempt(budget: int) -> str:
        # #93 — count + gate EVERY real 0G call at the lowest layer so the public
        # demo's daily budget can't be bypassed by multi-call turns, /tasks/resume,
        # or the summarizer. Inert unless demo/limits on; over budget -> no API
        # call (the increment only happens when the call is allowed to proceed).
        if not demo_limits.check_and_count_daily():
            raise DemoBudgetError(f"{cfg.agent}: demo daily 0G budget reached")
        try:
            resp = await client.chat.completions.create(
                model=cfg.model, messages=messages, max_tokens=budget,
            )
        except APITimeoutError as e:
            raise ChatError(f"{cfg.agent}: timeout (>{timeout}s)") from e
        except APIConnectionError as e:
            raise ChatError(f"{cfg.agent}: connection failure to {cfg.base_url}: {e}") from e
        except APIStatusError as e:
            body = (e.response.text if e.response is not None else "")[:300]
            raise ChatError(f"{cfg.agent}: HTTP {e.status_code} — {body}") from e

        choices = getattr(resp, "choices", None) or []
        if not choices:
            raise ChatError(f"{cfg.agent}: response had no choices")
        msg = getattr(choices[0], "message", None)
        return (getattr(msg, "content", None) or "").strip() if msg else ""

    content = await attempt(max_tokens)
    if not content and retry_on_empty:
        retry_budget = max(max_tokens * 2, EMPTY_RETRY_MIN_TOKENS)
        print(f"[chat] {cfg.agent}: empty content at max_tokens={max_tokens}, "
              f"retrying once at {retry_budget} (#103)")
        content = await attempt(retry_budget)
    if not content:
        raise ChatError(
            f"{cfg.agent}: empty content (reasoning may have eaten max_tokens"
            + (", even after a doubled-budget retry" if retry_on_empty else "")
            + ")")
    return content


async def timed_chat(cfg: ModelConfig, prompt: str, *, system: str | None = None,
                     max_tokens: int = 2000, timeout: float = 90.0,
                     retry_on_empty: bool = True) -> tuple[str, int]:
    """Like async_chat_once but also returns latency_ms (for the receipt trail).
    `timeout` is forwarded so callers (e.g. the Director precompute) can fail-fast
    on a slow reasoning model and fall back to canned content. Latency covers
    the empty-content retry too — the receipt should show what the turn cost."""
    start = time.monotonic()
    text = await async_chat_once(cfg, prompt, system=system, max_tokens=max_tokens,
                                 timeout=timeout, retry_on_empty=retry_on_empty)
    return text, int((time.monotonic() - start) * 1000)
