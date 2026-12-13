"""Full-pixel image decoding, PyAV video/audio stream probing, and frame/audio extraction.

Purpose:
    Provide deterministic, locally tested decoding for all Phase 5 creative
    evidence:
      - SHA-256 content digest computation (`sha256_file`)
      - Strict full-pixel JPEG/PNG decoding via Pillow (`decode_image_full_pixels`)
        that forces `img.load()` and `tobytes()` so truncated final rows are
        always detected (header-only checks are insufficient), preserves EXIF
        orientation, and applies normalized crops cleanly.
      - Real MP4 video and audio stream probing via PyAV (`probe_video_stream`):
        inspects codec, dimensions, rotation/display matrix, time_base,
        edit-list/start offset, first/last PTS in integer ms, decoded frame
        count, VFR detection, short last frame duration, and actual audio packet
        decodability BEFORE permitting any audio claims.
      - Frame extraction (`extract_uniform_frames`, `extract_targeted_frames`)
        using keyframe seek + forward decode with true presentation timestamps
        (never inferring time from frame index alone).
      - Focused WAV audio clip extraction (`extract_audio_wav`) for audio-only
        or frame+audio routes.

Important invariants:
    - All timestamps are stored as integer milliseconds relative to the linked
      original video timeline (`original_pts_ms`), with raw PTS and `time_base`
      preserved alongside for auditability.
    - Never manufactures frames, stretches audio, or silently ignores decode
      errors on corrupt or truncated media.
"""

from __future__ import annotations

import hashlib
import io
import math
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import av
from PIL import Image, ImageOps

from load.media import probe_mp4_timeline

from .types import MediaDecodeError, NormalizedCrop, TimeIntervalMs


@dataclass(frozen=True)
class DecodedImageInfo:
    """Verified full-pixel decode metadata for one image file."""

    path: str
    sha256: str
    format_name: str
    mode: str
    width: int
    height: int
    exif_orientation: int | None
    pixel_byte_count: int


@dataclass(frozen=True)
class VideoStreamProbe:
    """Complete PyAV + MP4-box stream probe for one video file."""

    path: str
    sha256: str
    container_format: str
    container_duration_ms: int | None
    # Video stream metadata
    has_video: bool
    video_codec: str | None
    width: int | None
    height: int | None
    rotation_degrees: int
    video_time_base: str | None
    video_start_time_ms: int | None
    video_elst_offset_ms: float | None
    video_track_duration_ms: int | None
    video_first_pts_ms: int | None
    video_last_pts_ms: int | None
    video_last_frame_duration_ms: int | None
    video_decoded_duration_ms: int | None
    decoded_frame_count: int
    is_vfr: bool
    # Audio stream metadata (decodability explicitly verified!)
    has_audio_stream: bool
    audio_decodable: bool
    audio_codec: str | None
    audio_sample_rate: int | None
    audio_channels: int | None
    audio_time_base: str | None
    audio_start_time_ms: int | None
    audio_elst_offset_ms: float | None
    audio_track_duration_ms: int | None
    audio_decoded_duration_ms: int | None
    audio_decoded_samples: int
    audio_is_silent: bool | None
    probe_notes: tuple[str, ...]


@dataclass(frozen=True)
class ExtractedFrame:
    """One decoded video frame serialized as JPEG bytes with true original-video PTS."""

    frame_handle: str
    original_pts_ms: int
    raw_pts: int | None
    time_base: str
    width: int
    height: int
    jpeg_bytes: bytes
    sha256: str


@dataclass(frozen=True)
class ExtractedAudioClip:
    """Decoded PCM WAV audio clip extracted from an authorized video stream."""

    audio_handle: str
    original_start_ms: int
    original_end_ms: int
    sample_rate: int
    channels: int
    duration_ms: int
    wav_bytes: bytes
    sha256: str
    is_silent: bool


