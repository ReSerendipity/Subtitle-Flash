"""格式与边界测试：SRT 时间码、VTT、TXT、JSON schema、空输入。"""
import json
import re

import pytest

from subtitle_flash.formats import (
    SRT_TIME_LINE,
    Segment,
    SubtitleContractError,
    Word,
    ass_timestamp,
    group_words_into_segments,
    normalize_segments,
    parse_ass,
    parse_srt,
    parse_vtt,
    to_ass,
    to_json,
    to_srt,
    to_txt,
    to_vtt,
    validate_export_consistency,
    validate_subtitle_contract,
)


def _words(n: int, lang_zh: bool = True) -> list:
    if lang_zh:
        chars = "大家好欢迎使用字幕精简版今天天气不错"
    else:
        chars = "hello world this is a test of subtitles"
    step = 0.2
    return [Word(text=c, start=round(i * step, 3), end=round((i + 1) * step, 3)) for i, c in enumerate(chars)]


def test_srt_timecode_format_and_ordering():
    segs = group_words_into_segments(_words(10), "Chinese")
    body = to_srt(segs)
    lines = [ln for ln in body.splitlines() if "-->" in ln]
    assert len(lines) == len(segs) >= 1
    parsed = []
    for ln in lines:
        m = SRT_TIME_LINE.match(ln.strip())
        assert m, f"SRT 时间码格式错误: {ln!r}"
        sh, sm, ss, sms, eh, em, es, ems = (int(x) for x in m.groups())
        start = sh * 3600 + sm * 60 + ss + sms / 1000
        end = eh * 3600 + em * 60 + es + ems / 1000
        assert 0 <= start < end, "起始必须小于结束"
        parsed.append((start, end))
    for (s1, e1), (s2, e2) in zip(parsed, parsed[1:]):
        assert s2 >= e1, "相邻字幕时间段不得重叠"


def test_srt_uses_comma_milliseconds_not_dot():
    segs = [Segment(id=1, start=1.5, end=2.25, text="你好")]
    body = to_srt(segs)
    assert "00:00:01,500 --> 00:00:02,250" in body
    assert "." not in body.split("-->")[0]


def test_clamp_negative_and_empty_segments():
    from subtitle_flash.formats import clamp_segments

    segs = [
        Segment(id=1, start=-1.0, end=-0.5, text="负数"),
        Segment(id=2, start=5.0, end=4.0, text="逆序"),
        Segment(id=3, start=0.0, end=1.0, text="   "),  # 空白文本应被丢弃
    ]
    clamped = clamp_segments(segs)
    assert [c.text for c in clamped] == ["负数", "逆序"]
    assert clamped[0].start >= 0 and clamped[0].end > clamped[0].start
    assert clamped[1].end > clamped[1].start
    assert [c.id for c in clamped] == [1, 2]  # 重新编号且连续


def test_vtt_header_and_dot_milliseconds():
    body = to_vtt([Segment(id=1, start=0.0, end=1.2, text="你好")])
    assert body.startswith("WEBVTT")
    assert "00:00:00.000 --> 00:00:01.200" in body


def test_txt_is_plain_text_lines():
    segs = group_words_into_segments(_words(8), "English")
    body = to_txt(segs)
    assert "\n" in body
    assert "-->" not in body and "WEBVTT" not in body


def test_json_schema_shape():
    segs = group_words_into_segments(_words(6), "Chinese")
    payload = json.loads(to_json(segs, source="a.wav", language="Chinese", engine="Qwen3-ASR-0.6B"))
    assert payload["schema_version"] == 1
    assert payload["source"] == "a.wav"
    assert payload["language"] == "Chinese"
    assert payload["segment_count"] == len(payload["segments"]) == len(segs)
    for seg in payload["segments"]:
        assert set(["id", "start", "end", "text", "words"]).issubset(seg.keys())
        assert seg["start"] <= seg["end"]


