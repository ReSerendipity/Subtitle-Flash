"""ForcedAligner 释放回归：调用者侧 del + gc + empty_cache，弱引用必须失效。"""
import gc
import weakref

import numpy as np

from subtitle_flash.engine import ModelCatalog, QwenTranscriber


class _DummyResult:
    def __init__(self):
        self.items = []


class _DummyAligner:
    def align(self, audio, text, language):
        return [_DummyResult()]


def test_align_releases_last_reference(monkeypatch):
    engine = QwenTranscriber(ModelCatalog())
    refs = {}

    def fake_load():
        obj = _DummyAligner()
        refs["weak"] = weakref.ref(obj)
        return obj

    monkeypatch.setattr(engine, "_load_aligner", fake_load)
    words = engine.align(np.zeros(1600, dtype=np.float32), "测试", "Chinese")
    assert words == []
    assert refs["weak"]() is None, "align() 返回后 ForcedAligner 仍被引用，未释放"


def test_align_releases_even_when_alignment_raises(monkeypatch):
    engine = QwenTranscriber(ModelCatalog())
    refs = {}

    class _Boom(_DummyAligner):
        def align(self, audio, text, language):
            raise RuntimeError("alignment boom")

    def fake_load():
        obj = _Boom()
        refs["weak"] = weakref.ref(obj)
        return obj

    monkeypatch.setattr(engine, "_load_aligner", fake_load)
    try:
        engine.align(np.zeros(1600, dtype=np.float32), "测试", "Chinese")
    except RuntimeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("应对齐异常向上抛出")
    gc.collect()
    assert refs["weak"]() is None, "异常路径同样必须释放对齐器"


def test_free_vram_is_idempotent_without_cuda():
    # 无 CUDA 环境下不得抛错
    QwenTranscriber._free_vram()
    QwenTranscriber._free_vram()
