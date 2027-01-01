"""Subtitle data model and consistent SRT/VTT/ASS/TXT/JSON export.

Code in this file is Apache-2.0; it does not contain or re-license any model weights.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import List, Optional

SCHEMA_VERSION = 1

# Punctuation that naturally ends a subtitle segment.
_ZH_END = "。！？；…"
_EN_END = ".!?;"
# Hard limits used when grouping word-level timestamps into segments.
MAX_SEGMENT_SECONDS = 4.0
MAX_SEGMENT_CHARS_ZH = 30
MAX_SEGMENT_CHARS_EN = 60


class SubtitleContractError(ValueError):
    """字幕数据不符合共享契约，或导出结果无法无损解析回来。"""


@dataclass
class Word:
    text: str
    start: float
    end: float

    def to_dict(self) -> dict:
        return {"text": self.text, "start": round(self.start, 3), "end": round(self.end, 3)}


@dataclass
class Segment:
    id: int
    start: float
    end: float
    text: str
    words: List[Word] = field(default_factory=list)
    speaker: str = ""
    translation: str = ""

    def to_dict(self, include_words: bool = True) -> dict:
        d = {
            "id": self.id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "speaker": self.speaker,
            "translation": self.translation,
        }
        if include_words:
            d["words"] = [w.to_dict() for w in self.words]
        return d


def _sanitize_time(value: float, floor: float = 0.0) -> float:
    """Clamp negative/non-finite timestamps to the floor."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return floor
    if not math.isfinite(number):
        return floor
    return max(number, floor)


