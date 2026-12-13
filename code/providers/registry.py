"""Lazy provider registry separating media vision, audio QA, speech ASR, and reasoning roles.

Important invariants:
    - Default `MEDIA_PROVIDER` is `"local"` and default `REASONING_PROVIDER` is `"local"`,
      requiring zero API keys and making zero external requests.
    - Cloud providers (`gemini`, `groq`) are explicit opt-in only; local failures
      (missing weights, OOM, timeout) NEVER silently fail over to paid/remote APIs.
"""

from __future__ import annotations

import os
from typing import Any

SUPPORTED_MEDIA_PROVIDERS = frozenset({"local", "gemini"})
SUPPORTED_REASONING_PROVIDERS = frozenset({"local", "groq"})


def get_media_provider_name(explicit: str | None = None) -> str:
    val = (explicit if explicit is not None else os.environ.get("MEDIA_PROVIDER", "local")).strip().lower()
    if val not in SUPPORTED_MEDIA_PROVIDERS:
        raise ValueError(f"Unsupported MEDIA_PROVIDER={val!r}; allowed={sorted(SUPPORTED_MEDIA_PROVIDERS)}.")
    return val


def get_reasoning_provider_name(explicit: str | None = None) -> str:
    val = (explicit if explicit is not None else os.environ.get("REASONING_PROVIDER", "local")).strip().lower()
    if val not in SUPPORTED_REASONING_PROVIDERS:
        raise ValueError(f"Unsupported REASONING_PROVIDER={val!r}; allowed={sorted(SUPPORTED_REASONING_PROVIDERS)}.")
    return val


def create_vision_adapter(*, provider: str | None = None, candidate: str = "qwen3_vl", **kwargs: Any) -> Any:
    """Lazily instantiate the requested vision adapter without importing unused backends."""
    pname = get_media_provider_name(provider)
    if pname == "local":
        from .local import LocalVisionAdapter
        return LocalVisionAdapter(candidate=candidate, **kwargs)
    from .gemini import GeminiMediaAdapter
    return GeminiMediaAdapter(**kwargs)


def create_audio_adapter(*, provider: str | None = None, **kwargs: Any) -> Any:
    """Lazily instantiate the requested general audio QA adapter."""
    pname = get_media_provider_name(provider)
    if pname == "local":
        from .local import LocalAudioAdapter
        return LocalAudioAdapter(**kwargs)
    from .gemini import GeminiMediaAdapter
    return GeminiMediaAdapter(**kwargs)


def create_asr_adapter(*, provider: str | None = None, **kwargs: Any) -> Any:
    """Lazily instantiate the local CPU INT8 Whisper ASR adapter."""
    pname = get_media_provider_name(provider)
    if pname == "local":
        from .local import LocalWhisperASR
        return LocalWhisperASR(**kwargs)
    raise ValueError("Cloud ASR is not enabled by default; use local Systran/faster-whisper-small.")


def create_reasoning_adapter(*, provider: str | None = None, **kwargs: Any) -> Any:
    """Lazily instantiate the requested text reasoning adapter (`local` or explicit `groq`)."""
    pname = get_reasoning_provider_name(provider)
    if pname == "local":
        from .local import LocalReasoningAdapter
        return LocalReasoningAdapter(**kwargs)
    from .groq import GroqReasoningAdapter
    return GroqReasoningAdapter(**kwargs)
