import os
import sys
import wave

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _wav_path(name: str) -> str:
    return os.path.join(ROOT, "assets", "samples", name)


@pytest.fixture(scope="session")
def long_wav(tmp_path_factory) -> str:
    """95 秒合成长音频：440/660 Hz 低幅正弦，每 10 秒尾段静音；非敏感素材，不入库。"""
    path = tmp_path_factory.mktemp("audio-fixtures") / "long_95s.wav"
    sr = 16000
    seconds = 95.0
    t = np.arange(int(seconds * sr)) / sr
    tone = 0.18 * np.sin(2 * np.pi * 440 * t) + 0.05 * np.sin(2 * np.pi * 660 * t)
    envelope = np.ones_like(t)
    for start in range(0, int(seconds), 10):
        lo = start * sr
        hi = min(lo + int(0.5 * sr), envelope.size)
        envelope[lo:hi] = 0.0
    pcm = np.clip(tone * envelope, -1.0, 1.0)
    frames = (pcm * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(frames.tobytes())
    return str(path)