def normalize_segments(segments: List[Segment]) -> List[Segment]:
    """按时间稳定排序、夹紧时间、丢弃空文本并连续重编号。

    输入列表不会被修改；词级数据原样保留。所有文本导出共用这一规范化入口。
    """
    prepared = []
    for index, seg in enumerate(segments):
        text = (seg.text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            continue
        start = _sanitize_time(seg.start)
        end = max(_sanitize_time(seg.end, floor=start + 0.05), start + 0.05)
        prepared.append((start, end, index, text, seg.words, seg.speaker, seg.translation))
    prepared.sort(key=lambda item: (item[0], item[1], item[2]))
    return [
        Segment(
            id=index, start=start, end=end, text=text,
            words=list(words), speaker=speaker, translation=translation,
        )
        for index, (start, end, _original_index, text, words, speaker, translation) in enumerate(prepared, start=1)
    ]


def clamp_segments(segments: List[Segment]) -> List[Segment]:
    """Backward-compatible name for the shared normalizer."""
    return normalize_segments(segments)


def validate_subtitle_contract(
    segments: List[Segment], expected_count: Optional[int] = None
) -> List[Segment]:
    """校验原始字幕并返回可导出的规范副本。

    负时间、非有限时间、逆序时间与空文本是数据错误，不能在导出时静默修复；
    乱序则由 ``normalize_segments`` 稳定排序。允许空字幕集，以便空识别结果正常导出。
    """
    if not isinstance(segments, list):
        raise SubtitleContractError("segments 必须是列表")
    if expected_count is not None and len(segments) != expected_count:
        raise SubtitleContractError(f"段落数不符：期望 {expected_count}，实际 {len(segments)}")
    for index, seg in enumerate(segments, start=1):
        text = (seg.text or "").strip()
        if not text:
            raise SubtitleContractError(f"第 {index} 段文本为空")
        try:
            start = float(seg.start)
            end = float(seg.end)
        except (TypeError, ValueError) as exc:
            raise SubtitleContractError(f"第 {index} 段时间必须是数字") from exc
        if not math.isfinite(start) or not math.isfinite(end):
            raise SubtitleContractError(f"第 {index} 段时间必须是有限数值")
        if start < 0 or end < 0:
            raise SubtitleContractError(f"第 {index} 段时间不能为负数")
        if end < start:
            raise SubtitleContractError(f"第 {index} 段结束时间早于开始时间")
    normalized = normalize_segments(segments)
    for previous, current in zip(normalized, normalized[1:]):
        if current.start < previous.start:
            raise SubtitleContractError("规范段落的开始时间顺序错误")
    return normalized


def group_words_into_segments(words: List[Word], language: str = "") -> List[Segment]:
    """Group character/word-level timestamps into subtitle-sized segments."""
    if not words:
        return []
    is_zh = language.lower() in ("chinese", "zh", "cantonese", "yue") or any(
        "\u4e00" <= ch <= "\u9fff" for w in words for ch in w.text
    )
    max_chars = MAX_SEGMENT_CHARS_ZH if is_zh else MAX_SEGMENT_CHARS_EN
    end_punct = _ZH_END if is_zh else _EN_END

    segments: List[Segment] = []
    cur: List[Word] = []

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        text = "".join(w.text for w in cur) if is_zh else " ".join(w.text.strip() for w in cur).strip()
        if text:
            segments.append(
                Segment(
                    id=len(segments) + 1,
                    start=cur[0].start,
                    end=cur[-1].end,
                    text=text,
                    words=list(cur),
                )
            )
        cur = []

    for w in words:
        cur.append(w)
        last = w.text.strip()
        char_len = len("".join(x.text for x in cur)) if is_zh else sum(len(x.text) for x in cur)
        duration = cur[-1].end - cur[0].start
        if last and last[-1] in end_punct:
            flush()
        elif char_len >= max_chars or duration >= MAX_SEGMENT_SECONDS:
            flush()
    flush()
    return normalize_segments(segments)


def srt_timestamp(seconds: float) -> str:
    """HH:MM:SS,mmm"""
    total_ms = int(round(_sanitize_time(seconds) * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def vtt_timestamp(seconds: float) -> str:
    """HH:MM:SS.mmm"""
    total_ms = int(round(_sanitize_time(seconds) * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def ass_timestamp(seconds: float) -> str:
    """ASS H:MM:SS.cc（厘秒精度）。"""
    total_cs = int(round(_sanitize_time(seconds) * 100))
    h, rem = divmod(total_cs, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def to_srt(segments: List[Segment]) -> str:
    segs = normalize_segments(segments)
    blocks = []
    for i, seg in enumerate(segs, start=1):
        blocks.append(f"{i}\n{srt_timestamp(seg.start)} --> {srt_timestamp(seg.end)}\n{_speaker_prefix(seg)}{seg.text}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _speaker_prefix(seg: Segment) -> str:
    return f"[{seg.speaker}] " if seg.speaker else ""


BILINGUAL_TEMPLATES = {"stacked", "inline", "translation-only"}


def to_bilingual_srt(segments: List[Segment], template: str = "stacked") -> str:
    """SUB-07：双语/说话人字幕样式模板；未知模板回退 stacked。"""
    if template not in BILINGUAL_TEMPLATES:
        template = "stacked"
    segs = normalize_segments(segments)
    blocks = []
    for i, seg in enumerate(segs, start=1):
        prefix = _speaker_prefix(seg)
        if template == "translation-only":
            body = seg.translation or seg.text
        elif template == "inline":
            body = f"{seg.text} / {seg.translation}" if seg.translation else seg.text
        else:
            body = f"{seg.text}\n{seg.translation}" if seg.translation else seg.text
        blocks.append(f"{i}\n{srt_timestamp(seg.start)} --> {srt_timestamp(seg.end)}\n{prefix}{body}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def to_vtt(segments: List[Segment]) -> str:
    segs = normalize_segments(segments)
    blocks = []
    for seg in segs:
        blocks.append(f"{vtt_timestamp(seg.start)} --> {vtt_timestamp(seg.end)}\n{_speaker_prefix(seg)}{seg.text}")
    return "WEBVTT\n\n" + "\n\n".join(blocks) + ("\n" if blocks else "")


def _ass_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\n", "\\N")
    )


def to_ass(segments: List[Segment]) -> str:
    """渲染最小 ASS；文本换行、反斜杠和花括号均按字面量安全转义。"""
    segs = normalize_segments(segments)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for seg in segs:
        lines.append(
            "Dialogue: 0,"
            f"{ass_timestamp(seg.start)},{ass_timestamp(seg.end)},Default,"
            f"{_ass_escape(seg.speaker)},0,0,0,,"
            f"{_ass_escape(seg.text)}"
        )
    return "\n".join(lines) + "\n"


def to_txt(segments: List[Segment]) -> str:
    segs = normalize_segments(segments)
    return "\n".join(seg.text for seg in segs) + ("\n" if segs else "")


def to_json(
    segments: List[Segment],
    source: str = "",
    language: str = "",
    engine: str = "",
    extra: Optional[dict] = None,
) -> str:
    segs = normalize_segments(segments)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "language": language,
        "engine": engine,
        "segment_count": len(segs),
        "segments": [seg.to_dict(include_words=True) for seg in segs],
    }
    if extra:
        payload.update(extra)
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


SRT_TIME_LINE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2,}):(\d{2}):(\d{2}),(\d{3})$"
)
_ASS_ESCAPE = re.compile(r"\\([\\{}Nn])")


def _parse_clock(value: str, separator: str) -> float:
    pattern = r"^(\d{1,3}):([0-5]\d):([0-5]\d)" + re.escape(separator) + r"(\d{1,3})$"
    match = re.fullmatch(pattern, value.strip())
    if not match:
        raise SubtitleContractError(f"时间码格式错误：{value}")
    hours, minutes, seconds, fraction = match.groups()
    millis = int(fraction.ljust(3, "0"))
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + millis / 1000


def _parsed_segments(entries: list[tuple[float, float, str]]) -> List[Segment]:
    return [
        Segment(id=index, start=start, end=end, text=text)
        for index, (start, end, text) in enumerate(entries, start=1)
    ]


def parse_srt(text: str) -> List[Segment]:
    """解析最小 SRT（序号、时间行、可含换行的文本）。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    entries: list[tuple[float, float, str]] = []
    for block in re.split(r"\n[ \t]*\n", normalized):
        lines = block.splitlines()
        time_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if time_index is None:
            raise SubtitleContractError("SRT 分块缺少时间行")
        match = SRT_TIME_LINE.fullmatch(lines[time_index].strip())
        if not match:
            raise SubtitleContractError(f"SRT 时间行格式错误：{lines[time_index]}")
        values = [int(part) for part in match.groups()]
        start = values[0] * 3600 + values[1] * 60 + values[2] + values[3] / 1000
        end = values[4] * 3600 + values[5] * 60 + values[6] + values[7] / 1000
        cue_text = "\n".join(lines[time_index + 1 :]).strip()
        entries.append((start, end, cue_text))
    return _parsed_segments(entries)


def parse_vtt(text: str) -> List[Segment]:
    """解析最小 WebVTT，支持可选 cue id、NOTE/STYLE/REGION 块。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise SubtitleContractError("VTT 缺少 WEBVTT 头")
    lines = normalized.splitlines()
    if not lines[0].startswith("WEBVTT"):
        raise SubtitleContractError("VTT 缺少 WEBVTT 头")
    entries: list[tuple[float, float, str]] = []
    for block in re.split(r"\n[ \t]*\n", "\n".join(lines[1:])):
        block_lines = block.splitlines()
        while block_lines and not block_lines[0].strip():
            block_lines.pop(0)
        if not block_lines:
            continue
        if block_lines[0].split()[0].upper() in ("NOTE", "STYLE", "REGION"):
            continue
        time_index = next((i for i, line in enumerate(block_lines) if "-->" in line), None)
        if time_index is None:
            raise SubtitleContractError("VTT 分块缺少时间行")
        timing = block_lines[time_index].strip().split()
        if len(timing) < 3 or timing[1] != "-->":
            raise SubtitleContractError(f"VTT 时间行格式错误：{block_lines[time_index]}")
        start = _parse_clock(timing[0], ".")
        end = _parse_clock(timing[2], ".")
        cue_text = "\n".join(block_lines[time_index + 1 :]).strip()
        entries.append((start, end, cue_text))
    return _parsed_segments(entries)


def _ass_unescape(text: str) -> str:
    return _ASS_ESCAPE.sub(
        lambda match: "\n" if match.group(1).lower() == "n" else match.group(1), text
    )


def parse_ass(text: str) -> List[Segment]:
    """解析最小 ASS Dialogue 事件，按文件顺序返回段落。"""
    fields: list[str] | None = None
    in_events = False
    entries: list[tuple[float, float, str]] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_events = line.lower() == "[events]"
            continue
        if not in_events or not line:
            continue
        if line.lower().startswith("format:"):
            fields = [part.strip().lower() for part in line.split(":", 1)[1].split(",")]
            continue
        if not line.lower().startswith("dialogue:"):
            continue
        names = fields or ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
        values = line.split(":", 1)[1].split(",", len(names) - 1)
        if len(values) != len(names):
            raise SubtitleContractError("ASS Dialogue 字段数不足")
        event = dict(zip(names, values))
        if not {"start", "end", "text"}.issubset(event):
            raise SubtitleContractError("ASS Events Format 必须包含 Start/End/Text")
        entries.append(
            (
                _parse_clock(event["start"], "."),
                _parse_clock(event["end"], "."),
                _ass_unescape(event["text"]),
            )
        )
    return _parsed_segments(entries)


def _expected_time_ms(seconds: float, fmt: str) -> int:
    # ASS 本身只有厘秒；比较时先按目标格式量化，再统一到毫秒，避免误报精度差。
    return int(round(seconds * 100)) * 10 if fmt == "ass" else int(round(seconds * 1000))


def validate_export_consistency(
    segments: List[Segment], formats: tuple[str, ...] = ("srt", "vtt", "ass")
) -> None:
    """渲染并解析回字幕，核对段落数、顺序、文本和目标精度下的起止时间。"""
    canonical = validate_subtitle_contract(segments)
    for index, seg in enumerate(canonical, start=1):
        if re.search(r"\n[ \t]*\n", seg.text):
            raise SubtitleContractError(f"第 {index} 段文本包含内部空行，无法保证定时字幕无损往返")
    renderers = {"srt": (to_srt, parse_srt), "vtt": (to_vtt, parse_vtt), "ass": (to_ass, parse_ass)}
    for fmt in formats:
        if fmt not in renderers:
            raise SubtitleContractError(f"不支持一致性校验的格式：{fmt}")
        render, parse = renderers[fmt]
        try:
            parsed = parse(render(canonical))
        except SubtitleContractError:
            raise
        except Exception as exc:  # noqa: BLE001 - convert parser failures to one contract type
            raise SubtitleContractError(f"{fmt.upper()} 导出结果解析失败：{exc}") from exc
        validate_subtitle_contract(parsed, expected_count=len(canonical))
        if [seg.id for seg in parsed] != [seg.id for seg in canonical]:
            raise SubtitleContractError(f"{fmt.upper()} 导出后段落顺序或编号不一致")
        for index, (expected, actual) in enumerate(zip(canonical, parsed), start=1):
            if actual.text != expected.text:
                raise SubtitleContractError(f"{fmt.upper()} 第 {index} 段文本不一致")
            for label, expected_time, actual_time in (
                ("start", expected.start, actual.start),
                ("end", expected.end, actual.end),
            ):
                if _expected_time_ms(actual_time, fmt) != _expected_time_ms(expected_time, fmt):
                    raise SubtitleContractError(
                        f"{fmt.upper()} 第 {index} 段 {label} 不一致："
                        f"期望 {expected_time:.3f}s，实际 {actual_time:.3f}s"
                    )
