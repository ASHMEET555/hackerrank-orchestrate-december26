"""Creative media path resolution, boundary enforcement, and header inspection.

Purpose:
    Resolve `ads.media_path` entries (including empty text-only ads and
    LF/CRLF multiline carousels) to real files under `dataset/media/`, verify
    path-traversal containment, validate JPEG and MP4 binary headers locally,
    and parse MP4 `moov` container/track timeline metadata using stdlib only.

Important invariants:
    - Never trust filenames or extensions alone; always check file magic bytes.
    - Resolved paths must remain strictly inside `(dataset_dir / "media").resolve()`.
    - Multiline paths preserve 1-based card order and repeated positions.
    - Empty `""` paths are legitimate text-only creatives (`media_assets = ()`).
"""

from __future__ import annotations

import struct
from pathlib import Path

from .models import MediaAssetRef, MediaFileInfo, MediaValidationError, MP4TimelineInfo

_JPEG_EXTENSIONS = frozenset({".jpg", ".jpeg"})
_MP4_EXTENSIONS = frozenset({".mp4"})


def _parse_mp4_boxes(buf: bytes, start: int, end: int) -> dict[str, object]:
    """Recursively parse `moov`, `mvhd`, `trak`, `tkhd`, `mdhd`, `hdlr`, and `elst` boxes."""
    result: dict[str, object] = {"mvhd": None, "tracks": []}

    def _walk_track(t_start: int, t_end: int) -> dict[str, object]:
        tinfo: dict[str, object] = {
            "tkhd_duration": None,
            "handler_type": None,
            "mdhd_timescale": None,
            "mdhd_duration": None,
            "elst_entries": [],
        }

        def _walk(s: int, e: int) -> None:
            pos = s
            while pos + 8 <= e:
                size, btype = struct.unpack(">I4s", buf[pos : pos + 8])
                hdr = 8
                if size == 1:
                    if pos + 16 > e:
                        break
                    size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
                    hdr = 16
                elif size == 0:
                    size = e - pos
                if size < hdr or pos + size > e:
                    break
                name = btype.decode("latin1")
                b_start = pos + hdr
                b_end = pos + size

                if name in ("mdia", "edts"):
                    _walk(b_start, b_end)
                elif name == "tkhd" and b_end - b_start >= 24:
                    ver = buf[b_start]
                    if ver == 0 and b_end - b_start >= 24:
                        tinfo["tkhd_duration"] = struct.unpack(">I", buf[b_start + 20 : b_start + 24])[0]
                    elif ver == 1 and b_end - b_start >= 36:
                        tinfo["tkhd_duration"] = struct.unpack(">Q", buf[b_start + 28 : b_start + 36])[0]
                elif name == "mdhd" and b_end - b_start >= 20:
                    ver = buf[b_start]
                    if ver == 0 and b_end - b_start >= 20:
                        ts, dur = struct.unpack(">II", buf[b_start + 12 : b_start + 20])
                        tinfo["mdhd_timescale"] = ts
                        tinfo["mdhd_duration"] = dur
                    elif ver == 1 and b_end - b_start >= 32:
                        ts, dur = struct.unpack(">IQ", buf[b_start + 20 : b_start + 32])
                        tinfo["mdhd_timescale"] = ts
                        tinfo["mdhd_duration"] = dur
                elif name == "hdlr" and b_end - b_start >= 12:
                    tinfo["handler_type"] = buf[b_start + 8 : b_start + 12].decode("latin1")
                elif name == "elst" and b_end - b_start >= 8:
                    ver = buf[b_start]
                    cnt = struct.unpack(">I", buf[b_start + 4 : b_start + 8])[0]
                    ep = b_start + 8
                    entries: list[tuple[int, int]] = []
                    for _ in range(cnt):
                        if ver == 0 and ep + 12 <= b_end:
                            seg_dur, med_time = struct.unpack(">Ii", buf[ep : ep + 8])
                            ep += 12
                            entries.append((seg_dur, med_time))
                        elif ver == 1 and ep + 20 <= b_end:
                            seg_dur, med_time = struct.unpack(">Qq", buf[ep : ep + 16])
                            ep += 20
                            entries.append((seg_dur, med_time))
                        else:
                            break
                    tinfo["elst_entries"] = entries
                pos = b_end

        _walk(t_start, t_end)
        return tinfo

    def _walk_top(s: int, e: int) -> None:
        pos = s
        while pos + 8 <= e:
            size, btype = struct.unpack(">I4s", buf[pos : pos + 8])
            hdr = 8
            if size == 1:
                if pos + 16 > e:
                    break
                size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
                hdr = 16
            elif size == 0:
                size = e - pos
            if size < hdr or pos + size > e:
                break
            name = btype.decode("latin1")
            b_start = pos + hdr
            b_end = pos + size

            if name == "moov":
                _walk_top(b_start, b_end)
            elif name == "mvhd" and b_end - b_start >= 20:
                ver = buf[b_start]
                if ver == 0 and b_end - b_start >= 20:
                    ts, dur = struct.unpack(">II", buf[b_start + 12 : b_start + 20])
                    result["mvhd"] = (ts, dur)
                elif ver == 1 and b_end - b_start >= 32:
                    ts, dur = struct.unpack(">IQ", buf[b_start + 20 : b_start + 32])
                    result["mvhd"] = (ts, dur)
            elif name == "trak":
                tracks = result["tracks"]
                assert isinstance(tracks, list)
                tracks.append(_walk_track(b_start, b_end))
            pos = b_end

    _walk_top(start, end)
    return result


