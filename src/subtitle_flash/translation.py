"""SUB-08：可插拔翻译后端、术语表与批量替换。

默认只提供确定性的 glossary 后端；不会把原文冒充成机器翻译。
如需本地 NMT/LLM，可通过 ``SUBTITLE_FLASH_TRANSLATE_CMD`` 配置一个本地命令，
服务端以 argv 列表和 stdin/stdout 交换文本，不经过 shell。
"""

from __future__ import annotations

import copy
import os
import shlex
import subprocess
from dataclasses import dataclass
from typing import Iterable, Protocol

from .formats import Segment


class TranslationError(ValueError):
    pass


class TranslationBackend(Protocol):
    name: str

    def translate(self, text: str, target: str) -> str: ...


@dataclass(frozen=True)
class Glossary:
    pairs: dict[str, str]

    @classmethod
    def from_pairs(cls, pairs: Iterable[dict] | dict[str, str] | None) -> "Glossary":
        if not pairs:
            return cls({})
        if isinstance(pairs, dict):
            items = pairs.items()
        else:
            items = (
                (str(item.get("source", "")), str(item.get("target", "")))
                for item in pairs
                if isinstance(item, dict)
            )
        cleaned: dict[str, str] = {}
        for source, target in items:
            source = source.strip()
            target = target.strip()
            if source and target and source != target:
                cleaned[source] = target
        if len(cleaned) > 5000:
            raise TranslationError("术语表最多 5000 条")
        return cls(cleaned)

    def apply(self, text: str) -> str:
        # 长词优先，避免“人工智能”先被“人工”截断。
        for source in sorted(self.pairs, key=len, reverse=True):
            text = text.replace(source, self.pairs[source])
        return text


class GlossaryBackend:
    """只替换术语表的本地后端；未命中的文本保持不变，不伪装成翻译。"""

    name = "glossary"

    def __init__(self, glossary: Glossary | None = None) -> None:
        self.glossary = glossary or Glossary({})

    def translate(self, text: str, target: str) -> str:
        return self.glossary.apply(text)


class CommandBackend:
    """通过本地命令调用 NMT/LLM；命令固定来自环境变量，API 不接收 argv。"""

    name = "command"

    def __init__(self, argv: list[str], timeout: float = 60.0) -> None:
        if not argv:
            raise TranslationError("本地翻译命令为空")
        self.argv = argv
        self.timeout = timeout

    def translate(self, text: str, target: str) -> str:
        try:
            completed = subprocess.run(
                self.argv,
                input=text,
                text=True,
                capture_output=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TranslationError(f"本地翻译命令失败：{type(exc).__name__}") from exc
        if completed.returncode != 0:
            raise TranslationError(f"本地翻译命令退出码 {completed.returncode}")
        output = completed.stdout.strip()
        if not output:
            raise TranslationError("本地翻译命令没有输出")
        return output


def build_backend(name: str, glossary: Glossary | None = None) -> TranslationBackend:
    if name == "glossary":
        return GlossaryBackend(glossary)
    if name == "command":
        raw = os.environ.get("SUBTITLE_FLASH_TRANSLATE_CMD", "").strip()
        if not raw:
            raise TranslationError("未配置 SUBTITLE_FLASH_TRANSLATE_CMD")
        return CommandBackend(shlex.split(raw, posix=False))
    raise TranslationError(f"未知翻译后端：{name}")


def batch_replace(segments: list[Segment], replacements: Iterable[dict] | None) -> list[Segment]:
    """按原文精确替换，不改变时间轴与词级数据。"""
    mapping = Glossary.from_pairs(replacements or [])
    result = copy.deepcopy(segments)
    for segment in result:
        segment.text = mapping.apply(segment.text)
    return result


def translate_segments(
    segments: list[Segment],
    *,
    backend: TranslationBackend,
    target: str,
    glossary: Glossary | None = None,
    replacements: Iterable[dict] | None = None,
) -> list[Segment]:
    if not target.strip():
        raise TranslationError("target 不能为空")
    translated = copy.deepcopy(segments)
    for segment in translated:
        text = backend.translate(segment.text, target)
        if glossary is not None and backend.name != "glossary":
            text = glossary.apply(text)
        segment.text = text.strip() or segment.text
    return batch_replace(translated, replacements)
