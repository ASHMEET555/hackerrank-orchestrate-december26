"""Local speech and audio observations, shared by the pilot and future agent tools.

Keeps audio inference outside evaluation code. Replay uses case/content-bound
cache entries and never launches a model on a miss.
"""
from __future__ import annotations
import hashlib
import json
import tempfile
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from context.case import CaseEvidence
from providers.cache import ObservationCache
from providers.local import LocalWhisperASR, LocalAudioAdapter, LOCAL_MODEL_CATALOG, query_gpu_vram_used_mib
from media.decode import extract_audio_wav, probe_video_stream, sha256_file
from media.inspect import inspect_creative, PROMPT_VERSION
from media.types import CreativeInspectionRequest, CreativeInspectionResult, ObservationItem

def inspect_local_audio(
    *,
    case: CaseEvidence,
    req: CreativeInspectionRequest,
    dataset_dir: Path,
    asr: LocalWhisperASR,
    audio_adapter: LocalAudioAdapter,
    prompt_text: str,
    prompt_sha: str,
    cache: ObservationCache | None = None,
    replay_only: bool = False,
) -> tuple[CreativeInspectionResult, dict[str, Any]]:
    """Inspect video_audio locally using CPU INT8 Whisper ASR + LFM3-Audio-2B QA."""
    media_root = (dataset_dir / "media").resolve()
    ads_by_id = {b.ad.ad_id: b.ad for b in case.deliveries}
    ad_id = req.ad_ids[0]
    ad = ads_by_id[ad_id]
    # Audio-service cache is case-bound and content-verified. Replay never runs ASR.
    audio_identity = {
        "version": "local_audio_service.v2", "case": case.case_id,
        "as_of": str(case.as_of),
        "visible_sources": case.provenance.source_ids,
        "request": asdict(req), "prompt": prompt_sha,
        "models": [LOCAL_MODEL_CATALOG[k] for k in ("whisper_small", "lfm3_audio")],
        "assets": [(a.card_index, sha256_file(dataset_dir / a.file_info.relative_path))
                   for a in ad.media_assets],
    }
    audio_key = hashlib.sha256(json.dumps(audio_identity, sort_keys=True, default=str).encode()).hexdigest()
    audio_path = cache.cache_dir / ("audio_service_" + audio_key + ".json") if cache else None
    if audio_path and audio_path.is_file():
        try:
            saved = json.loads(audio_path.read_text(encoding="utf-8"))
            raw = saved["result"]
            raw["observations"] = tuple(ObservationItem(**o) for o in raw["observations"])
            raw["unresolved"] = ()
            return replace(CreativeInspectionResult(**raw), cache_hit=True), saved["metrics"]
        except (ValueError, TypeError, KeyError):
            pass
    if replay_only:
        return CreativeInspectionResult(
            case_id=case.case_id, campaign_id=case.request.campaign_id, ad_ids=req.ad_ids,
            route=req.route, provider="local", model_requested=audio_adapter.model,
            model_returned=None, prompt_version=PROMPT_VERSION, prompt_sha256=prompt_sha,
            status="cache_miss", cache_hit=False, cache_key=audio_key,
            transmitted_modalities=(), supplied_handles=(), asset_hashes=(),
            observations=(), unresolved=(), injection_warnings=(), repair_attempts_used=0,
            error_class="ReplayCacheMiss", error_message="No matching local audio service cache.",
            usage_record=None, supporting_source_ids=()), {}
    observations: list[ObservationItem] = []
    transmitted_mods: list[str] = []
    handles: list[str] = []
    asset_hashes: list[tuple[str, str]] = []
    t0 = time.monotonic()
    model_used = f"{LOCAL_MODEL_CATALOG['whisper_small']['repo']}@{LOCAL_MODEL_CATALOG['whisper_small']['commit']}"
    vram_peak = query_gpu_vram_used_mib()
    asr_ms = 0
    audio_qa_ms = 0

    for asset in ad.media_assets:
        if asset.file_info.detected_format != "mp4":
            continue
        abs_path = (dataset_dir / asset.file_info.relative_path).resolve()
        abs_path.relative_to(media_root)
        fsha = sha256_file(abs_path)
        h_vid = f"{ad_id}:card_{asset.card_index}:video"
        handles.append(h_vid)
        asset_hashes.append((h_vid, fsha))
        vp = probe_video_stream(abs_path)
        if not vp.audio_decodable:
            observations.append(
                ObservationItem(
                    source_handle=h_vid,
                    source_kind="video_audio",
                    state="unavailable",
                    claim="No decodable audio stream present in video.",
                    card_index=asset.card_index,
                    uncertainty_reason="no_audio_stream",
                )
            )
            continue

        clip = extract_audio_wav(abs_path, audio_handle=f"{ad_id}:audio", interval_ms=req.interval_ms)
        if clip is None:
            observations.append(
                ObservationItem(
                    source_handle=h_vid,
                    source_kind="video_audio",
                    state="unavailable",
                    claim="Audio track could not be extracted.",
                    card_index=asset.card_index,
                    uncertainty_reason="audio_extract_none",
                )
            )
            continue

        transmitted_mods.append("audio")
        if vp.audio_is_silent:
            # Verify via Whisper too so silence abstention is double-checked.
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(clip.wav_bytes)
                wav_tmp = Path(tf.name)
            try:
                asr_res = asr.transcribe_wav_file(wav_tmp, offset_ms=clip.original_start_ms)
                asr_ms += asr_res.inference_ms
            finally:
                wav_tmp.unlink(missing_ok=True)
            observations.append(
                ObservationItem(
                    source_handle=h_vid,
                    source_kind="video_audio",
                    state="unavailable",
                    claim="Audio track is silent; no spoken words or music present.",
                    card_index=asset.card_index,
                    start_ms=0,
                    end_ms=max(0, clip.original_end_ms - clip.original_start_ms),
                    original_start_ms=clip.original_start_ms,
                    original_end_ms=clip.original_end_ms,
                    uncertainty_reason="audio_is_silent",
                )
            )
            continue

        # Run timestamped CPU INT8 Whisper ASR first.
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tf.write(clip.wav_bytes)
            wav_tmp = Path(tf.name)
        try:
            asr_res = asr.transcribe_wav_file(wav_tmp, offset_ms=clip.original_start_ms)
            asr_ms += asr_res.inference_ms
        finally:
            wav_tmp.unlink(missing_ok=True)

        if asr_res.segments and not asr_res.is_silence_or_no_speech:
            for seg in asr_res.segments:
                observations.append(
                    ObservationItem(
                        source_handle=h_vid,
                        source_kind="video_audio",
                        state="observed",
                        claim=f"Spoken audio transcript: {seg.text}",
                        exact_quote=seg.text,
                        language=asr_res.language,
                        card_index=asset.card_index,
                        start_ms=max(0, seg.start_ms - clip.original_start_ms),
                        end_ms=max(0, seg.end_ms - clip.original_start_ms),
                        original_start_ms=seg.start_ms,
                        original_end_ms=seg.end_ms,
                    )
                )
        else:
            # Non-speech audio (tone/music) -> query LFM3-Audio-2B via llama-server!
            if replay_only:
                observations.append(
                    ObservationItem(
                        source_handle=h_vid,
                        source_kind="video_audio",
                        state="unavailable",
                        claim="Non-speech audio replay without cached audio QA.",
                        card_index=asset.card_index,
                        original_start_ms=clip.original_start_ms,
                        original_end_ms=clip.original_end_ms,
                        uncertainty_reason="replay_missing_audio_qa",
                    )
                )
            else:
                res_a = inspect_creative(
                    case,
                    req,
                    dataset_dir=dataset_dir,
                    adapter=audio_adapter,
                    cache=cache,
                    probe_id=f"{case.case_id}:audio_qa",
                )
                audio_qa_ms += int((res_a.usage_record or {}).get("latency_ms") or 0)
                if res_a.status != "ok":
                    return res_a, {"asr_ms": asr_ms, "audio_qa_ms": audio_qa_ms}
                model_used = audio_adapter.model
                cur_vram = query_gpu_vram_used_mib()
                if cur_vram is not None:
                    vram_peak = max(vram_peak or 0, cur_vram)
                observations.extend(res_a.observations)

    total_ms = int(round((time.monotonic() - t0) * 1000.0))
    res = CreativeInspectionResult(
        case_id=case.case_id,
        campaign_id=case.request.campaign_id,
        ad_ids=req.ad_ids,
        route=req.route,
        provider="local",
        model_requested=model_used,
        model_returned=model_used,
        prompt_version=PROMPT_VERSION,
        prompt_sha256=prompt_sha,
        status="ok",
        cache_hit=False,
        cache_key=f"local_audio_{case.case_id}_{req.route}",
        transmitted_modalities=tuple(sorted(set(transmitted_mods or ["audio"]))),
        supplied_handles=tuple(handles),
        asset_hashes=tuple(asset_hashes),
        observations=tuple(observations),
        unresolved=(),
        injection_warnings=(),
        repair_attempts_used=0,
        error_class=None,
        error_message=None,
        usage_record={"status": "ok", "latency_ms": total_ms, "estimated_usd": "0.000000"},
        supporting_source_ids=(case.case_id, ad_id),
    )
    metrics = {
        "asr_ms": asr_ms,
        "audio_qa_ms": audio_qa_ms,
        "total_ms": total_ms,
        "gpu_vram_used_mib": vram_peak,
    }
    if audio_path:
        audio_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = audio_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"result": asdict(res), "metrics": metrics}), encoding="utf-8")
        temporary.replace(audio_path)
    return res, metrics

