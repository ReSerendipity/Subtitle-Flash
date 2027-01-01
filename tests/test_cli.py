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
        encoding="utf-8",
        errors="replace",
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

    for fmt in ("srt", "vtt", "ass", "txt", "json"):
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
        if fmt == "ass":
            assert text.startswith("[Script Info]") and "Dialogue:" in text
        if fmt == "json":
            assert json.loads(text)["segment_count"] >= 1


def test_export_rejects_internal_blank_lines_without_creating_files(
    cli_env: dict[str, str], tmp_path: Path
) -> None:
    job_id = "blank-line-job"
    jobs_dir = Path(cli_env["SUBTITLE_FLASH_DATA_DIR"]) / "cli_jobs"
    jobs_dir.mkdir(parents=True)
    snapshot = {
        "id": job_id,
        "status": "DONE",
        "source_path": str(tmp_path / "clip.wav"),
        "language": "zh",
        "detected_language": "Chinese",
        "duration": 1.0,
        "segments": [
            {"id": 1, "start": 0.0, "end": 1.0, "text": "a\n\nb", "words": []},
        ],
    }
    (jobs_dir / f"{job_id}.json").write_text(json.dumps(snapshot), encoding="utf-8")
    out_dir = tmp_path / "exports"

    for fmt in ("srt", "vtt", "ass"):
        proc = run_cli(
            ["export", job_id, "-f", fmt, "-o", str(out_dir), "--no-remote", "--json"],
            cli_env,
        )
        assert proc.returncode == 2, (fmt, proc.stdout, proc.stderr)
        body = payload(proc)
        assert body["code"] == "USAGE_ERROR"
        assert "内部空行" in body["error"]
        assert not (out_dir / f"clip.{fmt}").exists()
    assert not out_dir.exists(), "一致性门禁失败时不应创建输出目录或损坏文件"


def test_batch_and_engine_listing(cli_env: dict[str, str], tmp_path: Path) -> None:
    engines = run_cli(["engines", "--json"], cli_env)
    assert engines.returncode == 0 and {e["key"] for e in payload(engines)["data"]["engines"]} == {"qwen", "fake"}

    batch = run_cli(
        [
            "batch", "-i", str(WAV), "--engine", "fake", "--no-remote",
            "-f", "all", "-o", str(tmp_path / "batch"), "--json",
        ],
        cli_env,
    )
    assert batch.returncode == 0, batch.stderr
    data = payload(batch)["data"]
    assert data["succeeded"] == 1 and data["failed"] == 0 and data["results"][0]["exports"]
    result = data["results"][0]
    assert result["contract_check"]["ok"] is True
    assert {item["format"] for item in result["exports"]} == {"srt", "vtt", "ass", "txt", "json"}
    ass_path = Path(next(item["path"] for item in result["exports"] if item["format"] == "ass"))
    assert ass_path.read_text(encoding="utf-8").startswith("[Script Info]")


def test_batch_all_keeps_processing_after_single_file_failure(cli_env: dict[str, str], tmp_path: Path) -> None:
    batch = run_cli(
        [
            "batch", "-i", str(tmp_path / "missing.wav"), str(WAV),
            "--engine", "fake", "--no-remote", "-f", "all",
            "-o", str(tmp_path / "batch"), "--json",
        ],
        cli_env,
    )
    assert batch.returncode == 0, batch.stderr
    data = payload(batch)["data"]
    assert data["succeeded"] == 1 and data["failed"] == 1
    assert data["results"][0]["contract_check"]["ok"] is True
    assert data["failures"][0]["contract_check"]["ok"] is False


def test_transcribe_timeout_requests_cancel_before_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.integrated_app import cli_service as svc
    from subtitle_flash import jobs as jobs_module

    class FakeJob:
        id = "timeout-job"
        status = "RUNNING"

    class FakeRunner:
        def __init__(self):
            self.job = FakeJob()
            self.cancelled = False

        def create(self, source, language, timestamps):
            return self.job

        def cancel(self, job_id):
            assert job_id == self.job.id
            self.cancelled = True
            self.job.status = "CANCELLED"
            return True

    runner = FakeRunner()
    monkeypatch.setattr(svc, "_build", lambda engine, catalog: object())
    monkeypatch.setattr(jobs_module, "JobRunner", lambda engine: runner)
    with pytest.raises(RuntimeError, match="已请求取消") as caught:
        svc.transcribe(str(WAV), engine="fake", timeout=0.0)
    assert runner.cancelled is True
    assert "native 推理完成后生效" in str(caught.value)
    assert "立即中断" in str(caught.value)


@pytest.mark.parametrize("status, error", [("DONE", ""), ("ERROR", "fake engine failure")])
def test_transcribe_timeout_reports_actual_state_when_cancel_rejected(
    monkeypatch: pytest.MonkeyPatch, status: str, error: str
) -> None:
    from app.integrated_app import cli_service as svc
    from subtitle_flash import jobs as jobs_module

    class FakeJob:
        id = "timeout-terminal-job"
        status = "RUNNING"
        error = ""

    class FakeRunner:
        def __init__(self):
            self.job = FakeJob()
            self.cancel_called = False

        def create(self, source, language, timestamps):
            return self.job

        def cancel(self, job_id):
            assert job_id == self.job.id
            self.cancel_called = True
            self.job.status = status
            self.job.error = error
            return False

    runner = FakeRunner()
    monkeypatch.setattr(svc, "_build", lambda engine, catalog: object())
    monkeypatch.setattr(jobs_module, "JobRunner", lambda engine: runner)
    with pytest.raises(RuntimeError) as caught:
        svc.transcribe(str(WAV), engine="fake", timeout=0.0)

    message = str(caught.value)
    assert runner.cancel_called is True
    assert f"当前状态 {status}" in message
    assert (error or "无错误信息") in message
    assert "已请求取消" not in message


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
