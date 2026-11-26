"""S3 服务发现与 6 种降级的契约测试（不需要真实常驻服务）。"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.integrated_app import cli, cli_remote  # noqa: E402


def test_server_discovery_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    port_file = tmp_path / ".server_port"
    port_file.write_text("8899", encoding="ascii")
    monkeypatch.setenv("SUBTITLE_CLI_SERVER", "http://127.0.0.1:7788")

    from app.integrated_app import cli_service

    monkeypatch.setattr(cli_service, "data_dir", lambda: tmp_path)

    assert cli_remote.resolve_server("http://127.0.0.1:9999") == "http://127.0.0.1:9999"
    assert cli_remote.resolve_server() == "http://127.0.0.1:7788"
    monkeypatch.delenv("SUBTITLE_CLI_SERVER")
    assert cli_remote.resolve_server() == "http://127.0.0.1:8899"

    port_file.write_text("not-a-port", encoding="ascii")
    assert cli_remote.resolve_server() == ""


def test_desktop_launch_writes_numeric_port_file(tmp_path: Path) -> None:
    path = importlib.util.spec_from_file_location(
        "desktop_launch_probe", ROOT / "scripts" / "desktop_launch.py"
    )
    assert path and path.loader
    mod = importlib.util.module_from_spec(path)
    path.loader.exec_module(mod)

    target = tmp_path / ".server_port"
    mod._write_port_file(str(target), 8877)
    assert target.read_text(encoding="ascii") == "8877"
    mod._remove_port_file(str(target), 8877)
    assert not target.exists()

    # 后来的端口不能被旧进程误删
    mod._write_port_file(str(target), 9001)
    mod._remove_port_file(str(target), 8877)
    assert target.read_text(encoding="ascii") == "9001"


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("服务不可用"),
        ValueError("版本不符"),
        KeyError("端点缺失"),
        json.JSONDecodeError("非 JSON", "not-json", 0),
        TimeoutError("超时"),
        PermissionError("认证失败"),
    ],
)
def test_six_degradation_paths_fall_back_to_local(error: Exception, capsys: pytest.CaptureFixture[str]) -> None:
    args = argparse.Namespace(no_remote=False, server="http://127.0.0.1:1")

    def broken_remote(*_a, **_k):
        raise error

    calls: list[str] = []

    def local(*_a, **_k):
        calls.append("local")
        return {"mode": "direct"}

    code = cli._remote_or_local(
        args,
        "probe",
        True,
        broken_remote,
        local,
        (),
        (),
    )
    assert code == 0
    assert calls == ["local"]
    assert "常驻服务不可用，改用直调" in capsys.readouterr().err


def test_no_remote_forces_direct() -> None:
    args = argparse.Namespace(no_remote=True, server="http://127.0.0.1:1")

    def unexpected(*_a, **_k):
        raise AssertionError("--no-remote 下不应调用远程层")

    code = cli._remote_or_local(args, "x", False, unexpected, lambda: {"ok": True}, (), ())
    assert code == 0
