"""浏览器验收脚本 CLI 契约：--language 选项、英文样例路径与语种断言函数（不启动浏览器）。"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "browser_real.py"
EN_SAMPLE = ROOT / "assets" / "samples" / "en_16k.wav"


def _load_script():
    spec = importlib.util.spec_from_file_location("subtitle_flash_browser_real", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


browser = _load_script()


def test_language_option_and_english_sample_are_accepted():
    assert EN_SAMPLE.is_file()
    args = browser.parse_args(
        ["--prepare-only", "--language", "en", "--input", "assets/samples/en_16k.wav"]
    )
    assert args.language == "en"
    assert args.prepare_only is True
    assert args.input.endswith("en_16k.wav")


@pytest.mark.parametrize("language", ["auto", "zh", "en"])
def test_language_choices_are_limited_to_auto_zh_en(language):
    args = browser.parse_args(["--prepare-only", "--language", language])
    assert args.language == language


def test_unknown_language_is_rejected():
    with pytest.raises(SystemExit):
        browser.parse_args(["--language", "fr"])


def test_text_matches_language_contract():
    assert browser.text_matches_language("这是一段测试语音", "zh")
    assert not browser.text_matches_language("This is a test clip", "zh")
    assert browser.text_matches_language("This is a test clip", "en")
    assert not browser.text_matches_language("这是一段测试语音", "en")
    assert browser.text_matches_language("任意内容", "auto")
    assert not browser.text_matches_language("  ", "auto")
