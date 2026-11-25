"""真实模型实测：中文/英文各一次转写 + ForcedAligner 时间戳，记录指标。

用法：SUBTITLE_FLASH_REAL=1 .venv/Scripts/python.exe scripts/real_test.py
输出：results/real_test.json（不进 git）

计时口径（互相独立）：
- load_seconds     ：仅 engine.ensure_asr()（首次含 CUDA/cuDNN 初始化）
- warmup_seconds   ：已加载模型上的一次短音频前向（不含加载）
- infer_seconds    ：整段音频转写（不含加载与对齐）
- align_seconds    ：仅 ForcedAligner 加载 + 对齐（含对齐器加载，不含 ASR）
"""
from __future__ import annotations

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from subtitle_flash.audio import decode_to_mono_16k, probe  # noqa: E402
from subtitle_flash.engine import ModelCatalog, build_engine  # noqa: E402
from subtitle_flash.formats import group_words_into_segments, to_srt  # noqa: E402

CASES = [
    ("zh", "Chinese", os.path.join(ROOT, "assets", "samples", "zh_16k.wav")),
    ("en", "English", os.path.join(ROOT, "assets", "samples", "en_16k.wav")),
]


def main() -> int:
    catalog = ModelCatalog()
    if not catalog.ready():
        print("NOT_READY: 权重缺失")
        return 2

    import torch

    engine = build_engine(catalog)
    results = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "device": torch.cuda.get_device_name(0),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "dtype": "bfloat16",
        "backend": "transformers (qwen-asr 官方包)",
        "cases": [],
    }

    for key, language, path in CASES:
        info = probe(path)
        samples, sr = decode_to_mono_16k(path)

        # 1) 纯加载（首次调用触发懒加载）
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        t0 = time.time()
        engine.ensure_asr()
        load_seconds = round(time.time() - t0, 3)
        mem_after_load_gb = round(torch.cuda.max_memory_allocated() / 1e9, 3)

        # 2) warm-up：已加载模型上的短前向
        t0 = time.time()
        engine.transcribe_chunk(samples[: sr * 5], language)
        warmup_seconds = round(time.time() - t0, 3)

        # 3) 整段推理
        torch.cuda.reset_peak_memory_stats()
        t0 = time.time()
        text, detected = engine.transcribe_chunk(samples, language)
        infer_seconds = round(time.time() - t0, 3)
        mem_after_infer_gb = round(torch.cuda.max_memory_allocated() / 1e9, 3)

        # 4) 仅对齐（含 ForcedAligner 加载；align 内部会在返回前释放）
        t0 = time.time()
        words = engine.align(samples, text, detected or language)
        align_seconds = round(time.time() - t0, 3)
        mem_after_align_gb = round(torch.cuda.max_memory_allocated() / 1e9, 3)

        segs = group_words_into_segments(words, detected or language)
        srt = to_srt(segs)
        results["cases"].append(
            {
                "case": key,
                "audio": os.path.basename(path),
                "duration_seconds": round(info.duration, 3),
                "language_requested": language,
                "language_detected": detected,
                "text": text,
                "word_count": len(words),
                "segment_count": len(segs),
                "first_ts": words[0].start if words else None,
                "last_ts": words[-1].end if words else None,
                "load_seconds": load_seconds,
                "warmup_seconds": warmup_seconds,
                "infer_seconds": infer_seconds,
                "align_seconds": align_seconds,
                "peak_vram_gb_after_load": mem_after_load_gb,
                "peak_vram_gb_after_infer": mem_after_infer_gb,
                "peak_vram_gb_after_align": mem_after_align_gb,
                "srt": srt,
            }
        )
        print(f"[{key}] dur={info.duration:.2f}s load={load_seconds} warmup={warmup_seconds} "
              f"infer={infer_seconds} align={align_seconds} "
              f"peak(load/infer/align)={mem_after_load_gb}/{mem_after_infer_gb}/{mem_after_align_gb}GB")
        print(f"[{key}] text={text}")
        print(f"[{key}] ts {words[0].start if words else None}..{words[-1].end if words else None}")

    out_dir = os.path.join(ROOT, "results")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "real_test.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print("WROTE", out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
