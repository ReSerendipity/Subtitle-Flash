"""Audio import: WAV/MP3/MP4 via local FFmpeg, 16 kHz mono PCM, chunking.

Raises explicit errors for missing FFmpeg and unsupported formats.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

SAMPLE_RATE = 16000
SUPPORTED_EXTENSIONS = {".wav", ".mp3", ".mp4", ".m4a", ".mkv", ".mov", ".webm"}
VIDEO_AUDIO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm"}
FFMPEG_REQUIRED_EXTENSIONS = SUPPORTED_EXTENSIONS - {".wav"}


class AudioError(Exception):
    """Base class for audio import failures."""


class UnsupportedFormatError(AudioError):
    pass


class FfmpegMissingError(AudioError):
    pass


class EmptyAudioError(AudioError):
    pass


@dataclass
class AudioInfo:
    duration: float
    sample_rate: int
    channels: int


@dataclass
class AudioChunk:
    index: int
    offset: float
    samples: np.ndarray


def find_ffmpeg() -> Optional[str]:
    """FFmpeg 解析链：`SUBTITLE_FLASH_FFMPEG`（完整路径）→
    `SUBTITLE_FLASH_FFMPEG_DIR`（安装包内 `runtime\\ffmpeg\\bin`）→ PATH。"""
    explicit = os.environ.get("SUBTITLE_FLASH_FFMPEG")
    if explicit and os.path.isfile(explicit):
        return explicit
    ffmpeg_dir = os.environ.get("SUBTITLE_FLASH_FFMPEG_DIR")
    if ffmpeg_dir:
        name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        candidate = os.path.join(ffmpeg_dir, name)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("ffmpeg")


def find_ffprobe() -> Optional[str]:
    """ffprobe 与 ffmpeg 同目录（安装包内二者一起分发）。"""
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
        candidate = os.path.join(os.path.dirname(os.path.abspath(ffmpeg)), name)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("ffprobe")


def _require_ffmpeg() -> str:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise FfmpegMissingError(
            "未找到本地 FFmpeg。请安装 FFmpeg 并确保 ffmpeg/ffprobe 在 PATH 中后重试。"
        )
    return ffmpeg


def probe(path: str) -> AudioInfo:
    """Return duration/sample rate/channels. Uses ffprobe when available."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(f"不支持的格式：{ext or '(无扩展名)'}")
    ffprobe = find_ffprobe() or (os.path.dirname(_require_ffmpeg()) + "/ffprobe")
    if ffprobe and os.path.exists(ffprobe):
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-show_entries",
                "stream=sample_rate,channels",
                "-of",
                "default=noprint_wrappers=1:nokey=0",
                path,
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise AudioError(f"无法解析音频：{proc.stderr.strip() or 'ffprobe 返回非零退出码'}")
        fields = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                fields[k.strip()] = v.strip()
        try:
            duration = float(fields.get("duration", "0") or 0)
        except ValueError:
            duration = 0.0
        return AudioInfo(
            duration=duration,
            sample_rate=int(fields.get("sample_rate", SAMPLE_RATE) or SAMPLE_RATE),
            channels=int(fields.get("channels", 1) or 1),
        )
    # Fallback for WAV without ffprobe: parse with soundfile.
    import soundfile as sf

    info = sf.info(path)
    return AudioInfo(duration=info.duration, sample_rate=info.samplerate, channels=info.channels)


def decode_to_mono_16k(path: str) -> Tuple[np.ndarray, int]:
    """Decode any supported input to mono int16-scale float32 at 16 kHz."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(f"不支持的格式：{ext or '(无扩展名)'}")

    if ext == ".wav":
        import soundfile as sf

        data, sr = sf.read(path, dtype="float32", always_2d=True)
        if data.shape[1] > 1:
            data = data.mean(axis=1)
        else:
            data = data[:, 0]
        if sr != SAMPLE_RATE:
            data = _resample_linear(data, sr, SAMPLE_RATE)
            sr = SAMPLE_RATE
    else:
        ffmpeg = _require_ffmpeg()
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="subtitle_flash_")
        os.close(tmp_fd)
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-i",
                    path,
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    str(SAMPLE_RATE),
                    "-c:a",
                    "pcm_s16le",
                    tmp_path,
                ],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                raise AudioError(f"FFmpeg 解码失败：{proc.stderr.strip()[:500]}")
            import soundfile as sf

            data, sr = sf.read(tmp_path, dtype="float32", always_2d=True)
            data = data[:, 0] if data.shape[1] > 0 else data.mean(axis=1)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if data.size == 0:
        raise EmptyAudioError("音频为空或长度为 0 秒")
    return np.ascontiguousarray(data, dtype=np.float32), SAMPLE_RATE


def _resample_linear(data: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Small dependency-free linear resampler ( adequate for test/sample audio)."""
    if src_sr == dst_sr:
        return data
    ratio = dst_sr / src_sr
    n_out = int(len(data) * ratio)
    x_old = np.linspace(0.0, 1.0, num=len(data), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, data).astype(np.float32)


def chunk_audio(samples: np.ndarray, sr: int, chunk_seconds: float = 30.0) -> List[AudioChunk]:
    """Split mono samples into fixed-length chunks with offsets."""
    chunk_len = int(chunk_seconds * sr)
    if chunk_len <= 0:
        return []
    chunks: List[AudioChunk] = []
    total = len(samples)
    start = 0
    idx = 0
    while start < total:
        end = min(start + chunk_len, total)
        chunks.append(
            AudioChunk(
                index=idx,
                offset=start / float(sr),
                samples=samples[start:end],
            )
        )
        start = end
        idx += 1
    return chunks
