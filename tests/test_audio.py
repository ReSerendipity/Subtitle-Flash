"""音频导入分支：格式校验、FFmpeg 缺失、空音频、分块。"""
import os
import shutil
import wave

import numpy as np
import pytest

from subtitle_flash.audio import (
    EmptyAudioError,
    FfmpegMissingError,
    UnsupportedFormatError,
    chunk_audio,
    decode_to_mono_16k,
    find_ffmpeg,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZH_WAV = os.path.join(ROOT, "assets", "samples", "zh_16k.wav")


def _write_wav(path: str, frames: int, rate: int = 16000, channels: int = 1) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.zeros(frames, dtype=np.int16).tobytes())


def test_supported_wav_decodes_to_16k_mono():
    samples, sr = decode_to_mono_16k(ZH_WAV)
    assert sr == 16000
    assert samples.ndim == 1 and samples.dtype == np.float32
    assert len(samples) > 0
    assert np.max(np.abs(samples)) <= 1.0 + 1e-6


def test_unsupported_extension_rejected(tmp_path):
    bad = tmp_path / "clip.flac"
    bad.write_bytes(b"not audio")
    with pytest.raises(UnsupportedFormatError):
        decode_to_mono_16k(str(bad))


def test_empty_wav_rejected(tmp_path):
    empty = tmp_path / "empty.wav"
    _write_wav(str(empty), frames=0)
    with pytest.raises(EmptyAudioError):
        decode_to_mono_16k(str(empty))


def test_ffmpeg_missing_raises_clear_error(tmp_path, monkeypatch):
    mp3 = tmp_path / "clip.mp3"
    mp3.write_bytes(b"ID3")
    monkeypatch.setattr(shutil, "which", lambda name: None if name in ("ffmpeg", "ffprobe") else None)
    with pytest.raises(FfmpegMissingError) as ei:
        decode_to_mono_16k(str(mp3))
    assert "FFmpeg" in str(ei.value)


def test_video_without_ffmpeg_errors_not_silent_success(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"\x00" * 16)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(FfmpegMissingError):
        decode_to_mono_16k(str(mp4))


@pytest.mark.skipif(not find_ffmpeg(), reason="本机未安装 FFmpeg")
def test_mp3_uses_local_ffmpeg(tmp_path):
    src = tmp_path / "tone.wav"
    _write_wav(str(src), frames=16000)
    mp3 = tmp_path / "tone.mp3"
    from subtitle_flash.audio import _require_ffmpeg
    import subprocess

    proc = subprocess.run(
        [_require_ffmpeg(), "-y", "-loglevel", "error", "-i", str(src), "-b:a", "64k", str(mp3)],
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="ignore")
    samples, sr = decode_to_mono_16k(str(mp3))
    # MP3 编码器延迟/解码裁剪会带来约几十毫秒的帧数偏移，长度只做量级校验
    assert sr == 16000 and abs(len(samples) - 16000) <= 2400


def test_chunk_audio_offsets_and_lengths():
    sr = 16000
    samples = np.zeros(sr * 75, dtype=np.float32)  # 75s
    chunks = chunk_audio(samples, sr, chunk_seconds=30.0)
    assert [c.index for c in chunks] == [0, 1, 2]
    assert [c.offset for c in chunks] == [0.0, 30.0, 60.0]
    assert [len(c.samples) for c in chunks] == [sr * 30, sr * 30, sr * 15]


def test_chunk_audio_short_input_single_chunk():
    chunks = chunk_audio(np.zeros(1600, dtype=np.float32), 16000, 30.0)
    assert len(chunks) == 1 and chunks[0].offset == 0.0
