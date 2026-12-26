import json

from subtitle_flash.diarization import assign_speakers
from subtitle_flash.formats import Segment, to_ass, to_bilingual_srt, to_srt


def test_two_speaker_assignment_and_templates():
    segments = [
        Segment(1, 0.0, 1.0, "你好"),
        Segment(2, 1.1, 2.0, "Hello"),
    ]
    timeline = [
        {"start": 0.0, "end": 1.05, "speaker": "S1"},
        {"start": 1.05, "end": 2.1, "speaker": "S2"},
    ]
    assert assign_speakers(segments, timeline) == 2
    assert [s.speaker for s in segments] == ["S1", "S2"]

    segments[0].translation = "Hello there"
    stacked = to_bilingual_srt(segments, "stacked")
    assert "[S1] 你好\nHello there" in stacked
    assert "[S2] Hello" in stacked
    inline = to_bilingual_srt(segments, "inline")
    assert "[S1] 你好 / Hello there" in inline
    translated = to_bilingual_srt(segments, "translation-only")
    assert "[S1] Hello there" in translated
    plain = to_srt(segments)
    assert plain.startswith("1\n00:00:00,000 --> 00:00:01,000\n[S1] 你好")
    assert ",S1,0,0,0,," in to_ass(segments)


def test_bilingual_segments_survive_json_roundtrip():
    seg = Segment(1, 0.0, 1.0, "原文", speaker="S1", translation="译文")
    payload = seg.to_dict()
    assert payload["speaker"] == "S1"
    assert payload["translation"] == "译文"
    assert json.loads(json.dumps(payload))["translation"] == "译文"
