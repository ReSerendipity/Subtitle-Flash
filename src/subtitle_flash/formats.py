"""Subtitle data model and SRT/VTT/TXT/JSON export.

Code in this file is Apache-2.0; it does not contain or re-license any model weights.
"""
from __future__ import annotations

import json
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

    def to_dict(self, include_words: bool = True) -> dict:
        d = {
            "id": self.id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
        }
        if include_words:
            d["words"] = [w.to_dict() for w in self.words]
        return d


def _sanitize_time(value: float, floor: float = 0.0) -> float:
    """Clamp negative timestamps and NaN to the floor."""
    if value != value:  # NaN
        return floor
    return max(float(value), floor)


def clamp_segments(segments: List[Segment]) -> List[Segment]:
    """Ensure start <= end and times are non-negative; drop empty text."""
    out: List[Segment] = []
    for seg in segments:
        text = (seg.text or "").strip()
        if not text:
            continue
        start = _sanitize_time(seg.start)
        end = _sanitize_time(seg.end, floor=start + 0.05)
        if end < start:
            end = start + 0.05
        out.append(Segment(id=len(out) + 1, start=start, end=end, text=text, words=seg.words))
    return out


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
    return clamp_segments(segments)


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


def to_srt(segments: List[Segment]) -> str:
    segs = clamp_segments(segments)
    blocks = []
    for i, seg in enumerate(segs, start=1):
        text = seg.text.replace("\r", " ").replace("\n", " ")
        blocks.append(f"{i}\n{srt_timestamp(seg.start)} --> {srt_timestamp(seg.end)}\n{text}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def to_vtt(segments: List[Segment]) -> str:
    segs = clamp_segments(segments)
    blocks = ["WEBVTT", ""]
    for seg in segs:
        text = seg.text.replace("\r", " ").replace("\n", " ")
        blocks.append(f"{vtt_timestamp(seg.start)} --> {vtt_timestamp(seg.end)}\n{text}")
    return "\n\n".join(blocks) + "\n"


def to_txt(segments: List[Segment]) -> str:
    segs = clamp_segments(segments)
    return "\n".join(seg.text for seg in segs) + ("\n" if segs else "")


def to_json(
    segments: List[Segment],
    source: str = "",
    language: str = "",
    engine: str = "",
    extra: Optional[dict] = None,
) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "language": language,
        "engine": engine,
        "segment_count": len(segments),
        "segments": [seg.to_dict(include_words=True) for seg in segments],
    }
    if extra:
        payload.update(extra)
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


SRT_TIME_LINE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2,}):(\d{2}):(\d{2}),(\d{3})$"
)