def probe_mp4_timeline(path: Path) -> MP4TimelineInfo | None:
    """Inspect MP4 container (`mvhd`) and track (`tkhd`/`mdhd`/`elst`) durations locally.

    Separating container duration from video and audio track timelines makes it
    possible to reconcile container vs. stream length differences without
    external tools or media uploads.
    """
    data = path.read_bytes()
    parsed = _parse_mp4_boxes(data, 0, len(data))
    mvhd = parsed["mvhd"]
    if not isinstance(mvhd, tuple):
        return None
    movie_ts, movie_dur = mvhd
    if movie_ts <= 0:
        return None
    container_ms = round(movie_dur * 1000 / movie_ts)

    v_tkhd_ms: int | None = None
    v_mdhd_ms: float | None = None
    v_elst_offset_ms: float | None = None
    a_tkhd_ms: int | None = None
    a_mdhd_ms: float | None = None
    a_elst_offset_ms: float | None = None

    tracks = parsed["tracks"]
    assert isinstance(tracks, list)
    for track in tracks:
        assert isinstance(track, dict)
        htype = track.get("handler_type")
        tkhd_dur = track.get("tkhd_duration")
        mdhd_ts = track.get("mdhd_timescale")
        mdhd_dur = track.get("mdhd_duration")
        elst_entries = track.get("elst_entries", [])

        tkhd_ms = round(tkhd_dur * 1000 / movie_ts) if isinstance(tkhd_dur, int) else None
        mdhd_ms = (
            round(mdhd_dur * 1000 / mdhd_ts, 3)
            if isinstance(mdhd_dur, int) and isinstance(mdhd_ts, int) and mdhd_ts > 0
            else None
        )
        elst_offset_ms: float | None = None
        if isinstance(elst_entries, list) and elst_entries and isinstance(mdhd_ts, int) and mdhd_ts > 0:
            first_med_time = elst_entries[0][1]
            if isinstance(first_med_time, int) and first_med_time >= 0:
                elst_offset_ms = round(first_med_time * 1000 / mdhd_ts, 3)

        if htype == "vide" and v_tkhd_ms is None:
            v_tkhd_ms = tkhd_ms
            v_mdhd_ms = mdhd_ms
            v_elst_offset_ms = elst_offset_ms
        elif htype == "soun" and a_tkhd_ms is None:
            a_tkhd_ms = tkhd_ms
            a_mdhd_ms = mdhd_ms
            a_elst_offset_ms = elst_offset_ms

    return MP4TimelineInfo(
        container_timescale=movie_ts,
        container_duration_raw=movie_dur,
        container_duration_ms=container_ms,
        video_track_duration_ms=v_tkhd_ms,
        video_media_duration_ms=v_mdhd_ms,
        video_elst_media_offset_ms=v_elst_offset_ms,
        audio_track_duration_ms=a_tkhd_ms,
        audio_media_duration_ms=a_mdhd_ms,
        audio_elst_media_offset_ms=a_elst_offset_ms,
    )


