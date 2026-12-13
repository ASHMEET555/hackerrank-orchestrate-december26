"""Official `google-genai` terminal adapter pinned to `gemini-4-hydrogen`.

Purpose:
    Execute bounded, structured multimodal observation calls against the Gemini
    Developer API via `google-genai` (`client.interactions.create`) with:
      - Explicit `GEMINI_API_KEY` binding from process environment (never logged
        or embedded in code/URLs).
      - Fixed primary model `gemini-4-hydrogen` (never silently substituted).
      - Low thinking (`thinking_level="low"`), bounded output budget
        (`max_output_tokens=2048`), `store=False`, and JSON `response_format`
        matching the per-call handle allowlist schema.
      - Support for inline base64 images/video/audio AND bounded Files API
        upload + guaranteed remote deletion (`client.files.delete`) for large
        videos.
      - At most 2 transient retries with bounded exponential backoff + jitter;
        immediate typed failure on permanent auth/permission/invalid-argument
        errors.
"""

from __future__ import annotations

import base64
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import httpx

GEMINI_DEFAULT_MODEL = "gemini-4-hydrogen"
SCHEMA_VERSION = "phase5.obs_schema.v1"
INLINE_MEDIA_LIMIT_BYTES = 15 * 1024 * 1024  # 15 MiB inline threshold; larger uses Files API


class ProviderPermanentError(RuntimeError):
    """Raised on non-retryable auth, permission, invalid-request, or unsupported-modality errors."""


class ProviderTransientError(RuntimeError):
    """Raised when a retryable rate-limit, timeout, or 5xx error exhausts bounded retries."""


class ProviderQuotaError(ProviderPermanentError):
    """Daily quota is exhausted. Resume after reset rather than retrying this run."""


@dataclass(frozen=True)
class MediaInputPart:
    """One typed multimodal input block transmitted to the provider."""

    kind: str  # "text" | "image" | "video" | "audio"
    mime_type: str | None = None
    text: str | None = None
    data_bytes: bytes | None = None
    file_path: Path | None = None


@dataclass(frozen=True)
class ProviderCallResponse:
    """Normalized response returned by `GeminiMediaAdapter` (or an offline test double)."""

    provider: str
    model_requested: str
    model_returned: str | None
    raw_text: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    cached_input_tokens: int | None
    total_tokens: int | None
    managed_cost_usd: str | None = None


def build_observation_json_schema(allowed_handles: Sequence[str]) -> dict[str, Any]:
    """Build the Gemini-compatible JSON Schema with dynamic per-call handle enum allowlist."""
    handles = sorted(set(allowed_handles))
    return {
        "type": "object",
        "properties": {
            "observations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_handle": {"type": "string", "enum": handles},
                        "source_kind": {
                            "type": "string",
                            "enum": ["image", "video_frame", "video_audio", "ad_copy", "cta"],
                        },
                        "state": {"type": "string", "enum": ["observed", "unclear", "unavailable"]},
                        "claim": {"type": "string"},
                        "exact_quote": {"type": ["string", "null"]},
                        "language": {"type": ["string", "null"]},
                        "card_index": {"type": ["integer", "null"]},
                        "frame_handle": {"type": ["string", "null"]},
                        "start_ms": {"type": ["integer", "null"]},
                        "end_ms": {"type": ["integer", "null"]},
                        "uncertainty_reason": {"type": ["string", "null"]},
                    },
                    "required": [
                        "source_handle",
                        "source_kind",
                        "state",
                        "claim",
                        "exact_quote",
                        "language",
                        "card_index",
                        "frame_handle",
                        "start_ms",
                        "end_ms",
                        "uncertainty_reason",
                    ],
                },
            },
            "unresolved": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_handle": {"type": ["string", "null"]},
                        "source_kind": {"type": ["string", "null"]},
                        "state": {"type": "string", "enum": ["unclear", "unavailable"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["source_handle", "source_kind", "state", "reason"],
                },
            },
        },
        "required": ["observations", "unresolved"],
    }


def _classify_exception(exc: Exception) -> tuple[bool, float | None]:
    """Return `(is_transient, retry_after_s)` without ever leaking secrets."""
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    msg = str(exc).lower()
    if status_code in (400, 401, 403, 404, 422):
        return False, None
    if any(k in msg for k in ("api_key_invalid", "permission_denied", "unauthenticated", "invalid_argument", "not_found")):
        return False, None
    if status_code in (408, 429, 500, 502, 503, 504) or any(
        k in msg for k in ("resource_exhausted", "rate limit", "429", "timeout", "timed out", "unavailable", "503", "500")
    ):
        return True, None
    return False, None


