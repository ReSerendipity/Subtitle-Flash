"""Download only the two authorized Qwen weights via huggingface_hub and verify SHA256.

Usage:
    python scripts/download_models.py [--endpoint https://huggingface.co] [--models-dir DIR]

Weights are never committed to git. This script downloads exactly:
  - Qwen/Qwen3-ASR-0.6B
  - Qwen/Qwen3-ForcedAligner-0.6B

安装版：`--models-dir "%LOCALAPPDATA%\\Subtitle-Flash\\models"`（或提前设置
`SUBTITLE_FLASH_MODELS_DIR`），确保权重落到桌面壳读取的目录。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default=os.environ.get("HF_ENDPOINT", "https://huggingface.co"))
    parser.add_argument(
        "--models-dir",
        default=os.environ.get("SUBTITLE_FLASH_MODELS_DIR", ""),
        help="权重的父目录（安装版用 %%LOCALAPPDATA%%\\Subtitle-Flash\\models）",
    )
    args = parser.parse_args()

    if args.models_dir:
        os.environ["SUBTITLE_FLASH_MODELS_DIR"] = args.models_dir

    from huggingface_hub import snapshot_download

    from subtitle_flash.engine import ModelCatalog  # noqa: E402 - 依赖上面的环境变量

    catalog = ModelCatalog()
    ok = True
    for key in ("asr", "aligner"):
        rec = catalog.models[key]
        local = catalog.local_path(key)
        print(f"== {rec.name} -> {local} (endpoint={args.endpoint})")
        snapshot_download(repo_id=rec.repo_id, local_dir=local, endpoint=args.endpoint)
        weight = os.path.join(local, rec.weight_file)
        size = os.path.getsize(weight) if os.path.exists(weight) else -1
        digest = sha256_of(weight) if size > 0 else ""
        match_size = size == rec.weight_bytes
        match_hash = digest.lower() == rec.weight_sha256.lower()
        print(f"   bytes={size} (expected {rec.weight_bytes}) match={match_size}")
        print(f"   sha256={digest} match={match_hash}")
        ok = ok and match_size and match_hash
    print("RESULT:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
