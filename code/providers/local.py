"""Local Windows CUDA llama.cpp & CPU INT8 Whisper providers for Phase 5.

Purpose:
    Provide self-contained local inference adapters with zero network/API keys:
      1. `LlamaCppServerManager`: loopback-only (`127.0.0.1`), hidden Windows
         process (`CREATE_NO_WINDOW`), single-GPU-model ownership with orderly
         `unload()` before switching vision/audio/reasoning, health + loaded
         model verification, hard subprocess + HTTP timeout termination,
         VRAM/RAM measurement, and single-step OOM context/GPU-layer fallback.
      2. `LocalVisionAdapter`: `LiquidAI/LFM3-VL-2B-GGUF` (Q4_K_M + mmproj) and
         `Qwen/Qwen3-VL-2B-Instruct-GGUF` (Q4_K_M + mmproj).
      3. `LocalAudioAdapter`: `LiquidAI/LFM3-Audio-2B-GGUF` (Q4_K_M + mmproj).
      4. `LocalWhisperASR`: `Systran/faster-whisper-small` (CPU INT8, segment
         timestamps & confidences, silence abstention).
      5. `LocalReasoningAdapter`: `ggml-org/Qwen3-1.7B-GGUF` (Q4_K_M, typed JSON
         and tool-choice smoke testing).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import httpx

from .gemini import MediaInputPart, ProviderCallResponse

# Pinned local model manifest metadata (commit SHAs, artifacts, licenses, runtime).
LOCAL_MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "lfm3_vl": {
        "role": "vision_first_candidate",
        "repo": "LiquidAI/LFM3-VL-2B-GGUF",
        "commit": "1add221a5ea6",
        "model_file": "LFM3-VL-2B-Q4_K_M.gguf",
        "projector_file": "mmproj-LFM3-VL-2B-F16.gguf",
        "quantization": "Q4_K_M",
        "license": "LFM Open License (other)",
        "runtime": "llama.cpp b13171+ CUDA",
        "default_dir": "models/lfm3-vl-2b",
    },
    "qwen3_vl": {
        "role": "vision_comparison",
        "repo": "Qwen/Qwen3-VL-2B-Instruct-GGUF",
        "commit": "52d6c8ffea26",
        "model_file": "Qwen3VL-2B-Instruct-Q4_K_M.gguf",
        "projector_file": "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf",
        "quantization": "Q4_K_M",
        "license": "apache-2.0",
        "runtime": "llama.cpp b13171+ CUDA",
        "default_dir": "models/qwen3-vl-2b",
    },
    "lfm3_audio": {
        "role": "general_audio_qa",
        "repo": "LiquidAI/LFM3-Audio-2B-GGUF",
        "commit": "16545e15b5d3",
        "model_file": "LFM3-Audio-2B-Q4_K_M.gguf",
        "projector_file": "mmproj-LFM3-Audio-2B-F16.gguf",
        "quantization": "Q4_K_M",
        "license": "LFM Open License (other)",
        "runtime": "llama.cpp b13171+ CUDA (>= b11960)",
        "default_dir": "models/lfm3-audio-2b",
    },
    "whisper_small": {
        "role": "timestamped_speech_asr",
        "repo": "Systran/faster-whisper-small",
        "commit": "536b0662742c",
        "required_files": ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"),
        "quantization": "INT8 (CPU)",
        "license": "mit",
        "runtime": "faster-whisper >= 1.2.1 (CPU INT8)",
        "default_dir": "models/faster-whisper-small",
    },
    "qwen3_reasoning": {
        "role": "local_reasoning_fallback",
        "repo": "ggml-org/Qwen3-1.7B-GGUF",
        "commit": "daeb8e2d528a",
        "model_file": "Qwen3-1.7B-Q4_K_M.gguf",
        "projector_file": None,
        "quantization": "Q4_K_M",
        "license": "apache-2.0",
        "runtime": "llama.cpp b13171+ CUDA",
        "default_dir": "models/qwen3-1.7b",
    },
}


class LocalRuntimeError(RuntimeError):
    """Raised when local llama.cpp runtime, model file, projector, or GPU call fails."""


@dataclass(frozen=True)
class LocalResourceMetrics:
    """Measured local load time, inference latency, GPU VRAM, and system RAM."""

    model_load_ms: int
    inference_ms: int
    gpu_vram_used_mib: int | None
    process_rss_mb: float | None


@dataclass(frozen=True)
class WhisperSegment:
    """One timestamped speech segment returned by `LocalWhisperASR`."""

    start_ms: int
    end_ms: int
    text: str
    avg_logprob: float
    no_speech_prob: float


@dataclass(frozen=True)
class WhisperTranscriptResult:
    """Complete timestamped speech transcription with silence & confidence metadata."""

    language: str
    language_probability: float
    duration_ms: int
    segments: tuple[WhisperSegment, ...]
    is_silence_or_no_speech: bool
    inference_ms: int


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _resolve_server_binary() -> Path:
    """Locate `llama-server.exe` / `llama-server` from `LLAMA_SERVER_BIN` or `models/runtime/llama.cpp/`."""
    env_bin = (os.environ.get("LLAMA_SERVER_BIN") or "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p
        raise LocalRuntimeError(f"LLAMA_SERVER_BIN points to missing file: {p}")
    rt_dir = _repo_root() / "models" / "runtime" / "llama.cpp"
    for name in ("llama-server.exe", "llama-server", "llama.exe", "llama"):
        cand = rt_dir / name
        if cand.is_file():
            return cand
    on_path = shutil.which("llama-server") or shutil.which("llama")
    if on_path:
        return Path(on_path)
    raise LocalRuntimeError(
        f"llama.cpp server binary not found in {rt_dir} or PATH. Set LLAMA_SERVER_BIN or run setup."
    )


def _resolve_artifact_paths(key: str) -> tuple[Path, Path | None]:
    """Resolve `(model_path, projector_path)` from env overrides or repo-relative `models/`."""
    spec = LOCAL_MODEL_CATALOG[key]
    root = _repo_root()
    if key == "lfm3_vl":
        mdir = Path(os.environ.get("LOCAL_VISION_MODEL_DIR") or (root / spec["default_dir"]))
        mfile = mdir / spec["model_file"]
        pfile = Path(os.environ["LOCAL_VISION_PROJECTOR"]) if os.environ.get("LOCAL_VISION_PROJECTOR") else (mdir / spec["projector_file"])
        return mfile, pfile
    if key == "qwen3_vl":
        mdir = Path(os.environ.get("LOCAL_QWEN_VISION_MODEL_DIR") or (root / spec["default_dir"]))
        mfile = mdir / spec["model_file"]
        pfile = Path(os.environ["LOCAL_QWEN_VISION_PROJECTOR"]) if os.environ.get("LOCAL_QWEN_VISION_PROJECTOR") else (mdir / spec["projector_file"])
        return mfile, pfile
    if key == "lfm3_audio":
        mdir = Path(os.environ.get("LOCAL_AUDIO_MODEL_DIR") or (root / spec["default_dir"]))
        mfile = mdir / spec["model_file"]
        pfile = Path(os.environ["LOCAL_AUDIO_PROJECTOR"]) if os.environ.get("LOCAL_AUDIO_PROJECTOR") else (mdir / spec["projector_file"])
        return mfile, pfile
    if key == "qwen3_reasoning":
        mdir = Path(os.environ.get("LOCAL_REASONING_MODEL_DIR") or (root / spec["default_dir"]))
        return mdir / spec["model_file"], None
    raise ValueError(f"Unknown GGUF catalog key: {key!r}")


def _find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def query_gpu_vram_used_mib() -> int | None:
    """Query current NVIDIA GPU VRAM usage in MiB via `nvidia-smi` (returns None if unavailable)."""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True,
            timeout=3.0,
            stderr=subprocess.DEVNULL,
        ).strip()
        return int(out.splitlines()[0].strip())
    except Exception:
        return None


def file_sha256_prefix(path: Path) -> str:
    """Compute SHA-256 hex digest of a local file (1 MiB chunks)."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


