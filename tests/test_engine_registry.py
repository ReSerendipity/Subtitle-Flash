"""S4 分派表守护：registry / CLI choices / service layer 三处不得脱节。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from subtitle_flash.engine import (  # noqa: E402
    ENGINE_REGISTRY,
    FakeTranscriber,
    QwenTranscriber,
    available_engines,
    build_engine,
)


def test_registry_has_both_adapters() -> None:
    assert set(ENGINE_REGISTRY) == {"qwen", "fake"}
    assert set(available_engines()) == set(ENGINE_REGISTRY)
    assert ENGINE_REGISTRY["qwen"][1] is QwenTranscriber
    assert ENGINE_REGISTRY["fake"][1] is FakeTranscriber


def test_build_engine_respects_explicit_engine() -> None:
    fake = build_engine(engine="fake")
    assert isinstance(fake, FakeTranscriber)
    with pytest.raises(ValueError, match="未知引擎"):
        build_engine(engine="not-registered")


def test_cli_choices_match_registry() -> None:
    from app.integrated_app.cli import build_parser
    from app.integrated_app.cli_service import ENGINES as CLI_ENGINES

    parser = build_parser()
    args = parser.parse_args(["transcribe", "-i", "x.wav"])
    assert args.engine in ENGINE_REGISTRY
    assert CLI_ENGINES == available_engines()

    with pytest.raises(SystemExit):
        parser.parse_args(["transcribe", "-i", "x.wav", "--engine", "not-registered"])


def test_service_layer_builds_fake_through_registry() -> None:
    from app.integrated_app.cli_service import _build

    assert isinstance(_build("fake"), FakeTranscriber)
    with pytest.raises(ValueError, match="未知引擎"):
        _build("not-registered")
