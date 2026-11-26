"""U 阶段 L1 静态契约：Rust 传参 ↔ NSIS 检测 ↔ 前端提示三处必须成对存在。

L2（makensis 实编译）与 L3（CI workflow 端到端）在报告中单独给出，不用本测试代替。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8-sig")


def test_rust_sends_silent_and_relaunch() -> None:
    updater = _read("desktop/src-tauri/src/updater.rs")
    assert 'pub fn installer_args() -> Vec<&\'static str>' in updater
    assert 'vec!["/S", "/RELAUNCH"]' in updater
    assert '"update-installing"' in updater
    assert "std::process::exit(0)" in updater, "第 5 步：事件发完后有序退出"
    assert "ASSET_TEMPLATE" in updater and "Subtitle-Flash-Setup-v{version}.exe" in updater
    assert "zip" not in updater.split("ASSET_TEMPLATE")[1][:80], "单一完整包路线不得回退增量 zip"


def test_nsis_detects_relaunch_and_execs_app() -> None:
    nsi = _read("scripts/installer/setup.nsi")
    assert '${StrStr} $0 "$CMDLINE" "/RELAUNCH"' in nsi
    assert 'Exec \'"$INSTDIR\\${APP_EXE}"\'' in nsi
    assert 'File /oname=subtitle.cmd "${SRC_DIR}\\app\\scripts\\installer\\subtitle.cmd"' in nsi
    install_section = nsi.split('Section "Uninstall"')[0]
    assert 'RMDir /r "$INSTDIR"' not in install_section, "安装段不得清空 INSTDIR（覆盖安装保留用户数据）"


def test_frontend_listens_installing_and_offers_check() -> None:
    bridge = _read("desktop/src/index.html")
    assert 'listen("update-installing"' in bridge
    assert 'listen("update-progress"' in bridge
    assert 'bridge.invoke("check_update")' in bridge
    assert 'bridge.invoke("install_update"' in bridge
    assert 'id="checkUpdate"' in bridge
    assert "escapeHtml" in bridge, "更新说明必须转义，避免 HTML 注入"


def test_commands_registered_in_all_three_places() -> None:
    build_rs = _read("desktop/src-tauri/build.rs")
    main_rs = _read("desktop/src-tauri/src/main.rs")
    caps = json.loads(_read("desktop/src-tauri/capabilities/main.json"))
    for name in ("check_update_command", "install_update"):
        assert f'"{name}"' in build_rs
        assert f"updater::{name}" in main_rs
        assert f"allow-{name.replace('_', '-')}" in caps["permissions"]


def test_single_route_has_no_updater_plugin_or_incremental_asset() -> None:
    cargo = _read("desktop/src-tauri/Cargo.toml")
    assert "tauri-plugin-updater" not in cargo
    assert "reqwest" in cargo and "sha2" in cargo
    all_sources = "\n".join(
        _read(str(p.relative_to(ROOT)).replace("\\", "/"))
        for p in ROOT.rglob("*")
        if p.is_file()
        and p.suffix in (".rs", ".toml", ".json", ".js", ".html", ".yml")
        and "backups" not in p.parts
        and "node_modules" not in p.parts
        and "target" not in p.parts
    )
    assert not re.search(r"app-v\{?version\}?\.zip|shell-update\.json", all_sources)


def test_ci_workflow_covers_full_relaunch_chain() -> None:
    wf = _read(".github/workflows/verify-relaunch.yml")
    assert "'/S','/RELAUNCH'" in wf
    assert "$appPid" in wf and "$pid =" not in wf  # $pid 只读，不能赋值
    assert "--repo \"${{ github.repository }}\"" in wf
    assert "actions/checkout@v4" in wf
    assert "Subtitle-Flash-Data.7z.*" in wf, "外置数据分卷必须与 Setup 同目录"
