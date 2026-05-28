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


class ChatError(Exception):
    pass


async def async_chat_once(
    cfg: ModelConfig,
    prompt: str,
    *,
    system: str | None = None,
    timeout: float = 30.0,
    max_tokens: int = 2000,
) -> str:
    """One chat completion against an agent's 0G provider. Returns reply text."""
    client = AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key,
                         timeout=timeout, max_retries=0)
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    try:
        resp = await client.chat.completions.create(
            model=cfg.model, messages=messages, max_tokens=max_tokens,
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
    content = (getattr(msg, "content", None) or "").strip() if msg else ""
    if not content:
        raise ChatError(f"{cfg.agent}: empty content (reasoning may have eaten max_tokens)")
    return content


async def timed_chat(cfg: ModelConfig, prompt: str, *, system: str | None = None,
                     max_tokens: int = 2000) -> tuple[str, int]:
    """Like async_chat_once but also returns latency_ms (for the receipt trail)."""
    start = time.monotonic()
    text = await async_chat_once(cfg, prompt, system=system, max_tokens=max_tokens)
    return text, int((time.monotonic() - start) * 1000)
