"""产品 CLI 契约测试：双输出 / 退出码 / 子命令族 / 跨进程任务快照。

全部使用 FakeTranscriber 与仓库自带样例 WAV，不加载权重、不联网。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CLI = ROOT / "app" / "integrated_app" / "cli.py"
WAV = ROOT / "assets" / "samples" / "zh_16k.wav"


@pytest.fixture
def cli_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["SUBTITLE_FLASH_DATA_DIR"] = str(tmp_path / "data")
    env["SUBTITLE_FLASH_MODELS_DIR"] = str(tmp_path / "empty-models")
    env["SUBTITLE_CLI_SERVER"] = ""
    env["PYTHONNOUSERSITE"] = "1"
    return env


def run_cli(args: list[str], env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd or ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def payload(proc: subprocess.CompletedProcess[str]) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_help_exit_zero_from_any_directory(cli_env: dict[str, str], tmp_path: Path) -> None:
    proc = run_cli(["--help"], cli_env, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "transcribe" in proc.stdout and "export" in proc.stdout


def test_json_flag_anywhere_and_strict_parse(cli_env: dict[str, str]) -> None:
    for args in (
        ["--json", "models", "list"],
        ["models", "--json", "list"],
        ["--json", "system", "status"],
    ):
        proc = run_cli(args, cli_env)
        assert proc.returncode == 0, (args, proc.stderr)
        data = payload(proc)
        assert data["success"] is True and data["code"] == "OK"


def test_usage_and_not_ready_exit_codes(cli_env: dict[str, str], tmp_path: Path) -> None:
    bad = run_cli(["transcribe", "-i", str(tmp_path / "missing.wav"), "--json", "--no-remote"], cli_env)
    assert bad.returncode == 2, bad.stderr
    assert payload(bad)["code"] == "USAGE_ERROR"

    nr = run_cli(
        ["transcribe", "-i", str(WAV), "--json", "--no-remote", "--engine", "qwen"],
        cli_env,
    )
    assert nr.returncode == 3, nr.stderr
    body = payload(nr)
    assert body["code"] == "NOT_READY" and body["hints"], body


def test_missing_ffmpeg_maps_to_not_ready_with_hints(cli_env: dict[str, str], tmp_path: Path) -> None:
    fake_mp3 = tmp_path / "voice.mp3"
    fake_mp3.write_bytes(b"ID3\x04\x00\x00\x00")
    env = cli_env.copy()
    env["PATH"] = str(tmp_path)  # 无 ffmpeg
    env["SUBTITLE_FLASH_FFMPEG"] = str(tmp_path / "missing-ffmpeg.exe")
    env["SUBTITLE_FLASH_FFMPEG_DIR"] = str(tmp_path / "no-such-dir")

    proc = run_cli(["transcribe", "-i", str(fake_mp3), "--engine", "fake", "--no-remote", "--json"], env)
    assert proc.returncode == 3, proc.stderr
    body = payload(proc)
    assert body["code"] == "NOT_READY" and "FFmpeg" in body["error"]
    assert any("PATH" in hint or "SUBTITLE_FLASH_FFMPEG" in hint for hint in body["hints"])


def test_transcribe_jobs_edit_export_full_flow(cli_env: dict[str, str], tmp_path: Path) -> None:
    out_dir = tmp_path / "exports"
    proc = run_cli(
        ["transcribe", "-i", str(WAV), "--engine", "fake", "--no-remote", "--json"],
        cli_env,
    )
    assert proc.returncode == 0, proc.stderr
    job_id = payload(proc)["data"]["id"]

    listed = run_cli(["jobs", "list", "--json"], cli_env)
    assert listed.returncode == 0 and payload(listed)["data"]["count"] == 1

    shown = run_cli(["jobs", "show", job_id, "--json"], cli_env)
    assert shown.returncode == 0 and payload(shown)["data"]["status"] == "DONE"

    edited = run_cli(
        ["segments", "edit", job_id, "--edits", '[{"id":1,"text":"人工修订文本"}]', "--json"],
        cli_env,
    )
    assert edited.returncode == 0, edited.stderr
    assert payload(edited)["data"]["segments"][0]["text"] == "人工修订文本"

    for fmt in ("srt", "vtt", "txt", "json"):
        exp = run_cli(
            ["export", job_id, "-f", fmt, "-o", str(out_dir), "--json"],
            cli_env,
        )
        assert exp.returncode == 0, (fmt, exp.stderr)
        data = payload(exp)["data"]
        assert Path(data["path"]).is_file() and data["bytes"] > 0
        text = Path(data["path"]).read_text(encoding="utf-8")
        if fmt == "srt":
            assert "-->" in text and "人工修订文本" in text
        if fmt == "vtt":
            assert text.startswith("WEBVTT")
        if fmt == "json":
            assert json.loads(text)["segment_count"] >= 1


def test_batch_and_engine_listing(cli_env: dict[str, str], tmp_path: Path) -> None:
    engines = run_cli(["engines", "--json"], cli_env)
    assert engines.returncode == 0 and {e["key"] for e in payload(engines)["data"]["engines"]} == {"qwen", "fake"}

    batch = run_cli(
        [
            "batch", "-i", str(WAV), "--engine", "fake", "--no-remote",
            "-f", "srt", "-o", str(tmp_path / "batch"), "--json",
        ],
        cli_env,
    )
    assert batch.returncode == 0, batch.stderr
    data = payload(batch)["data"]
    assert data["succeeded"] == 1 and data["failed"] == 0 and data["results"][0]["exports"]


def test_system_config_is_redacted(cli_env: dict[str, str]) -> None:
    proc = run_cli(["--json", "system", "config"], cli_env)
    assert proc.returncode == 0, proc.stderr
    text = proc.stdout
    assert "***REDACTED***" not in text  # 当前配置无敏感项，不应误伤
    assert "models" in text

    from app.integrated_app.cli_service import redact

    redacted = redact({"api": {"token": "abc", "nested": [{"password": "x", "keep": 1}]}})
    assert redacted["api"]["token"] == "***REDACTED***"
    assert redacted["api"]["nested"][0]["password"] == "***REDACTED***"
    assert redacted["api"]["nested"][0]["keep"] == 1


def test_json_mode_isolates_import_side_effects(capsys: pytest.CaptureFixture[str]) -> None:
    from app.integrated_app.cli_output import _out, begin_json_mode, end_json_mode

    begin_json_mode()
    try:
        print("import-side-effect")
        print('{"clean": true}', file=_out())
    finally:
        end_json_mode()
    captured = capsys.readouterr()
    assert captured.out.strip() == '{"clean": true}'
    assert "import-side-effect" in captured.err
