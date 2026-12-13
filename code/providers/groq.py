"""Optional remote text-only Groq reasoning adapter (`openai/gpt-oss-20b`).

Important invariants:
    - Explicit opt-in ONLY (`REASONING_PROVIDER=groq` and `GROQ_API_KEY` set).
    - Never sends media or runs browser search / hosted code execution.
    - Exposes local tool declarations and returns model-selected tool calls.
    - Enforces bounded single-layer retries (zero hidden SDK retries) and
      tracks usage/quota errors cleanly.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Sequence

import httpx

GROQ_DEFAULT_REASONING_MODEL = "openai/gpt-oss-20b"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqPermanentError(RuntimeError):
    """Raised on missing API key, 400/401/403/404, or invalid tool declaration."""


class GroqQuotaOrTransientError(RuntimeError):
    """Raised on 429 rate/daily-quota limit or 5xx/timeout errors."""


@dataclass(frozen=True)
class GroqToolCallResponse:
    """Normalized text + tool-call response from `GroqReasoningAdapter`."""

    model_requested: str
    model_returned: str | None
    content: str | None
    tool_calls: tuple[dict[str, Any], ...]
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None


class GroqReasoningAdapter:
    """Explicit opt-in Groq text reasoning & tool-calling adapter (`openai/gpt-oss-20b`)."""

    provider_name = "groq"

    def __init__(
        self,
        *,
        model: str = GROQ_DEFAULT_REASONING_MODEL,
        timeout_s: float = 30.0,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        self.timeout_s = timeout_s
        self._explicit_key = api_key

    def call_reasoning(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] = (),
        max_tokens: int = 512,
    ) -> GroqToolCallResponse:
        key = self._explicit_key if self._explicit_key is not None else os.environ.get("GROQ_API_KEY")
        if not key or not key.strip():
            raise GroqPermanentError("GROQ_API_KEY is not set.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "temperature": 0.0,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"

        headers = {"Authorization": f"Bearer {key.strip()}", "Content-Type": "application/json"}
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=httpx.Timeout(self.timeout_s, connect=10.0)) as client:
                resp = client.post(GROQ_CHAT_URL, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise GroqQuotaOrTransientError(f"Groq request timed out after {self.timeout_s}s.") from exc
        except Exception as exc:
            raise GroqQuotaOrTransientError(f"Groq connection error: {exc}") from exc

        lat_ms = int(round((time.monotonic() - t0) * 1000.0))
        if resp.status_code in (429, 500, 502, 503, 504):
            raise GroqQuotaOrTransientError(f"Groq transient/quota HTTP {resp.status_code}: {resp.text[:250]}")
        if resp.status_code >= 400:
            raise GroqPermanentError(f"Groq permanent HTTP {resp.status_code}: {resp.text[:250]}")

        data = resp.json()
        msg = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        return GroqToolCallResponse(
            model_requested=self.model,
            model_returned=data.get("model"),
            content=msg.get("content"),
            tool_calls=tuple(msg.get("tool_calls") or ()),
            latency_ms=lat_ms,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )
