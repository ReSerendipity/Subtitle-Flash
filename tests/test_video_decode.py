"""视频容器解码契约：MP4/MKV → 16 kHz 单声道 PCM。

测试用本机 FFmpeg 现场生成 1.5 秒合成视频（testsrc2 画面 + 正弦音轨），不使用真实素材、
不下载；FFmpeg/ffprobe 缺失时本模块显式 BLOCKED（失败并写明缺什么），不静默跳过。
"""
import os
import shutil
import subprocess
import time

import numpy as np
import pytest
import soundfile as sf

import subtitle_flash.audio as audio
from subtitle_flash.audio import FfmpegMissingError, decode_to_mono_16k, find_ffmpeg, probe
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.jobs import STATUS_DONE, JobRunner


def _require_ffmpeg() -> str:
    ffmpeg = find_ffmpeg()
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.fail(
            "BLOCKED: 本机缺少 FFmpeg/ffprobe，无法生成并解码合成视频；"
            "请安装 FFmpeg 并确保 ffmpeg/ffprobe 在 PATH 中后重跑 tests/test_video_decode.py"
        )
    return ffmpeg


@pytest.fixture(scope="module")
def ffmpeg() -> str:
    return _require_ffmpeg()


def _make_video(directory, ffmpeg: str, name: str, audio_rate: int) -> str:
    path = directory / name
    proc = subprocess.run(
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=duration=1.5:size=320x240:rate=25",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={audio_rate}:duration=1.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "2", "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.fail(f"BLOCKED: FFmpeg 无法生成合成视频 {name}：{proc.stderr.strip()[:500]}")
    assert path.is_file() and path.stat().st_size > 0
    return str(path)


@pytest.fixture(scope="module")
def mp4_path(tmp_path_factory, ffmpeg) -> str:
    return _make_video(tmp_path_factory.mktemp("video-mp4"), ffmpeg, "clip.mp4", 44100)


@pytest.fixture(scope="module")
def mkv_path(tmp_path_factory, ffmpeg) -> str:
    return _make_video(tmp_path_factory.mktemp("video-mkv"), ffmpeg, "clip.mkv", 48000)


def test_mp4_stereo_44k_contract_probe_and_decode(mp4_path):
    info = probe(mp4_path)
    assert 1.4 <= info.duration <= 1.6
    assert info.sample_rate == 44100 and info.channels == 2

    samples, sr = decode_to_mono_16k(mp4_path)
    assert sr == 16000
    assert samples.ndim == 1 and samples.dtype == np.float32
    assert 23000 <= len(samples) <= 25000, "1.5 s @16k 应约 24000 采样"
    assert 0.0 < float(np.max(np.abs(samples))) <= 1.0


def test_mkv_stereo_48k_contract_ignores_video_stream(mkv_path):
    info = probe(mkv_path)
    assert 1.4 <= info.duration <= 1.6
    assert info.sample_rate == 48000 and info.channels == 2

    samples, sr = decode_to_mono_16k(mkv_path)
    assert sr == 16000
    assert samples.ndim == 1  # 立体声已下混，且 -vn 丢弃视频流
    assert 23000 <= len(samples) <= 25000
    assert 0.0 < float(np.max(np.abs(samples))) <= 1.0


def test_intermediate_wav_is_16k_pcm16_mono(tmp_path, mp4_path, monkeypatch):
    extracted = tmp_path / "extracted.wav"

    def fake_mkstemp(*args, **kwargs):
        fd = os.open(str(extracted), os.O_CREAT | os.O_RDWR)
        return fd, str(extracted)

    monkeypatch.setattr(audio.tempfile, "mkstemp", fake_mkstemp)
    monkeypatch.setattr(audio.os, "remove", lambda path: None)
    samples, sr = decode_to_mono_16k(mp4_path)
    assert sr == 16000 and samples.ndim == 1

    info = sf.info(str(extracted))
    assert info.samplerate == 16000
    assert info.channels == 1
    assert info.subtype == "PCM_16"


def test_job_on_mp4_with_fake_engine_reaches_done(mp4_path):
    runner = JobRunner(FakeTranscriber("ok"))
    job = runner.create(mp4_path, language="en", timestamps=True)
    deadline = time.time() + 20
    while time.time() < deadline and job.status != STATUS_DONE:
        time.sleep(0.02)
    assert job.status == STATUS_DONE, job.error
    assert 1.4 <= job.duration <= 1.6
    assert job.words and job.segments


def test_mp4_without_ffmpeg_raises_explicit_ffmpeg_error(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"\x00" * 32)
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    with pytest.raises(FfmpegMissingError) as ei:
        decode_to_mono_16k(str(mp4))
    assert "FFmpeg" in str(ei.value)
    with pytest.raises(FfmpegMissingError):
        probe(str(mp4))