def detect_media_signature(path: Path) -> str:
    """Inspect magic bytes of a creative asset file and return its detected format."""
    with path.open("rb") as handle:
        head = handle.read(16)
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "mp4"
    return f"unknown({head[:8].hex()})"


def validate_media_file(
    dataset_dir: Path,
    raw_rel_path: str,
    *,
    context: str,
    cache: dict[str, MediaFileInfo] | None = None,
) -> MediaFileInfo:
    """Resolve and validate one media file path inside `dataset_dir / 'media'`.

    Rejects:
        - Absolute paths or path escapes outside `dataset/media/`.
        - Missing files or non-file targets.
        - Unsupported extensions or mismatches between extension and magic bytes.
    """
    cleaned = raw_rel_path.strip()
    if not cleaned:
        raise MediaValidationError(f"{context}: empty media path line.")

    # Reject Windows drive letters or leading slashes before resolving.
    candidate_rel = Path(cleaned)
    if candidate_rel.is_absolute():
        raise MediaValidationError(f"{context}: absolute media path {cleaned!r} is forbidden.")

    media_root = (dataset_dir / "media").resolve()
    resolved = (dataset_dir / candidate_rel).resolve()

    try:
        resolved.relative_to(media_root)
    except ValueError as exc:
        raise MediaValidationError(
            f"{context}: media path {cleaned!r} escapes dataset/media/ directory."
        ) from exc

    rel_posix = resolved.relative_to(dataset_dir.resolve()).as_posix()
    if cache is not None and rel_posix in cache:
        return cache[rel_posix]

    if not resolved.is_file():
        raise MediaValidationError(f"{context}: referenced media file does not exist: {cleaned!r}.")

    ext = resolved.suffix.lower()
    detected = detect_media_signature(resolved)
    if ext in _JPEG_EXTENSIONS:
        expected_fmt = "jpeg"
    elif ext in _MP4_EXTENSIONS:
        expected_fmt = "mp4"
    else:
        raise MediaValidationError(
            f"{context}: unsupported media extension {ext!r} on {rel_posix!r}."
        )

    if detected != expected_fmt:
        raise MediaValidationError(
            f"{context}: signature mismatch for {rel_posix!r}: extension declares "
            f"{expected_fmt!r}, magic bytes indicate {detected!r}."
        )

    mp4_info = probe_mp4_timeline(resolved) if detected == "mp4" else None
    info = MediaFileInfo(
        relative_path=rel_posix,
        declared_extension=ext,
        detected_format=detected,
        size_bytes=resolved.stat().st_size,
        mp4_info=mp4_info,
    )
    if cache is not None:
        cache[rel_posix] = info
    return info


def resolve_ad_media_paths(
    dataset_dir: Path,
    raw_media_path: str,
    *,
    ad_id: str,
    cache: dict[str, MediaFileInfo],
) -> tuple[MediaAssetRef, ...]:
    """Resolve `ads.media_path` (empty, single-line, or LF/CRLF multiline carousel).

    Preserves 1-based card positions and repeated asset references when an ad
    carousel lists the same file more than once.
    """
    if raw_media_path == "":
        return ()
    if raw_media_path.strip() == "":
        raise MediaValidationError(f"ads.sqlite ({ad_id}): whitespace-only media_path.")

    lines = raw_media_path.splitlines()
    refs: list[MediaAssetRef] = []
    for card_idx, raw_line in enumerate(lines, start=1):
        trimmed = raw_line.strip()
        if not trimmed:
            raise MediaValidationError(
                f"ads.sqlite ({ad_id}): blank line at carousel position {card_idx}."
            )
        info = validate_media_file(
            dataset_dir,
            trimmed,
            context=f"ads.sqlite ({ad_id}, card {card_idx})",
            cache=cache,
        )
        refs.append(MediaAssetRef(card_index=card_idx, raw_path=trimmed, file_info=info))
    return tuple(refs)