def sha256_file(path: Path) -> str:
    """Compute exact SHA-256 hex digest of a local file without loading huge files at once."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_image_full_pixels(path: Path) -> DecodedImageInfo:
    """Decode EVERY pixel row of an image file (catching truncated final rows).

    Note: Pillow's `Image.verify()` only validates headers/structure and misses
    truncated scanlines at the end of a JPEG. We therefore open the image,
    read EXIF orientation, apply `exif_transpose`, force `img.load()`, and
    materialize `img.tobytes()` so any truncated/corrupt pixel data raises
    `MediaDecodeError`.
    """
    if not path.is_file():
        raise MediaDecodeError(f"Image file does not exist: {path}")
    digest = sha256_file(path)
    try:
        with Image.open(path) as raw_img:
            fmt = (raw_img.format or "").upper()
            exif = raw_img.getexif()
            orientation = int(exif.get(274)) if exif and 274 in exif else None
            # Force full decode of all scanlines including final rows before transpose
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img)
            img.load()
            pixel_bytes = img.tobytes()
            if not pixel_bytes or img.width <= 0 or img.height <= 0:
                raise MediaDecodeError(f"Image decoded to empty pixel buffer: {path}")
            return DecodedImageInfo(
                path=str(path),
                sha256=digest,
                format_name=fmt,
                mode=img.mode,
                width=img.width,
                height=img.height,
                exif_orientation=orientation,
                pixel_byte_count=len(pixel_bytes),
            )
    except MediaDecodeError:
        raise
    except Exception as exc:
        raise MediaDecodeError(f"Corrupt or truncated image {path}: {exc}") from exc


def load_image_jpeg_bytes(
    path: Path,
    *,
    crop: NormalizedCrop | None = None,
    max_dimension: int | None = None,
    jpeg_quality: int = 90,
) -> tuple[bytes, int, int]:
    """Decode image with EXIF orientation applied, optional normalized crop, and encode to JPEG."""
    # Always verify full pixel integrity first
    decode_image_full_pixels(path)
    try:
        with Image.open(path) as raw_img:
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img)
            if crop is not None:
                w, h = img.size
                left = int(round(crop.x0 * w))
                top = int(round(crop.y0 * h))
                right = max(left + 1, int(round(crop.x1 * w)))
                bottom = max(top + 1, int(round(crop.y1 * h)))
                img = img.crop((left, top, min(w, right), min(h, bottom)))
            if max_dimension is not None and max(img.size) > max_dimension:
                img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=jpeg_quality)
            return buf.getvalue(), img.width, img.height
    except Exception as exc:
        raise MediaDecodeError(f"Failed to prepare JPEG bytes for {path}: {exc}") from exc


def _extract_rotation_degrees(video_stream: Any) -> int:
    """Extract display-matrix rotation in degrees (0, 90, 180, 270) from a PyAV video stream."""
    # Check stream metadata 'rotate' tag first
    meta = getattr(video_stream, "metadata", None) or {}
    if "rotate" in meta:
        try:
            return int(round(float(meta["rotate"]))) % 360
        except (TypeError, ValueError):
            pass
    # Check side_data displaymatrix if exposed by PyAV
    for sd in getattr(video_stream, "side_data", ()) or ():
        rot = getattr(sd, "rotation", None)
        if rot is not None:
            try:
                return int(round(float(rot))) % 360
            except (TypeError, ValueError):
                pass
    return 0


def probe_video_stream(path: Path) -> VideoStreamProbe:
    """Probe a video file using PyAV real decoding plus MP4 `moov` box timeline metadata.

    Decodes EVERY video frame to record exact first/last PTS, VFR intervals,
    short last-frame duration, and display rotation; decodes audio packets to
    verify true audio decodability and silence status BEFORE permitting any
    downstream audio claims.
    """
    if not path.is_file():
        raise MediaDecodeError(f"Video file does not exist: {path}")
    digest = sha256_file(path)
    mp4_box = probe_mp4_timeline(path)
    notes: list[str] = []

    try:
        container = av.open(str(path), mode="r")
    except Exception as exc:
        raise MediaDecodeError(f"Failed to open video container {path}: {exc}") from exc

    try:
        container_fmt = str(container.format.name)
        container_dur_ms: int | None = None
        if container.duration is not None and container.duration > 0:
            # av.time_base is 1/1_000_000 (microseconds)
            container_dur_ms = int(round(container.duration / 1000.0))
        elif mp4_box is not None:
            container_dur_ms = mp4_box.container_duration_ms

        v_streams = list(container.streams.video)
        a_streams = list(container.streams.audio)

        has_video = len(v_streams) > 0
        v_codec: str | None = None
        width: int | None = None
        height: int | None = None
        rotation = 0
        v_tb_str: str | None = None
        v_start_ms: int | None = None
        v_first_pts_ms: int | None = None
        v_last_pts_ms: int | None = None
        v_last_dur_ms: int | None = None
        v_dec_dur_ms: int | None = None
        frame_count = 0
        is_vfr = False

        if has_video:
            vs = v_streams[0]
            v_codec = str(vs.codec_context.name)
            width = int(vs.codec_context.width)
            height = int(vs.codec_context.height)
            rotation = _extract_rotation_degrees(vs)
            v_tb = vs.time_base
            v_tb_str = str(v_tb)
            if vs.start_time is not None and v_tb is not None:
                v_start_ms = int(round(float(vs.start_time * v_tb) * 1000.0))

            pts_list: list[int] = []
            last_frame_dur_ms: int | None = None
            for frame in container.decode(video=0):
                frame_count += 1
                if frame.pts is not None and v_tb is not None:
                    t_ms = int(round(float(frame.pts * v_tb) * 1000.0))
                    pts_list.append(t_ms)
                if getattr(frame, "duration", None) is not None and v_tb is not None:
                    last_frame_dur_ms = int(round(float(frame.duration * v_tb) * 1000.0))

            if frame_count == 0:
                raise MediaDecodeError(f"Video stream in {path} decoded 0 frames.")

            if pts_list:
                v_first_pts_ms = min(pts_list)
                v_last_pts_ms = max(pts_list)
                if len(pts_list) >= 3:
                    deltas = [pts_list[i + 1] - pts_list[i] for i in range(len(pts_list) - 1) if pts_list[i + 1] > pts_list[i]]
                    if deltas and (max(deltas) - min(deltas)) > 5:
                        is_vfr = True
                    if last_frame_dur_ms is None and deltas:
                        last_frame_dur_ms = deltas[-1]
                v_last_dur_ms = last_frame_dur_ms
                v_dec_dur_ms = (v_last_pts_ms - v_first_pts_ms) + (last_frame_dur_ms or 0)

        # Re-open cleanly to decode audio stream independently without interfering with video seek state
        has_audio = len(a_streams) > 0
        audio_decodable = False
        a_codec: str | None = None
        a_sr: int | None = None
        a_ch: int | None = None
        a_tb_str: str | None = None
        a_start_ms: int | None = None
        a_dec_dur_ms: int | None = None
        a_samples = 0
        a_is_silent: bool | None = None

        if has_audio:
            a_stream = a_streams[0]
            a_codec = str(a_stream.codec_context.name)
            a_sr = int(a_stream.codec_context.sample_rate) if a_stream.codec_context.sample_rate else None
            a_ch = int(a_stream.codec_context.channels) if a_stream.codec_context.channels else None
            a_tb = a_stream.time_base
            a_tb_str = str(a_tb)
            if a_stream.start_time is not None and a_tb is not None:
                a_start_ms = int(round(float(a_stream.start_time * a_tb) * 1000.0))

            with av.open(str(path), mode="r") as a_cont:
                resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
                max_abs_amp = 0
                decoded_a_frames = 0
                try:
                    for aframe in a_cont.decode(audio=0):
                        decoded_a_frames += 1
                        for resampled in resampler.resample(aframe):
                            raw = bytes(resampled.planes[0])
                            a_samples += resampled.samples
                            # Check peak amplitude in signed 16-bit PCM to distinguish true silence
                            if max_abs_amp < 32 and raw:
                                mv = memoryview(raw).cast("h")
                                peak = max(abs(min(mv)), abs(max(mv)))
                                if peak > max_abs_amp:
                                    max_abs_amp = peak
                    # Flush resampler
                    for resampled in resampler.resample(None):
                        raw = bytes(resampled.planes[0])
                        a_samples += resampled.samples
                        if max_abs_amp < 32 and raw:
                            mv = memoryview(raw).cast("h")
                            peak = max(abs(min(mv)), abs(max(mv)))
                            if peak > max_abs_amp:
                                max_abs_amp = peak
                    if decoded_a_frames > 0 and a_samples > 0:
                        audio_decodable = True
                        a_dec_dur_ms = int(round((a_samples / 16000.0) * 1000.0))
                        a_is_silent = max_abs_amp < 32
                    else:
                        notes.append("audio_stream_present_but_zero_decoded_samples")
                except Exception as exc:
                    notes.append(f"audio_decode_failed:{exc}")
        else:
            notes.append("no_audio_stream")

        if mp4_box is not None and mp4_box.video_track_duration_ms is not None and container_dur_ms is not None:
            if abs(container_dur_ms - mp4_box.video_track_duration_ms) > 1:
                notes.append(
                    f"container_vs_video_tkhd_delta_ms:{container_dur_ms - mp4_box.video_track_duration_ms}"
                )
        if mp4_box is not None and mp4_box.video_elst_media_offset_ms not in (None, 0.0):
            notes.append(f"video_elst_offset_ms:{mp4_box.video_elst_media_offset_ms}")

        return VideoStreamProbe(
            path=str(path),
            sha256=digest,
            container_format=container_fmt,
            container_duration_ms=container_dur_ms,
            has_video=has_video,
            video_codec=v_codec,
            width=width,
            height=height,
            rotation_degrees=rotation,
            video_time_base=v_tb_str,
            video_start_time_ms=v_start_ms,
            video_elst_offset_ms=mp4_box.video_elst_media_offset_ms if mp4_box else None,
            video_track_duration_ms=mp4_box.video_track_duration_ms if mp4_box else None,
            video_first_pts_ms=v_first_pts_ms,
            video_last_pts_ms=v_last_pts_ms,
            video_last_frame_duration_ms=v_last_dur_ms,
            video_decoded_duration_ms=v_dec_dur_ms,
            decoded_frame_count=frame_count,
            is_vfr=is_vfr,
            has_audio_stream=has_audio,
            audio_decodable=audio_decodable,
            audio_codec=a_codec,
            audio_sample_rate=a_sr,
            audio_channels=a_ch,
            audio_time_base=a_tb_str,
            audio_start_time_ms=a_start_ms,
            audio_elst_offset_ms=mp4_box.audio_elst_media_offset_ms if mp4_box else None,
            audio_track_duration_ms=mp4_box.audio_track_duration_ms if mp4_box else None,
            audio_decoded_duration_ms=a_dec_dur_ms,
            audio_decoded_samples=a_samples,
            audio_is_silent=a_is_silent,
            probe_notes=tuple(notes),
        )
    except MediaDecodeError:
        raise
    except Exception as exc:
        raise MediaDecodeError(f"Error probing video stream {path}: {exc}") from exc
    finally:
        container.close()


def _frame_to_jpeg(
    av_frame: Any,
    *,
    rotation_degrees: int = 0,
    crop: NormalizedCrop | None = None,
    max_dimension: int = 1024,
    jpeg_quality: int = 88,
) -> tuple[bytes, int, int]:
    """Convert a PyAV VideoFrame to oriented, optionally cropped JPEG bytes."""
    img = av_frame.to_image()
    if rotation_degrees == 90:
        img = img.rotate(-90, expand=True)
    elif rotation_degrees == 180:
        img = img.rotate(180, expand=True)
    elif rotation_degrees == 270:
        img = img.rotate(90, expand=True)
    if crop is not None:
        w, h = img.size
        left = int(round(crop.x0 * w))
        top = int(round(crop.y0 * h))
        right = max(left + 1, int(round(crop.x1 * w)))
        bottom = max(top + 1, int(round(crop.y1 * h)))
        img = img.crop((left, top, min(w, right), min(h, bottom)))
    if max(img.size) > max_dimension:
        img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=jpeg_quality)
    return buf.getvalue(), img.width, img.height


def extract_uniform_frames(
    path: Path,
    *,
    handle_prefix: str = "frame",
    fps: float = 1.0,
    interval_ms: TimeIntervalMs | None = None,
    crop: NormalizedCrop | None = None,
    max_frames: int = 32,
) -> tuple[ExtractedFrame, ...]:
    """Extract timestamped frames on a fixed grid (default 1 fps) with boundary coverage.

    Uses true frame presentation timestamps (`frame.pts * stream.time_base`)
    rather than frame index arithmetic so VFR streams stay accurately aligned.
    """
    if fps <= 0:
        raise MediaDecodeError(f"fps must be positive, got {fps}.")
    probe = probe_video_stream(path)
    step_ms = int(round(1000.0 / fps))
    start_bound = interval_ms.start_ms if interval_ms is not None else (probe.video_first_pts_ms or 0)
    end_bound = interval_ms.end_ms if interval_ms is not None else (
        (probe.video_last_pts_ms or 0) + (probe.video_last_frame_duration_ms or 1)
    )
    span_ms = max(1, end_bound - start_bound)
    if max_frames >= 1 and (span_ms / max(1, step_ms)) > max_frames:
        # Spread `max_frames` across the entire requested interval instead of truncating early.
        step_ms = max(step_ms, int(math.ceil(span_ms / float(max_frames))))

    # Target sample timestamps on uniform grid + explicit end-boundary coverage
    targets: list[int] = []
    t = start_bound
    while t < end_bound and len(targets) < max_frames:
        targets.append(t)
        t += step_ms
    if end_bound > start_bound and (not targets or (end_bound - 1 - targets[-1]) >= step_ms // 2) and len(targets) < max_frames:
        targets.append(max(start_bound, end_bound - 1))

    return _decode_frames_at_targets(
        path,
        targets_ms=targets,
        handle_prefix=handle_prefix,
        rotation_degrees=probe.rotation_degrees,
        crop=crop,
    )


def extract_targeted_frames(
    path: Path,
    *,
    interval_ms: TimeIntervalMs,
    handle_prefix: str = "tframe",
    fps: float = 4.0,
    crop: NormalizedCrop | None = None,
    max_frames: int = 24,
) -> tuple[ExtractedFrame, ...]:
    """Extract high-density (4–8 fps) timestamped frames inside a targeted original interval.

    Seeks to the preceding keyframe before `interval_ms.start_ms` and decodes
    forward using exact presentation timestamps.
    """
    if not (1.0 <= fps <= 12.0):
        raise MediaDecodeError(f"Targeted fps should be in [1.0, 12.0], got {fps}.")
    probe = probe_video_stream(path)
    step_ms = max(1, int(round(1000.0 / fps)))
    targets: list[int] = []
    t = interval_ms.start_ms
    while t <= interval_ms.end_ms and len(targets) < max_frames:
        targets.append(t)
        t += step_ms
    if targets and targets[-1] < interval_ms.end_ms and len(targets) < max_frames:
        targets.append(interval_ms.end_ms)

    return _decode_frames_at_targets(
        path,
        targets_ms=targets,
        handle_prefix=handle_prefix,
        rotation_degrees=probe.rotation_degrees,
        crop=crop,
    )


def _decode_frames_at_targets(
    path: Path,
    *,
    targets_ms: list[int],
    handle_prefix: str,
    rotation_degrees: int,
    crop: NormalizedCrop | None,
) -> tuple[ExtractedFrame, ...]:
    """Seek to preceding keyframe and select the closest decoded frame for each target timestamp."""
    if not targets_ms:
        return ()
    sorted_targets = sorted(set(targets_ms))
    first_target = sorted_targets[0]

    selected: list[ExtractedFrame] = []
    used_pts: set[int] = set()

    with av.open(str(path), mode="r") as container:
        vs = container.streams.video[0]
        v_tb = vs.time_base
        # Seek to preceding keyframe before first_target (backward=True) for accuracy on VFR
        if first_target > 0:
            try:
                seek_ts = int((first_target / 1000.0) / float(v_tb))
                container.seek(seek_ts, backward=True, stream=vs)
            except Exception:
                container.seek(0)

        target_idx = 0
        last_frame_tuple: tuple[int, Any, int | None] | None = None

        for frame in container.decode(video=0):
            if frame.pts is None:
                continue
            pts_ms = int(round(float(frame.pts * v_tb) * 1000.0))
            while target_idx < len(sorted_targets) and pts_ms >= sorted_targets[target_idx]:
                # Pick whichever of current frame or previous frame is closer to target
                chosen_pts_ms, chosen_frame, chosen_raw_pts = pts_ms, frame, int(frame.pts)
                if last_frame_tuple is not None:
                    prev_ms, prev_frame, prev_raw = last_frame_tuple
                    if abs(prev_ms - sorted_targets[target_idx]) < abs(pts_ms - sorted_targets[target_idx]):
                        chosen_pts_ms, chosen_frame, chosen_raw_pts = prev_ms, prev_frame, prev_raw
                if chosen_pts_ms not in used_pts:
                    used_pts.add(chosen_pts_ms)
                    jpg, w, h = _frame_to_jpeg(chosen_frame, rotation_degrees=rotation_degrees, crop=crop)
                    selected.append(
                        ExtractedFrame(
                            frame_handle=f"{handle_prefix}_{len(selected) + 1:02d}@{chosen_pts_ms}ms",
                            original_pts_ms=chosen_pts_ms,
                            raw_pts=chosen_raw_pts,
                            time_base=str(v_tb),
                            width=w,
                            height=h,
                            jpeg_bytes=jpg,
                            sha256=hashlib.sha256(jpg).hexdigest(),
                        )
                    )
                target_idx += 1
            last_frame_tuple = (pts_ms, frame, int(frame.pts))
            if target_idx >= len(sorted_targets):
                break

        # If any trailing targets remain past the last decoded frame, emit the final frame once
        if target_idx < len(sorted_targets) and last_frame_tuple is not None:
            prev_ms, prev_frame, prev_raw = last_frame_tuple
            if prev_ms not in used_pts:
                used_pts.add(prev_ms)
                jpg, w, h = _frame_to_jpeg(prev_frame, rotation_degrees=rotation_degrees, crop=crop)
                selected.append(
                    ExtractedFrame(
                        frame_handle=f"{handle_prefix}_{len(selected) + 1:02d}@{prev_ms}ms",
                        original_pts_ms=prev_ms,
                        raw_pts=prev_raw,
                        time_base=str(v_tb),
                        width=w,
                        height=h,
                        jpeg_bytes=jpg,
                        sha256=hashlib.sha256(jpg).hexdigest(),
                    )
                )

    return tuple(selected)


def extract_audio_wav(
    path: Path,
    *,
    audio_handle: str = "audio_01",
    interval_ms: TimeIntervalMs | None = None,
    sample_rate: int = 16000,
) -> ExtractedAudioClip | None:
    """Extract a 16 kHz mono 16-bit PCM WAV clip from a verified decodable audio stream.

    Returns `None` if the video has no audio stream or zero decodable audio samples.
    """
    probe = probe_video_stream(path)
    if not probe.has_audio_stream or not probe.audio_decodable:
        return None

    pcm_chunks: list[bytes] = []
    max_abs_amp = 0
    start_ms = interval_ms.start_ms if interval_ms is not None else 0
    end_ms = interval_ms.end_ms if interval_ms is not None else (probe.audio_decoded_duration_ms or probe.container_duration_ms or 0)

    with av.open(str(path), mode="r") as container:
        a_stream = container.streams.audio[0]
        a_tb = a_stream.time_base
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)

        for frame in container.decode(audio=0):
            f_ms = int(round(float(frame.pts * a_tb) * 1000.0)) if (frame.pts is not None and a_tb is not None) else 0
            if interval_ms is not None:
                if f_ms > interval_ms.end_ms:
                    break
                if f_ms + int(round((frame.samples / max(1, frame.sample_rate)) * 1000.0)) < interval_ms.start_ms:
                    continue
            for resampled in resampler.resample(frame):
                raw = bytes(resampled.planes[0])
                if raw:
                    pcm_chunks.append(raw)
                    if max_abs_amp < 32:
                        mv = memoryview(raw).cast("h")
                        peak = max(abs(min(mv)), abs(max(mv)))
                        if peak > max_abs_amp:
                            max_abs_amp = peak

        for resampled in resampler.resample(None):
            raw = bytes(resampled.planes[0])
            if raw:
                pcm_chunks.append(raw)

    pcm_bytes = b"".join(pcm_chunks)
    if not pcm_bytes:
        return None

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    wav_bytes = buf.getvalue()
    total_samples = len(pcm_bytes) // 2
    dur_ms = int(round((total_samples / float(sample_rate)) * 1000.0))

    return ExtractedAudioClip(
        audio_handle=audio_handle,
        original_start_ms=start_ms,
        original_end_ms=max(start_ms + dur_ms, end_ms) if interval_ms is None else end_ms,
        sample_rate=sample_rate,
        channels=1,
        duration_ms=dur_ms,
        wav_bytes=wav_bytes,
        sha256=hashlib.sha256(wav_bytes).hexdigest(),
        is_silent=max_abs_amp < 32,
    )
