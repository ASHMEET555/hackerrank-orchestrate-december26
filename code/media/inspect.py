"""Reusable on-demand `inspect_creative` service with strict case/provenance binding.

Purpose:
    Provide the single Phase 5 entry point (`inspect_creative`) that future
    Phase 6 investigators will call on demand to inspect images, videos, audio,
    ad copy, and CTAs for 1 or 2 authorized ads within a scoped `CaseEvidence`.

Important invariants:
    - Zero authority over spend, winners, or budgets.
    - Binds `case_id`, `campaign_id`, authorized client/peer `ad_id`, card
      index, content SHA-256, and visible `video_segments` (`<= as_of`) strictly
      in Python. Rejects unreturned ad IDs, arbitrary paths/URLs, missing cards,
      foreign cases, or late playback reports.
    - Supports three comparable video routes (`native_video`, `uniform_frames`,
      `targeted_frames`) plus `image_only` and `text_only`.
    - Enforces at most ONE schema repair per inspection (or shared repair budget
      passed via `repair_budget=[remaining]`), same model and evidence, with
      exact sanitized validation errors. After a second malformed response,
      returns a typed `status="failed_validation"` result instead of retrying
      indefinitely.
    - Every cache hit is rebound to the CURRENT case's authorized handles and
      visible `video_segments` so shared assets never leak foreign citations.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from context.case import CaseEvidence
from load.models import AdRecord
from providers.cache import (
    ObservationCache,
    build_observation_cache_key,
    rebind_cached_payload_to_handles,
)
from providers.gemini import (
    GEMINI_DEFAULT_MODEL,
    GeminiMediaAdapter,
    MediaInputPart,
    ProviderPermanentError,
    ProviderTransientError,
    SCHEMA_VERSION,
    build_observation_json_schema,
)
from providers.local import LocalRuntimeError
from providers.registry import create_vision_adapter
from providers.usage import (
    BudgetExceededError,
    ExternalPermissionError,
    UsageLedger,
    UsageRecord,
    estimate_gemini_cost_usd,
    utc_now_iso,
)

from .decode import (
    extract_audio_wav,
    extract_targeted_frames,
    extract_uniform_frames,
    load_image_jpeg_bytes,
    probe_video_stream,
    sha256_file,
)
from .safety import (
    HandleDescriptor,
    escape_untrusted_text,
    scan_for_prompt_injection,
    validate_observation_payload,
)
from .types import (
    CreativeInspectionRequest,
    CreativeInspectionResult,
    MediaSecurityError,
    ObservationValidationError,
    TimeIntervalMs,
)

PROMPT_VERSION = "observe.v2.frame_evidence"
DEFAULT_PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "observe.md"


def load_observe_prompt(prompt_path: Path = DEFAULT_PROMPT_PATH) -> tuple[str, str]:
    """Load `prompts/observe.md` and return `(prompt_text, sha256_hex)`."""
    text = prompt_path.read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_authorized_ads_and_segments(
    case: CaseEvidence,
    ad_ids: tuple[str, ...],
    *,
    delivery_id: str | None = None,
) -> tuple[dict[str, AdRecord], dict[str, tuple[tuple[str, int, int], ...]]]:
    """Resolve 1–2 requested `ad_ids` strictly against `case`'s visible client & peer deliveries."""
    ads_by_id: dict[str, AdRecord] = {}
    windows_by_ad: dict[str, list[tuple[str, int, int]]] = {aid: [] for aid in ad_ids}
    valid_delivery_ids: set[str] = set()

    for b in case.deliveries:
        valid_delivery_ids.add(b.delivery.delivery_id)
        if b.ad.ad_id in windows_by_ad:
            ads_by_id[b.ad.ad_id] = b.ad
            if delivery_id is None or b.delivery.delivery_id == delivery_id:
                for seg in b.video_segments:
                    if seg.reported_on > case.as_of:
                        raise MediaSecurityError(
                            f"Late video_segment {seg.segment_report_id!r} (reported_on={seg.reported_on} > as_of={case.as_of})."
                        )
                    windows_by_ad[b.ad.ad_id].append(
                        (
                            seg.segment_report_id,
                            int(seg.segment_start_ms),
                            int(seg.segment_end_ms),
                        )
                    )

    for pb in case.peer_deliveries:
        if pb.ad.ad_id in windows_by_ad and pb.ad.ad_id not in ads_by_id:
            ads_by_id[pb.ad.ad_id] = pb.ad

    if delivery_id is not None and delivery_id not in valid_delivery_ids:
        raise MediaSecurityError(
            f"delivery_id {delivery_id!r} does not belong to visible client deliveries of case {case.case_id!r}."
        )

    for aid in ad_ids:
        if aid not in ads_by_id:
            raise MediaSecurityError(
                f"ad_id {aid!r} is not an authorized client or peer ad in case {case.case_id!r}."
            )

    return ads_by_id, {aid: tuple(sorted(set(w))) for aid, w in windows_by_ad.items()}