def test_empty_input_produces_valid_empty_outputs():
    assert to_srt([]) == ""
    assert to_txt([]) == ""
    assert to_vtt([]).startswith("WEBVTT")
    payload = json.loads(to_json([]))
    assert payload["segments"] == [] and payload["segment_count"] == 0


def test_ass_header_centisecond_timecode_and_safe_text_escaping():
    assert ass_timestamp(1.239) == "0:00:01.24"
    text = "第一行\n第二行 C:\\tmp {override}\\N"
    body = to_ass([Segment(id=9, start=1.239, end=2.34, text=text)])
    assert body.startswith("[Script Info]")
    assert "[V4+ Styles]" in body and "[Events]" in body
    assert "0:00:01.24,0:00:02.34" in body
    assert r"第一行\N第二行 C:\\tmp \{override\}\\N" in body
    parsed = parse_ass(body)
    assert len(parsed) == 1
    assert parsed[0].text == text
    assert parsed[0].start == 1.24 and parsed[0].end == 2.34


def test_srt_vtt_ass_round_trip_consistency_for_same_segments():
    segments = [
        Segment(id=8, start=3.21, end=4.56, text="后段\n第二行"),
        Segment(id=2, start=0.12, end=1.23, text="前段 {字面}\\N"),
    ]
    canonical = normalize_segments(segments)
    assert [seg.id for seg in canonical] == [1, 2]
    assert [seg.text for seg in canonical] == ["前段 {字面}\\N", "后段\n第二行"]
    for render, parse in ((to_srt, parse_srt), (to_vtt, parse_vtt), (to_ass, parse_ass)):
        parsed = parse(render(segments))
        assert [(round(s.start, 3), round(s.end, 3), s.text) for s in parsed] == [
            (round(s.start, 3), round(s.end, 3), s.text) for s in canonical
        ]
    validate_export_consistency(segments)


@pytest.mark.parametrize("fmt", ("srt", "vtt", "ass"))
def test_export_consistency_rejects_internal_blank_lines(fmt):
    segments = [Segment(id=1, start=0.0, end=1.0, text="a\n\nb")]

    with pytest.raises(SubtitleContractError, match="内部空行"):
        validate_export_consistency(segments, (fmt,))


def test_normalize_and_contract_reject_invalid_source_data():
    normalized = normalize_segments(
        [
            Segment(id=4, start=2.0, end=1.0, text=" 后段 "),
            Segment(id=7, start=-1.0, end=-0.5, text="前段"),
            Segment(id=9, start=0.0, end=1.0, text="   "),
        ]
    )
    assert [seg.id for seg in normalized] == [1, 2]
    assert [seg.text for seg in normalized] == ["前段", "后段"]
    assert all(seg.start >= 0 and seg.end > seg.start for seg in normalized)

    invalid_sets = [
        [Segment(id=1, start=-0.1, end=1.0, text="负数")],
        [Segment(id=1, start=2.0, end=1.0, text="逆序")],
        [Segment(id=1, start=0.0, end=1.0, text="  ")],
    ]
    for invalid in invalid_sets:
        try:
            validate_subtitle_contract(invalid)
        except SubtitleContractError:
            pass
        else:
            raise AssertionError(f"非法字幕应被拒绝：{invalid!r}")
    try:
        validate_subtitle_contract(normalized, expected_count=3)
    except SubtitleContractError:
        pass
    else:
        raise AssertionError("段落数不符应被拒绝")


def test_zh_grouping_splits_on_punctuation():
    words = [
        Word(text="你", start=0.0, end=0.2),
        Word(text="好", start=0.2, end=0.4),
        Word(text="。", start=0.4, end=0.5),
        Word(text="再", start=0.6, end=0.8),
        Word(text="见", start=0.8, end=1.0),
    ]
    segs = group_words_into_segments(words, "Chinese")
    assert len(segs) == 2
    assert segs[0].text == "你好。"
    assert segs[1].text == "再见"
    assert re.fullmatch(r"\d{2,}:\d{2}:\d{2},\d{3}", "00:00:00,000")
