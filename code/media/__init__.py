"""Phase 5 grounded creative inspection package (`code/media/`).

Exports the typed creative inspection contract (`inspect_creative`), local
pixel/stream decoders (`decode.py`), structural inventory reconciler
(`inventory.py`), and prompt-injection/observation validators (`safety.py`).
"""

from .decode import (
    DecodedImageInfo,
    ExtractedAudioClip,
    ExtractedFrame,
    VideoStreamProbe,
    decode_image_full_pixels,
    extract_audio_wav,
    extract_targeted_frames,
    extract_uniform_frames,
    probe_video_stream,
    sha256_file,
)
from .inspect import inspect_creative
from .inventory import (
    MediaInventoryReport,
    SegmentReconciliationRecord,
    run_local_media_inventory,
)
from .safety import (
    InjectionScanResult,
    escape_untrusted_text,
    scan_for_prompt_injection,
    validate_observation_payload,
)
from .types import (
    ALLOWED_OBSERVATION_STATES,
    ALLOWED_ROUTE_NAMES,
    ALLOWED_SOURCE_KINDS,
    CreativeInspectionRequest,
    CreativeInspectionResult,
    MediaDecodeError,
    MediaSecurityError,
    NormalizedCrop,
    ObservationItem,
    ObservationPayload,
    ObservationValidationError,
    TimeIntervalMs,
    UnresolvedItem,
)

__all__ = [
    "ALLOWED_OBSERVATION_STATES",
    "ALLOWED_ROUTE_NAMES",
    "ALLOWED_SOURCE_KINDS",
    "CreativeInspectionRequest",
    "CreativeInspectionResult",
    "DecodedImageInfo",
    "ExtractedAudioClip",
    "ExtractedFrame",
    "InjectionScanResult",
    "MediaDecodeError",
    "MediaInventoryReport",
    "MediaSecurityError",
    "NormalizedCrop",
    "ObservationItem",
    "ObservationPayload",
    "ObservationValidationError",
    "SegmentReconciliationRecord",
    "TimeIntervalMs",
    "UnresolvedItem",
    "VideoStreamProbe",
    "decode_image_full_pixels",
    "escape_untrusted_text",
    "extract_audio_wav",
    "extract_targeted_frames",
    "extract_uniform_frames",
    "inspect_creative",
    "probe_video_stream",
    "run_local_media_inventory",
    "scan_for_prompt_injection",
    "sha256_file",
    "validate_observation_payload",
]