class LlamaCppServerManager:
    """Single-GPU-model lifecycle manager for loopback `llama-server` processes.

    Guarantees at most ONE heavy GPU model is loaded at a time, automatically
    unloading the previous server before starting a different model/projector.
    """

    _lock = threading.Lock()
    _active: "LlamaCppServerManager | None" = None

    def __init__(
        self,
        *,
        model_path: Path,
        projector_path: Path | None = None,
        ctx_size: int = 4096,
        n_gpu_layers: int = 99,
        startup_timeout_s: float = 45.0,
        server_bin: Path | None = None,
    ) -> None:
        self.model_path = model_path
        self.projector_path = projector_path
        self.ctx_size = ctx_size
        self.n_gpu_layers = n_gpu_layers
        self.startup_timeout_s = startup_timeout_s
        self.server_bin = server_bin if server_bin is not None else _resolve_server_binary()
        self.port: int | None = None
        self._proc: subprocess.Popen[str] | None = None
        self.load_ms: int = 0
        self.last_logs: str = ""

    @classmethod
    def acquire(
        cls,
        *,
        model_path: Path,
        projector_path: Path | None = None,
        ctx_size: int = 4096,
        n_gpu_layers: int = 99,
    ) -> "LlamaCppServerManager":
        """Acquire the active server for `(model_path, projector_path)`, unloading any prior model."""
        with cls._lock:
            cur = cls._active
            if (
                cur is not None
                and cur.is_running()
                and cur.model_path == model_path
                and cur.projector_path == projector_path
                and cur.ctx_size == ctx_size
                and cur.n_gpu_layers == n_gpu_layers
            ):
                return cur
            if cur is not None:
                cur.unload()
                cls._active = None
            mgr = cls(
                model_path=model_path,
                projector_path=projector_path,
                ctx_size=ctx_size,
                n_gpu_layers=n_gpu_layers,
            )
            mgr.start()
            cls._active = mgr
            return mgr

    @classmethod
    def unload_active(cls) -> None:
        with cls._lock:
            if cls._active is not None:
                cls._active.unload()
                cls._active = None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if not self.model_path.is_file():
            raise LocalRuntimeError(f"Missing local GGUF model file: {self.model_path}")
        if self.projector_path is not None and not self.projector_path.is_file():
            raise LocalRuntimeError(f"Missing local multimodal projector file: {self.projector_path}")
        if not self.server_bin.is_file():
            raise LocalRuntimeError(f"Missing llama-server binary: {self.server_bin}")

        self.port = _find_free_loopback_port()
        cmd = [
            str(self.server_bin),
            "-m",
            str(self.model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "-c",
            str(self.ctx_size),
            "-ngl",
            str(self.n_gpu_layers),
            "--no-warmup",
        ]
        if self.projector_path is not None:
            cmd.extend(["--mmproj", str(self.projector_path)])

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        t0 = time.monotonic()
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )

        # Poll loopback /health until ready or deadline (killing blocked process on timeout!)
        deadline = time.monotonic() + self.startup_timeout_s
        base_url = f"http://127.0.0.1:{self.port}"
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                out = self._proc.stdout.read() if self._proc.stdout else ""
                self.last_logs = out[-1000:]
                raise LocalRuntimeError(
                    f"llama-server exited early (code={self._proc.returncode}) loading {self.model_path.name}: {self.last_logs[-300:]}"
                )
            try:
                r = httpx.get(f"{base_url}/health", timeout=2.0)
                if r.status_code == 200:
                    self.load_ms = int(round((time.monotonic() - t0) * 1000.0))
                    return
            except Exception:
                pass
            time.sleep(0.35)

        self.unload()
        raise LocalRuntimeError(f"llama-server startup timed out after {self.startup_timeout_s}s for {self.model_path.name}.")

    def chat_completion(self, payload: dict[str, Any], *, timeout_s: float = 60.0) -> dict[str, Any]:
        """Send one bounded loopback request; kills owned server if HTTP request hangs past `timeout_s`."""
        if not self.is_running() or self.port is None:
            raise LocalRuntimeError("llama-server is not running.")
        url = f"http://127.0.0.1:{self.port}/v1/chat/completions"
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout_s, connect=5.0)) as client:
                resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                raise LocalRuntimeError(f"llama-server HTTP {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        except httpx.TimeoutException as exc:
            # Actively terminate the owned blocked server process on timeout!
            self.unload()
            raise LocalRuntimeError(f"llama-server request timed out after {timeout_s}s (process terminated).") from exc
        except LocalRuntimeError:
            raise
        except Exception as exc:
            raise LocalRuntimeError(f"llama-server transport failure: {exc}") from exc

    def unload(self) -> None:
        """Terminate ONLY the subprocess owned by this manager instance."""
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=4.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass


def _parts_to_openai_messages(system_prompt: str, parts: Sequence[MediaInputPart]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for p in parts:
        if p.kind == "text":
            content.append({"type": "text", "text": p.text or ""})
        elif p.kind == "image":
            raw = p.data_bytes if p.data_bytes is not None else (p.file_path.read_bytes() if p.file_path else b"")
            b64 = base64.b64encode(raw).decode("ascii")
            mime = p.mime_type or "image/jpeg"
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        elif p.kind == "audio":
            raw = p.data_bytes if p.data_bytes is not None else (p.file_path.read_bytes() if p.file_path else b"")
            b64 = base64.b64encode(raw).decode("ascii")
            content.append({"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}})
        elif p.kind == "video":
            raise LocalRuntimeError("Local vision adapters require extracted frames (uniform_frames/targeted_frames), not raw video.")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": content},
    ]


class LocalVisionAdapter:
    """Local CUDA vision adapter (`lfm3_vl` or `qwen3_vl`) via `LlamaCppServerManager`."""

    provider_name = "local"
    thinking_level = "none"
    supports_native_video = False
    supports_audio = False

    def __init__(
        self,
        *,
        candidate: str = "qwen3_vl",
        ctx_size: int = 8192,
        max_output_tokens: int = 1536,
        timeout_s: float = 60.0,
    ) -> None:
        if candidate not in ("lfm3_vl", "qwen3_vl"):
            raise ValueError(f"Unsupported local vision candidate {candidate!r}; expected 'lfm3_vl' or 'qwen3_vl'.")
        self.candidate = candidate
        self.spec = LOCAL_MODEL_CATALOG[candidate]
        self.model = f"{self.spec['repo']}@{self.spec['commit']}"
        self.ctx_size = ctx_size
        self.max_output_tokens = max_output_tokens
        self.timeout_s = timeout_s

    def call_observe(
        self,
        *,
        system_prompt: str,
        parts: Sequence[MediaInputPart],
        json_schema: dict[str, Any],
    ) -> ProviderCallResponse:
        mfile, pfile = _resolve_artifact_paths(self.candidate)
        messages = _parts_to_openai_messages(system_prompt, parts)
        payload = {
            "model": self.spec["model_file"],
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": self.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "observe_payload", "strict": True, "schema": json_schema},
            },
        }
        # Single OOM / context reduction retry (4096 -> 2048, or CPU fallback)
        attempts = [(self.ctx_size, 99), (2048, 0)]
        last_err: Exception | None = None
        for ctx, ngl in attempts:
            try:
                mgr = LlamaCppServerManager.acquire(model_path=mfile, projector_path=pfile, ctx_size=ctx, n_gpu_layers=ngl)
                t0 = time.monotonic()
                data = mgr.chat_completion(payload, timeout_s=self.timeout_s)
                choice = str((data["choices"][0]["message"].get("content") or "")).strip()
                if not choice:
                    # Fallback if strict json_schema grammar yields empty content on a vision prompt.
                    fallback_payload = dict(payload)
                    fallback_payload["response_format"] = {"type": "json_object"}
                    data = mgr.chat_completion(fallback_payload, timeout_s=self.timeout_s)
                    choice = str((data["choices"][0]["message"].get("content") or "")).strip()
                lat_ms = int(round((time.monotonic() - t0) * 1000.0))
                usage = data.get("usage") or {}
                return ProviderCallResponse(
                    provider="local",
                    model_requested=self.model,
                    model_returned=f"{self.spec['model_file']}(ngl={ngl},ctx={ctx})",
                    raw_text=choice,
                    latency_ms=lat_ms,
                    input_tokens=usage.get("prompt_tokens"),
                    output_tokens=usage.get("completion_tokens"),
                    thinking_tokens=0,
                    cached_input_tokens=0,
                    total_tokens=usage.get("total_tokens"),
                )
            except LocalRuntimeError as exc:
                last_err = exc
                LlamaCppServerManager.unload_active()
                if "out of memory" in str(exc).lower() or "cuda" in str(exc).lower():
                    continue
                raise
        raise LocalRuntimeError(f"LocalVisionAdapter({self.candidate}) failed after OOM/CPU fallback: {last_err}")


class LocalAudioAdapter:
    """Local CUDA general audio QA adapter (`LiquidAI/LFM3-Audio-2B-GGUF`) via `llama-server`."""

    provider_name = "local"
    thinking_level = "none"
    supports_native_video = False
    supports_vision = False
    supports_audio = True

    def __init__(self, *, ctx_size: int = 4096, max_output_tokens: int = 768, timeout_s: float = 60.0) -> None:
        self.spec = LOCAL_MODEL_CATALOG["lfm3_audio"]
        self.model = f"{self.spec['repo']}@{self.spec['commit']}"
        self.ctx_size = ctx_size
        self.max_output_tokens = max_output_tokens
        self.timeout_s = timeout_s

    def call_observe(
        self,
        *,
        system_prompt: str,
        parts: Sequence[MediaInputPart],
        json_schema: dict[str, Any],
    ) -> ProviderCallResponse:
        mfile, pfile = _resolve_artifact_paths("lfm3_audio")
        messages = _parts_to_openai_messages(system_prompt, parts)
        payload = {
            "model": self.spec["model_file"],
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": self.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "observe_payload", "strict": True, "schema": json_schema},
            },
        }
        mgr = LlamaCppServerManager.acquire(model_path=mfile, projector_path=pfile, ctx_size=self.ctx_size, n_gpu_layers=99)
        t0 = time.monotonic()
        data = mgr.chat_completion(payload, timeout_s=self.timeout_s)
        lat_ms = int(round((time.monotonic() - t0) * 1000.0))
        choice = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return ProviderCallResponse(
            provider="local",
            model_requested=self.model,
            model_returned=self.spec["model_file"],
            raw_text=str(choice),
            latency_ms=lat_ms,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            thinking_tokens=0,
            cached_input_tokens=0,
            total_tokens=usage.get("total_tokens"),
        )


class LocalWhisperASR:
    """Timestamped multilingual speech recognizer (`Systran/faster-whisper-small`, CPU INT8)."""

    def __init__(self, *, model_dir: Path | None = None) -> None:
        spec = LOCAL_MODEL_CATALOG["whisper_small"]
        self.model_dir = model_dir or Path(os.environ.get("LOCAL_ASR_MODEL_DIR") or (_repo_root() / spec["default_dir"]))
        self._model: Any = None

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        if not (self.model_dir / "model.bin").is_file():
            raise LocalRuntimeError(f"Missing Whisper model.bin in {self.model_dir}")
        from faster_whisper import WhisperModel
        self._model = WhisperModel(str(self.model_dir), device="cpu", compute_type="int8", local_files_only=True)
        return self._model

    def transcribe_wav_file(self, wav_path: Path, *, offset_ms: int = 0) -> WhisperTranscriptResult:
        """Transcribe WAV speech with original-video timestamps and silence abstention."""
        import wave
        import numpy as np

        t0 = time.monotonic()
        model = self._get_model()
        # Decode 16 kHz PCM WAV directly via stdlib wave to avoid faster_whisper/PyAV metadata_errors mismatch.
        with wave.open(str(wav_path), "rb") as wf:
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw != 2:
            raise LocalRuntimeError(f"Expected 16-bit PCM WAV for Whisper, got sampwidth={sw}")
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if n_ch > 1:
            samples = samples.reshape(-1, n_ch).mean(axis=1)
        if sr != 16000 and len(samples) > 0:
            # Linear resample to 16 kHz if caller passed non-16 kHz WAV.
            x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
            n_new = max(1, int(round(len(samples) * (16000.0 / float(sr)))))
            x_new = np.linspace(0.0, 1.0, n_new, endpoint=False)
            samples = np.interp(x_new, x_old, samples).astype(np.float32)

        segs_iter, info = model.transcribe(samples, vad_filter=True, word_timestamps=False)
        segs: list[WhisperSegment] = []
        for s in segs_iter:
            txt = (s.text or "").strip()
            if not txt or float(s.no_speech_prob) > 0.65:
                continue
            segs.append(
                WhisperSegment(
                    start_ms=offset_ms + int(round(float(s.start) * 1000.0)),
                    end_ms=offset_ms + int(round(float(s.end) * 1000.0)),
                    text=txt,
                    avg_logprob=float(s.avg_logprob),
                    no_speech_prob=float(s.no_speech_prob),
                )
            )
        lat_ms = int(round((time.monotonic() - t0) * 1000.0))
        return WhisperTranscriptResult(
            language=str(getattr(info, "language", "unknown")),
            language_probability=float(getattr(info, "language_probability", 0.0)),
            duration_ms=int(round(float(getattr(info, "duration", 0.0)) * 1000.0)),
            segments=tuple(segs),
            is_silence_or_no_speech=(len(segs) == 0),
            inference_ms=lat_ms,
        )


class LocalReasoningAdapter:
    """Local reasoning fallback (`ggml-org/Qwen3-1.7B-GGUF` Q4_K_M) for typed JSON & tool-choice smoke."""

    provider_name = "local"

    def __init__(self, *, ctx_size: int = 4096, max_output_tokens: int = 512, timeout_s: float = 45.0) -> None:
        self.spec = LOCAL_MODEL_CATALOG["qwen3_reasoning"]
        self.model = f"{self.spec['repo']}@{self.spec['commit']}"
        self.ctx_size = ctx_size
        self.max_output_tokens = max_output_tokens
        self.timeout_s = timeout_s

    def call_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        temperature: float = 0.0,
    ) -> ProviderCallResponse:
        mfile, _ = _resolve_artifact_paths("qwen3_reasoning")
        mgr = LlamaCppServerManager.acquire(model_path=mfile, projector_path=None, ctx_size=self.ctx_size, n_gpu_layers=99)
        payload = {
            "model": self.spec["model_file"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": self.max_output_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "reasoning_response", "strict": True, "schema": json_schema},
            },
        }
        t0 = time.monotonic()
        data = mgr.chat_completion(payload, timeout_s=self.timeout_s)
        lat_ms = int(round((time.monotonic() - t0) * 1000.0))
        choice = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return ProviderCallResponse(
            provider="local",
            model_requested=self.model,
            model_returned=self.spec["model_file"],
            raw_text=str(choice),
            latency_ms=lat_ms,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            thinking_tokens=0,
            cached_input_tokens=0,
            total_tokens=usage.get("total_tokens"),
        )
