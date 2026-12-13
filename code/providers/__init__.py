"""Phase 5 provider adapters, durable observation cache, usage ledger, and checkpointing."""

from .cache import ObservationCache, build_observation_cache_key
from .checkpoint import PilotCheckpointStore
from .gemini import (
    GEMINI_DEFAULT_MODEL,
    GeminiMediaAdapter,
    ProviderPermanentError,
    ProviderTransientError,
    build_observation_json_schema,
)
from .groq import (
    GroqPermanentError,
    GroqQuotaOrTransientError,
    GroqReasoningAdapter,
    GroqToolCallResponse,
)
from .local import (
    LOCAL_MODEL_CATALOG,
    LlamaCppServerManager,
    LocalAudioAdapter,
    LocalReasoningAdapter,
    LocalRuntimeError,
    LocalVisionAdapter,
    LocalWhisperASR,
)
from .registry import (
    create_asr_adapter,
    create_audio_adapter,
    create_reasoning_adapter,
    create_vision_adapter,
    get_media_provider_name,
    get_reasoning_provider_name,
)
from .usage import (
    PRICING_VERSION,
    BudgetExceededError,
    ExternalPermissionError,
    UsageLedger,
    UsageRecord,
    estimate_gemini_cost_usd,
)

__all__ = [
    "BudgetExceededError",
    "ExternalPermissionError",
    "GEMINI_DEFAULT_MODEL",
    "GeminiMediaAdapter",
    "GroqPermanentError",
    "GroqQuotaOrTransientError",
    "GroqReasoningAdapter",
    "GroqToolCallResponse",
    "LOCAL_MODEL_CATALOG",
    "LlamaCppServerManager",
    "LocalAudioAdapter",
    "LocalReasoningAdapter",
    "LocalRuntimeError",
    "LocalVisionAdapter",
    "LocalWhisperASR",
    "ObservationCache",
    "PRICING_VERSION",
    "PilotCheckpointStore",
    "ProviderPermanentError",
    "ProviderTransientError",
    "UsageLedger",
    "UsageRecord",
    "build_observation_cache_key",
    "build_observation_json_schema",
    "create_asr_adapter",
    "create_audio_adapter",
    "create_reasoning_adapter",
    "create_vision_adapter",
    "estimate_gemini_cost_usd",
    "get_media_provider_name",
    "get_reasoning_provider_name",
]