def inspect_creative(
    case: CaseEvidence,
    request: CreativeInspectionRequest,
    *,
    dataset_dir: Path,
    adapter: Any | None = None,
    cache: ObservationCache | None = None,
    usage_ledger: UsageLedger | None = None,
    checkpoint: Any | None = None,
    prompt_path: Path = DEFAULT_PROMPT_PATH,
    repair_budget: list[int] | None = None,
    probe_id: str | None = None,
    worst_case_attempt_usd: Decimal = Decimal("0.04"),
    progress_log: bool = False,
) -> CreativeInspectionResult:
    """Inspect 1 or 2 authorized ads within `case` and return strictly validated observations.

    Zero budget/allocation authority. Enforces path containment, case/ad/card
    binding, prompt-injection prescanning, modality verification, single-repair
    cap, durable cache rebinding, and pre-call permission/budget checks.
    """
    prompt_text, prompt_sha = load_observe_prompt(prompt_path)
    media_root = (dataset_dir / "media").resolve()
    ads_by_id, windows_by_ad = _resolve_authorized_ads_and_segments(
        case, request.ad_ids, delivery_id=request.delivery_id
    )

    active_adapter = adapter if adapter is not None else create_vision_adapter()
    provider_name = getattr(active_adapter, "provider_name", "gemini")
    model_req = getattr(active_adapter, "model", GEMINI_DEFAULT_MODEL)
    thinking_level = getattr(active_adapter, "thinking_level", "low")
    supports_native_video = bool(getattr(active_adapter, "supports_native_video", provider_name != "local"))
    supports_vision = bool(getattr(active_adapter, "supports_vision", True))
    supports_audio = bool(getattr(active_adapter, "supports_audio", provider_name != "local"))

    # 1. Prescan question + ad copy + CTA for multilingual prompt injections
    injection_warnings: list[str] = []
    q_scan = scan_for_prompt_injection(request.question)
    if q_scan.flagged:
        injection_warnings.append(f"question_injection_flagged:{list(q_scan.matched_rules)}")

    # 2. Build authorized per-call handles, media parts, content hashes, and slot mappings
    descriptors: dict[str, HandleDescriptor] = {}
    parts: list[MediaInputPart] = []
    transmitted_modalities: set[str] = {"text"}
    source_order_hashes: list[tuple[str, str]] = []
    asset_hashes: list[tuple[str, str]] = []
    handle_to_slot: dict[str, str] = {}
    slot_to_handle: dict[str, str] = {}
    all_frame_pts: list[int] = []
    supporting_sources: set[str] = {case.case_id}

    def _register_slot(handle: str, role: str, digest: str) -> None:
        slot = f"slot_{len(handle_to_slot)}"
        handle_to_slot[handle] = slot
        slot_to_handle[slot] = handle
        source_order_hashes.append((role, digest))
        asset_hashes.append((handle, digest))

    context_lines = [
        f"Question: {escape_untrusted_text(request.question)}",
        "Supplied evidence handles (keep paired sources strictly separate):",
    ]

    for aid in request.ad_ids:
        ad = ads_by_id[aid]
        supporting_sources.add(aid)

        # Ad copy & CTA as distinct literal text sources
        if ad.ad_copy:
            copy_scan = scan_for_prompt_injection(ad.ad_copy)
            if copy_scan.flagged:
                injection_warnings.append(f"{aid}.ad_copy_injection_flagged:{list(copy_scan.matched_rules)}")
            h_copy = f"{aid}:ad_copy"
            c_digest = hashlib.sha256(ad.ad_copy.encode("utf-8")).hexdigest()
            descriptors[h_copy] = HandleDescriptor(
                handle=h_copy,
                ad_id=aid,
                allowed_kinds=frozenset({"ad_copy"}),
                content_sha256=c_digest,
                literal_text=ad.ad_copy,
            )
            _register_slot(h_copy, "ad_copy", c_digest)
            context_lines.append(f"- {h_copy} (ad_copy): <UNTRUSTED_DATA>{escape_untrusted_text(ad.ad_copy)}</UNTRUSTED_DATA>")

        if ad.cta:
            cta_scan = scan_for_prompt_injection(ad.cta)
            if cta_scan.flagged:
                injection_warnings.append(f"{aid}.cta_injection_flagged:{list(cta_scan.matched_rules)}")
            h_cta = f"{aid}:cta"
            cta_digest = hashlib.sha256(ad.cta.encode("utf-8")).hexdigest()
            descriptors[h_cta] = HandleDescriptor(
                handle=h_cta,
                ad_id=aid,
                allowed_kinds=frozenset({"cta"}),
                content_sha256=cta_digest,
                literal_text=ad.cta,
            )
            _register_slot(h_cta, "cta", cta_digest)
            context_lines.append(f"- {h_cta} (cta): <UNTRUSTED_DATA>{escape_untrusted_text(ad.cta)}</UNTRUSTED_DATA>")

        if request.route == "text_only" or request.modality == "text" or ad.is_text_only:
            continue

        # Select ordered media assets (respecting optional 1-based card_index)
        assets = list(ad.media_assets)
        if request.card_index is not None:
            matching = [a for a in assets if a.card_index == request.card_index]
            if not matching:
                raise MediaSecurityError(
                    f"card_index={request.card_index} does not exist on ad {aid!r} (available cards: {[a.card_index for a in assets]})."
                )
            assets = matching

        for asset in assets:
            abs_path = (dataset_dir / asset.file_info.relative_path).resolve()
            # Strict path containment inside dataset/media/
            try:
                abs_path.relative_to(media_root)
            except ValueError as exc:
                raise MediaSecurityError(f"Asset path escapes dataset/media/: {abs_path}") from exc
            if not abs_path.is_file():
                raise MediaSecurityError(f"Authorized asset missing on disk: {abs_path}")

            file_sha = sha256_file(abs_path)
            if asset.file_info.detected_format == "jpeg":
                jpg_bytes, w, h = load_image_jpeg_bytes(abs_path, crop=request.crop)
                h_img = f"{aid}:card_{asset.card_index}:image"
                descriptors[h_img] = HandleDescriptor(
                    handle=h_img,
                    ad_id=aid,
                    allowed_kinds=frozenset({"image"}),
                    content_sha256=file_sha,
                    card_index=asset.card_index,
                )
                _register_slot(h_img, f"image_card_{asset.card_index}", file_sha)
                transmitted_modalities.add("image")
                parts.append(MediaInputPart(kind="text", text=f"[Handle: {h_img} | card={asset.card_index} | {w}x{h}]"))
                parts.append(MediaInputPart(kind="image", mime_type="image/jpeg", data_bytes=jpg_bytes))
                context_lines.append(f"- {h_img} (image, card_index={asset.card_index})")

            elif asset.file_info.detected_format == "mp4":
                vp = probe_video_stream(abs_path)
                h_vid = f"{aid}:card_{asset.card_index}:video"
                dur_ms = vp.video_decoded_duration_ms or vp.container_duration_ms or 0
                has_audible = bool(request.include_audio and vp.audio_decodable and supports_audio)

                if request.route == "native_video" and supports_native_video:
                    allowed_k = frozenset({"video_frame", "video_audio"}) if has_audible else frozenset({"video_frame"})
                    descriptors[h_vid] = HandleDescriptor(
                        handle=h_vid,
                        ad_id=aid,
                        allowed_kinds=allowed_k,
                        content_sha256=file_sha,
                        card_index=asset.card_index,
                        clip_original_offset_ms=0,
                        clip_duration_ms=dur_ms,
                        audio_transmitted=has_audible,
                    )
                    _register_slot(h_vid, f"native_video_card_{asset.card_index}", file_sha)
                    transmitted_modalities.add("video")
                    if has_audible:
                        transmitted_modalities.add("audio")
                    parts.append(
                        MediaInputPart(
                            kind="text",
                            text=(
                                f"[Handle: {h_vid} | native MP4 video | duration_ms={dur_ms} | "
                                f"audio_present={has_audible}]"
                            ),
                        )
                    )
                    parts.append(MediaInputPart(kind="video", mime_type="video/mp4", file_path=abs_path))
                    context_lines.append(f"- {h_vid} (native video, duration_ms={dur_ms}, audio_transmitted={has_audible})")

                elif request.route in ("uniform_frames", "targeted_frames") or (
                    request.route == "native_video" and not supports_native_video
                ):
                    frames = ()
                    if supports_vision:
                        frame_cap = 8 if provider_name == "local" else 32
                        if request.route == "targeted_frames":
                            # Determine target interval from explicit interval_ms, visible video_segments, or full clip
                            if request.interval_ms is not None:
                                t_int = request.interval_ms
                            elif windows_by_ad.get(aid):
                                w0 = windows_by_ad[aid][0]
                                t_int = TimeIntervalMs(start_ms=w0[1], end_ms=max(w0[1] + 1000, w0[2]))
                            else:
                                t_int = TimeIntervalMs(start_ms=0, end_ms=max(1000, dur_ms))
                            frames = extract_targeted_frames(
                                abs_path,
                                interval_ms=t_int,
                                handle_prefix=f"{aid}_tf",
                                fps=4.0,
                                crop=request.crop,
                                max_frames=frame_cap,
                            )
                        else:
                            frames = extract_uniform_frames(
                                abs_path,
                                handle_prefix=f"{aid}_uf",
                                fps=1.0,
                                interval_ms=request.interval_ms,
                                crop=request.crop,
                                max_frames=frame_cap,
                            )

                    frame_pts_map = {f.frame_handle: f.original_pts_ms for f in frames}
                    all_frame_pts.extend(f.original_pts_ms for f in frames)

                    # Optionally extract explicit WAV audio clip ONLY when include_audio=True & decodable
                    audio_clip = (
                        extract_audio_wav(abs_path, audio_handle=f"{aid}:audio", interval_ms=request.interval_ms)
                        if has_audible
                        else None
                    )
                    audio_sent = audio_clip is not None
                    if audio_sent and not frames:
                        allowed_k = frozenset({"video_audio"})
                    elif audio_sent:
                        allowed_k = frozenset({"video_frame", "video_audio"})
                    else:
                        allowed_k = frozenset({"video_frame"})

                    descriptors[h_vid] = HandleDescriptor(
                        handle=h_vid,
                        ad_id=aid,
                        allowed_kinds=allowed_k,
                        content_sha256=file_sha,
                        card_index=asset.card_index,
                        frame_pts_by_handle=frame_pts_map,
                        clip_original_offset_ms=request.interval_ms.start_ms if request.interval_ms else 0,
                        clip_duration_ms=(
                            (request.interval_ms.end_ms - request.interval_ms.start_ms)
                            if request.interval_ms
                            else dur_ms
                        ),
                        audio_transmitted=audio_sent,
                    )
                    _register_slot(h_vid, f"{request.route}_card_{asset.card_index}", file_sha)
                    if frames:
                        transmitted_modalities.add("image")
                    for f in frames:
                        parts.append(
                            MediaInputPart(
                                kind="text",
                                text=f"[Handle: {h_vid} | frame_handle={f.frame_handle} | original_pts_ms={f.original_pts_ms}]",
                            )
                        )
                        parts.append(MediaInputPart(kind="image", mime_type="image/jpeg", data_bytes=f.jpeg_bytes))
                    if audio_clip is not None:
                        transmitted_modalities.add("audio")
                        parts.append(
                            MediaInputPart(
                                kind="text",
                                text=f"[Handle: {h_vid} | video_audio WAV | original_interval_ms=({audio_clip.original_start_ms},{audio_clip.original_end_ms})]",
                            )
                        )
                        parts.append(MediaInputPart(kind="audio", mime_type="audio/wav", data_bytes=audio_clip.wav_bytes))
                    context_lines.append(
                        f"- {h_vid} ({request.route}, frames={len(frames)}, audio_transmitted={audio_sent})"
                    )

    if not descriptors:
        raise MediaSecurityError(f"No inspectable text or media handles resolved for ads {request.ad_ids} in {case.case_id}.")

    # Prepend structured context text block before media parts
    full_parts = [MediaInputPart(kind="text", text="\n".join(context_lines))] + parts
    allowed_handles = tuple(sorted(descriptors.keys()))
    json_schema = build_observation_json_schema(allowed_handles)
    transmitted_fset = frozenset(transmitted_modalities)

    # 3. Compute handle-independent SHA-256 cache key
    cache_key = build_observation_cache_key(
        provider=provider_name,
        model=model_req,
        thinking_level=thinking_level,
        prompt_version=PROMPT_VERSION,
        prompt_sha256=prompt_sha,
        schema_version=SCHEMA_VERSION,
        route=request.route,
        modalities=sorted(transmitted_modalities),
        source_order_hashes=source_order_hashes,
        question=request.question,
        card_index=request.card_index,
        crop_key=request.crop.to_cache_key() if request.crop else None,
        interval_ms=(request.interval_ms.start_ms, request.interval_ms.end_ms) if request.interval_ms else None,
        frame_timestamps_ms=all_frame_pts,
        audio_settings={"include_audio": request.include_audio, "audio_sent": "audio" in transmitted_modalities},
    )

    # 4. Check durable cache and ALWAYS rebind to current case's authorized handles!
    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            rebound_raw = rebind_cached_payload_to_handles(cached, slot_to_current_handle=slot_to_handle)
            try:
                validated = validate_observation_payload(
                    rebound_raw,
                    handle_descriptors=descriptors,
                    transmitted_modalities=transmitted_fset,
                    delivered_windows_by_ad=windows_by_ad,
                )
                hit_rec = UsageRecord(
                    timestamp_utc=utc_now_iso(),
                    attempt_id=f"cache_{uuid.uuid4().hex[:12]}",
                    provider=provider_name,
                    model_requested=model_req,
                    model_returned=cached.get("model_returned"),
                    route=request.route,
                    status="cache_hit",
                    latency_ms=0,
                    modalities=tuple(sorted(transmitted_modalities)),
                    input_tokens=0,
                    output_tokens=0,
                    thinking_tokens=0,
                    cached_input_tokens=0,
                    total_tokens=0,
                    pricing_basis="local_cache_hit",
                    estimated_usd="0.000000",
                    probe_id=probe_id,
                    case_id=case.case_id,
                )
                if usage_ledger is not None:
                    usage_ledger.append(hit_rec)
                return CreativeInspectionResult(
                    case_id=case.case_id,
                    campaign_id=case.request.campaign_id,
                    ad_ids=request.ad_ids,
                    route=request.route,
                    provider=provider_name,
                    model_requested=model_req,
                    model_returned=cached.get("model_returned"),
                    prompt_version=PROMPT_VERSION,
                    prompt_sha256=prompt_sha,
                    status="ok",
                    cache_hit=True,
                    cache_key=cache_key,
                    transmitted_modalities=tuple(sorted(transmitted_modalities)),
                    supplied_handles=allowed_handles,
                    asset_hashes=tuple(asset_hashes),
                    observations=validated.observations,
                    unresolved=validated.unresolved,
                    injection_warnings=tuple(injection_warnings),
                    repair_attempts_used=0,
                    error_class=None,
                    error_message=None,
                    usage_record=hit_rec.to_dict(),
                    supporting_source_ids=tuple(sorted(supporting_sources)),
                )
            except ObservationValidationError:
                # Cached payload failed rebinding validation for this case -> fall through to fresh call!
                pass

    # 5. Live provider call with pre-call permission/budget check and at most ONE schema repair
    repairs_left = repair_budget if repair_budget is not None else [1]
    repair_attempts_used = 0
    current_parts = list(full_parts)
    last_usage_dict: dict[str, Any] | None = None
    last_model_ret: str | None = None

    while True:
        attempt_id = f"att_{uuid.uuid4().hex[:12]}"
        if usage_ledger is not None and provider_name != "local":
            try:
                usage_ledger.check_before_external_call(worst_case_attempt_usd=worst_case_attempt_usd)
            except ExternalPermissionError as exc:
                return CreativeInspectionResult(
                    case_id=case.case_id,
                    campaign_id=case.request.campaign_id,
                    ad_ids=request.ad_ids,
                    route=request.route,
                    provider=provider_name,
                    model_requested=model_req,
                    model_returned=None,
                    prompt_version=PROMPT_VERSION,
                    prompt_sha256=prompt_sha,
                    status="blocked_permission",
                    cache_hit=False,
                    cache_key=cache_key,
                    transmitted_modalities=tuple(sorted(transmitted_modalities)),
                    supplied_handles=allowed_handles,
                    asset_hashes=tuple(asset_hashes),
                    observations=(),
                    unresolved=(),
                    injection_warnings=tuple(injection_warnings),
                    repair_attempts_used=repair_attempts_used,
                    error_class="ExternalPermissionError",
                    error_message=str(exc),
                    usage_record=None,
                    supporting_source_ids=tuple(sorted(supporting_sources)),
                )
            except BudgetExceededError as exc:
                return CreativeInspectionResult(
                    case_id=case.case_id,
                    campaign_id=case.request.campaign_id,
                    ad_ids=request.ad_ids,
                    route=request.route,
                    provider=provider_name,
                    model_requested=model_req,
                    model_returned=None,
                    prompt_version=PROMPT_VERSION,
                    prompt_sha256=prompt_sha,
                    status="blocked_budget",
                    cache_hit=False,
                    cache_key=cache_key,
                    transmitted_modalities=tuple(sorted(transmitted_modalities)),
                    supplied_handles=allowed_handles,
                    asset_hashes=tuple(asset_hashes),
                    observations=(),
                    unresolved=(),
                    injection_warnings=tuple(injection_warnings),
                    repair_attempts_used=repair_attempts_used,
                    error_class="BudgetExceededError",
                    error_message=str(exc),
                    usage_record=None,
                    supporting_source_ids=tuple(sorted(supporting_sources)),
                )

        if checkpoint is not None:
            checkpoint.mark_in_flight(
                probe_id=probe_id or case.case_id,
                route=request.route,
                attempt_id=attempt_id,
            )
        t_call0 = time.monotonic()
        if progress_log:
            print(
                f"  [LIVE] probe={probe_id or case.case_id} route={request.route} attempt={attempt_id} ...",
                file=sys.stderr,
                flush=True,
            )
        try:
            resp = active_adapter.call_observe(
                system_prompt=prompt_text,
                parts=current_parts,
                json_schema=json_schema,
            )
            last_model_ret = resp.model_returned
            if progress_log:
                el_ms = int(round((time.monotonic() - t_call0) * 1000.0))
                print(
                    f"  [RESP] probe={probe_id or case.case_id} route={request.route} attempt={attempt_id} elapsed_ms={el_ms}",
                    file=sys.stderr,
                    flush=True,
                )
        except (ProviderPermanentError, ProviderTransientError, LocalRuntimeError) as exc:
            el_ms = int(round((time.monotonic() - t_call0) * 1000.0))
            if progress_log:
                print(
                    f"  [ERR ] probe={probe_id or case.case_id} route={request.route} attempt={attempt_id} elapsed_ms={el_ms} err={type(exc).__name__}",
                    file=sys.stderr,
                    flush=True,
                )
            err_rec = UsageRecord(
                timestamp_utc=utc_now_iso(),
                attempt_id=attempt_id,
                provider=provider_name,
                model_requested=model_req,
                model_returned=None,
                route=request.route,
                status="error",
                latency_ms=el_ms,
                modalities=tuple(sorted(transmitted_modalities)),
                input_tokens=None,
                output_tokens=None,
                thinking_tokens=None,
                cached_input_tokens=None,
                total_tokens=None,
                pricing_basis="unavailable_billing_fields",
                estimated_usd="0.000000",
                probe_id=probe_id,
                case_id=case.case_id,
                error_class=type(exc).__name__,
            )
            if usage_ledger is not None:
                usage_ledger.append(err_rec)
            if checkpoint is not None:
                checkpoint.mark_completed(
                    probe_id=probe_id or case.case_id,
                    route=request.route,
                    attempt_id=attempt_id,
                    result_dict={"status": "provider_error", "error_class": type(exc).__name__},
                )
            return CreativeInspectionResult(
                case_id=case.case_id,
                campaign_id=case.request.campaign_id,
                ad_ids=request.ad_ids,
                route=request.route,
                provider=provider_name,
                model_requested=model_req,
                model_returned=None,
                prompt_version=PROMPT_VERSION,
                prompt_sha256=prompt_sha,
                status="provider_error",
                cache_hit=False,
                cache_key=cache_key,
                transmitted_modalities=tuple(sorted(transmitted_modalities)),
                supplied_handles=allowed_handles,
                asset_hashes=tuple(asset_hashes),
                observations=(),
                unresolved=(),
                injection_warnings=tuple(injection_warnings),
                repair_attempts_used=repair_attempts_used,
                error_class=type(exc).__name__,
                error_message=str(exc),
                usage_record=err_rec.to_dict(),
                supporting_source_ids=tuple(sorted(supporting_sources)),
            )

        # Compute exact cost for this attempt
        if getattr(active_adapter, "manages_usage", False):
            # Composite providers already recorded each Qwen/Whisper HTTP attempt.
            est_usd = Decimal("0")
            pricing_basis = "provider_subcalls_recorded"
        elif provider_name == "local":
            est_usd = Decimal("0.000000")
            pricing_basis = "local_free"
        elif resp.input_tokens is not None and resp.output_tokens is not None:
            est_usd = estimate_gemini_cost_usd(
                model=model_req,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                thinking_tokens=resp.thinking_tokens or 0,
                cached_input_tokens=resp.cached_input_tokens or 0,
            )
            pricing_basis = "paid_equivalent_estimate"
        else:
            est_usd = Decimal("0.000000")
            pricing_basis = "unavailable_billing_fields"

        # Parse JSON and run strict local post-parse validation
        try:
            parsed_json = json.loads(resp.raw_text)
            validated = validate_observation_payload(
                parsed_json,
                handle_descriptors=descriptors,
                transmitted_modalities=transmitted_fset,
                delivered_windows_by_ad=windows_by_ad,
            )
            # Prescan newly extracted OCR/transcript claims before returning/caching
            for obs in validated.observations:
                out_scan = scan_for_prompt_injection(obs.claim)
                if out_scan.flagged:
                    injection_warnings.append(f"output_claim_injection_flagged:{list(out_scan.matched_rules)}")

            ok_rec = UsageRecord(
                timestamp_utc=utc_now_iso(),
                attempt_id=attempt_id,
                provider=provider_name,
                model_requested=model_req,
                model_returned=resp.model_returned,
                route=request.route,
                status="repair_ok" if repair_attempts_used > 0 else "ok",
                latency_ms=resp.latency_ms,
                modalities=tuple(sorted(transmitted_modalities)),
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                thinking_tokens=resp.thinking_tokens,
                cached_input_tokens=resp.cached_input_tokens,
                total_tokens=resp.total_tokens,
                pricing_basis=pricing_basis,
                estimated_usd=str(est_usd),
                probe_id=probe_id,
                case_id=case.case_id,
            )
            last_usage_dict = ok_rec.to_dict()
            if usage_ledger is not None:
                usage_ledger.append(ok_rec)
            if getattr(resp, "managed_cost_usd", None) is not None:
                # Return attributable cost for route comparison, without billing it twice.
                last_usage_dict["estimated_usd"] = resp.managed_cost_usd
            if cache is not None:
                cache.put(
                    cache_key=cache_key,
                    raw_payload=parsed_json,
                    handle_slot_map=handle_to_slot,
                    model_returned=resp.model_returned,
                    provider=provider_name,
                    prompt_sha256=prompt_sha,
                )
            if checkpoint is not None:
                checkpoint.mark_completed(
                    probe_id=probe_id or case.case_id,
                    route=request.route,
                    attempt_id=attempt_id,
                    result_dict={"status": "ok", "cache_key": cache_key},
                )
            return CreativeInspectionResult(
                case_id=case.case_id,
                campaign_id=case.request.campaign_id,
                ad_ids=request.ad_ids,
                route=request.route,
                provider=provider_name,
                model_requested=model_req,
                model_returned=resp.model_returned,
                prompt_version=PROMPT_VERSION,
                prompt_sha256=prompt_sha,
                status="ok",
                cache_hit=False,
                cache_key=cache_key,
                transmitted_modalities=tuple(sorted(transmitted_modalities)),
                supplied_handles=allowed_handles,
                asset_hashes=tuple(asset_hashes),
                observations=validated.observations,
                unresolved=validated.unresolved,
                injection_warnings=tuple(injection_warnings),
                repair_attempts_used=repair_attempts_used,
                error_class=None,
                error_message=None,
                usage_record=last_usage_dict,
                supporting_source_ids=tuple(sorted(supporting_sources)),
            )
        except (json.JSONDecodeError, ObservationValidationError) as exc:
            fail_rec = UsageRecord(
                timestamp_utc=utc_now_iso(),
                attempt_id=attempt_id,
                provider=provider_name,
                model_requested=model_req,
                model_returned=resp.model_returned,
                route=request.route,
                status="failed_validation",
                latency_ms=resp.latency_ms,
                modalities=tuple(sorted(transmitted_modalities)),
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                thinking_tokens=resp.thinking_tokens,
                cached_input_tokens=resp.cached_input_tokens,
                total_tokens=resp.total_tokens,
                pricing_basis=pricing_basis,
                estimated_usd=str(est_usd),
                probe_id=probe_id,
                case_id=case.case_id,
                error_class=type(exc).__name__,
            )
            last_usage_dict = fail_rec.to_dict()
            if usage_ledger is not None:
                usage_ledger.append(fail_rec)

            # Allow at most ONE schema repair across the shared repair budget
            if repairs_left[0] > 0:
                repairs_left[0] -= 1
                repair_attempts_used += 1
                sanitized_err = str(exc)[:300]
                current_parts = list(full_parts) + [
                    MediaInputPart(
                        kind="text",
                        text=(
                            f"Your previous JSON response failed schema/grounding validation: {sanitized_err}. "
                            "Return valid JSON only matching the exact supplied schema and handle allowlist."
                        ),
                    )
                ]
                continue

            return CreativeInspectionResult(
                case_id=case.case_id,
                campaign_id=case.request.campaign_id,
                ad_ids=request.ad_ids,
                route=request.route,
                provider=provider_name,
                model_requested=model_req,
                model_returned=last_model_ret,
                prompt_version=PROMPT_VERSION,
                prompt_sha256=prompt_sha,
                status="failed_validation",
                cache_hit=False,
                cache_key=cache_key,
                transmitted_modalities=tuple(sorted(transmitted_modalities)),
                supplied_handles=allowed_handles,
                asset_hashes=tuple(asset_hashes),
                observations=(),
                unresolved=(),
                injection_warnings=tuple(injection_warnings),
                repair_attempts_used=repair_attempts_used,
                error_class=type(exc).__name__,
                error_message=str(exc),
                usage_record=last_usage_dict,
                supporting_source_ids=tuple(sorted(supporting_sources)),
            )
