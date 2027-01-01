"""SUB-07：可选说话人分离后端。

默认不安装/不下载任何模型。设置 ``SUBTITLE_FLASH_DIARIZE_CMD`` 为本地命令后，
把音频路径作为唯一参数传入，命令在 stdout 输出：
``{"speakers": [{"start": 0.0, "end": 2.5, "speaker": "S1"}, ...]}``。
本模块只做区间映射，不在仓库内捆绑 pyannote 权重。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Iterable


class DiarizationUnavailable(RuntimeError):
    pass


def _command() -> list[str] | None:
    raw = os.environ.get("SUBTITLE_FLASH_DIARIZE_CMD", "").strip()
    if not raw:
        return None
    return shlex.split(raw, posix=False)


def run_backend(audio_path: str | Path, timeout: float = 120.0) -> list[dict]:
    command = _command()
    if not command:
        raise DiarizationUnavailable("未配置 SUBTITLE_FLASH_DIARIZE_CMD")
    completed = subprocess.run(
        [*command, str(audio_path)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise DiarizationUnavailable(f"diarization 命令失败：{completed.stderr.strip()[:300]}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise DiarizationUnavailable(f"diarization 输出不是 JSON：{exc}") from exc
    speakers = payload.get("speakers") if isinstance(payload, dict) else None
    if not isinstance(speakers, list):
        raise DiarizationUnavailable("diarization 输出缺少 speakers 数组")
    cleaned = []
    for item in speakers:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        cleaned.append({"start": start, "end": end, "speaker": str(item.get("speaker") or "")})
    return cleaned


def assign_speakers(segments: Iterable, timeline: list[dict]) -> int:
    """按最大重叠区间给 Segment.speaker 赋值，返回赋值数量。"""
    assigned = 0
    for segment in segments:
        best = ""
        best_overlap = 0.0
        for item in timeline:
            overlap = min(segment.end, item["end"]) - max(segment.start, item["start"])
            if overlap > best_overlap:
                best_overlap = overlap
                best = item["speaker"]
        if best:
            segment.speaker = best
            assigned += 1
    return assigned