class GeminiMediaAdapter:
    """Terminal Gemini Developer API adapter using official `google-genai` SDK."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        model: str = GEMINI_DEFAULT_MODEL,
        thinking_level: str = "low",
        max_output_tokens: int = 2048,
        timeout_s: float = 45.0,
        overall_timeout_s: float = 95.0,
        max_transient_retries: int = 2,
        file_poll_timeout_s: float = 60.0,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        self.thinking_level = thinking_level
        self.max_output_tokens = max_output_tokens
        self.timeout_s = timeout_s
        self.overall_timeout_s = overall_timeout_s
        self.max_transient_retries = max_transient_retries
        self.file_poll_timeout_s = file_poll_timeout_s
        self._explicit_api_key = api_key
        self._client: Any = None
        self._quota_error: str | None = None

    def _check_quota_response(self, response: httpx.Response) -> None:
        """Intercept long Retry-After before the SDK can sleep inside its retries.

        HTTP timeouts do not bound SDK backoff sleeps. Latch daily exhaustion so
        later probes cannot repeatedly consume the same exhausted quota.
        """
        if response.status_code != 429:
            return
        response.read()
        try:
            delay = float(response.headers.get("retry-after", "0"))
        except ValueError:
            delay = 0.0
        daily = "per day" in response.text.lower() or "daily" in response.text.lower()
        if daily or delay > self.overall_timeout_s:
            self._quota_error = (
                f"Gemini quota exhausted for {self.model}; retry-after={delay:g}s. "
                "Resume after quota reset or enable an adequate billing tier on this project."
            )
            raise ProviderQuotaError(self._quota_error)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        key = self._explicit_api_key if self._explicit_api_key is not None else os.environ.get("GEMINI_API_KEY")
        if not key or not key.strip():
            raise ProviderPermanentError(
                "GEMINI_API_KEY is not set in the process environment. "
                "Export GEMINI_API_KEY before running live Gemini calls."
            )
        try:
            from google import genai
        except ImportError as exc:
            raise ProviderPermanentError(
                "google-genai SDK is not installed. Run `pip install google-genai`."
            ) from exc
        # [PHASE5-TIMEOUT-FIX] Explicitly disable SDK nested retries via official
        # `HttpOptions.retry_options` (`attempts=1` -> `max_retries=1`) AND bind an
        # explicit `httpx.Client` with `httpx.Timeout(self.timeout_s, connect=10.0)`
        # because `google-genai 2.33.0` otherwise leaves `SyncHttpxClient.timeout=None`.
        self._client = genai.Client(
            api_key=key.strip(),
            http_options={
                "timeout": int(self.timeout_s * 1000),
                "retry_options": {"attempts": 1},
                "httpx_client": httpx.Client(
                    timeout=httpx.Timeout(self.timeout_s, connect=10.0),
                    event_hooks={"response": [self._check_quota_response]},
                ),
            },
        )
        return self._client

    def _upload_and_wait(self, client: Any, file_path: Path, mime_type: str) -> Any:
        uploaded = client.files.upload(file=str(file_path), config={"mime_type": mime_type})
        deadline = time.monotonic() + self.file_poll_timeout_s
        cur = uploaded
        while getattr(cur, "state", None) is not None and str(cur.state).upper().endswith("PROCESSING"):
            if time.monotonic() >= deadline:
                raise ProviderTransientError(f"Timed out waiting for Gemini Files API processing on {file_path.name}.")
            time.sleep(2.0)
            cur = client.files.get(name=cur.name)
        if getattr(cur, "state", None) is not None and str(cur.state).upper().endswith("FAILED"):
            raise ProviderPermanentError(f"Gemini Files API processing failed for {file_path.name}.")
        return cur

    def call_observe(
        self,
        *,
        system_prompt: str,
        parts: Sequence[MediaInputPart],
        json_schema: dict[str, Any],
    ) -> ProviderCallResponse:
        """Send one bounded multimodal observation request with at most 2 transient retries."""
        if self._quota_error is not None:
            raise ProviderQuotaError(self._quota_error)
        client = self._get_client()
        uploaded_files: list[Any] = []
        try:
            input_blocks: list[dict[str, Any]] = []
            for p in parts:
                if p.kind == "text":
                    input_blocks.append({"type": "text", "text": p.text or ""})
                elif p.kind in ("image", "video", "audio"):
                    mime = p.mime_type or (
                        "image/jpeg" if p.kind == "image" else ("video/mp4" if p.kind == "video" else "audio/wav")
                    )
                    raw_bytes = p.data_bytes
                    if raw_bytes is None and p.file_path is not None:
                        if p.file_path.stat().st_size > INLINE_MEDIA_LIMIT_BYTES:
                            up = self._upload_and_wait(client, p.file_path, mime)
                            uploaded_files.append(up)
                            input_blocks.append({"type": p.kind, "mime_type": mime, "uri": up.uri})
                            continue
                        raw_bytes = p.file_path.read_bytes()
                    assert raw_bytes is not None
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    input_blocks.append({"type": p.kind, "mime_type": mime, "data": b64})
                else:
                    raise ProviderPermanentError(f"Unsupported MediaInputPart.kind: {p.kind!r}.")

            last_exc: Exception | None = None
            overall_deadline = time.monotonic() + self.overall_timeout_s
            for attempt in range(self.max_transient_retries + 1):
                remaining_overall = overall_deadline - time.monotonic()
                if remaining_overall <= 0:
                    raise ProviderTransientError(
                        f"Gemini overall observation deadline ({self.overall_timeout_s}s) exceeded: {last_exc}"
                    )
                attempt_timeout = min(self.timeout_s, max(1.0, remaining_overall))
                t0 = time.monotonic()
                try:
                    interaction = client.interactions.create(
                        model=self.model,
                        system_instruction=system_prompt,
                        input=input_blocks,
                        generation_config={
                            "thinking_level": self.thinking_level,
                            "max_output_tokens": self.max_output_tokens,
                        },
                        response_format={
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": json_schema,
                        },
                        store=False,
                        timeout=attempt_timeout,
                    )
                    latency_ms = int(round((time.monotonic() - t0) * 1000.0))
                    raw_text = getattr(interaction, "output_text", None) or ""
                    usage = getattr(interaction, "usage", None)
                    in_tok = getattr(usage, "total_input_tokens", None) or getattr(usage, "input_tokens", None)
                    out_tok = getattr(usage, "total_output_tokens", None) or getattr(usage, "output_tokens", None)
                    think_tok = getattr(usage, "total_thought_tokens", None) or getattr(usage, "thinking_tokens", None)
                    cached_tok = getattr(usage, "total_cached_tokens", None) or getattr(usage, "cached_input_tokens", None)
                    tot_tok = getattr(usage, "total_tokens", None)
                    model_ret = getattr(interaction, "model", None) or self.model
                    return ProviderCallResponse(
                        provider=self.provider_name,
                        model_requested=self.model,
                        model_returned=str(model_ret),
                        raw_text=str(raw_text),
                        latency_ms=latency_ms,
                        input_tokens=int(in_tok) if in_tok is not None else None,
                        output_tokens=int(out_tok) if out_tok is not None else None,
                        thinking_tokens=int(think_tok) if think_tok is not None else None,
                        cached_input_tokens=int(cached_tok) if cached_tok is not None else None,
                        total_tokens=int(tot_tok) if tot_tok is not None else None,
                    )
                except Exception as exc:
                    if self._quota_error is not None:
                        raise ProviderQuotaError(self._quota_error) from exc
                    is_transient, retry_after = _classify_exception(exc)
                    if not is_transient:
                        raise ProviderPermanentError(f"Gemini permanent error ({type(exc).__name__}): {exc}") from exc
                    last_exc = exc
                    if attempt < self.max_transient_retries:
                        backoff = retry_after if retry_after is not None else min(10.0, (2.0 ** attempt) + random.uniform(0.1, 0.5))
                        if time.monotonic() + backoff >= overall_deadline:
                            raise ProviderTransientError(
                                f"Gemini overall deadline ({self.overall_timeout_s}s) reached before retry: {exc}"
                            ) from exc
                        time.sleep(backoff)
                    else:
                        break
            raise ProviderTransientError(
                f"Gemini transient error after {self.max_transient_retries + 1} attempts: {last_exc}"
            ) from last_exc
        finally:
            # Always clean up temporary remote Files API uploads
            for up in uploaded_files:
                try:
                    client.files.delete(name=up.name)
                except Exception:
                    pass
