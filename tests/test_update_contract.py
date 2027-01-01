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
    assert 'bridge.invoke("install_update", { version: info.version })' in bridge
    assert 'bridge.invoke("install_update", { info: info })' not in bridge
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
    # 允许 tag 或固定 SHA（供应链加固后仓库统一 pin 到 40 位 SHA，注释仍标 v4）。
    assert re.search(r"actions/checkout@(?:v4|[0-9a-f]{40})", wf), "checkout 必须固定到 v4 或 40 位 SHA"
    assert "Subtitle-Flash-Data.7z.*" in wf, "外置数据分卷必须与 Setup 同目录"
    assert '"SHA256SUMS"' in wf, "CI 必须单独下载校验清单（不以 Subtitle-Flash 开头）"
    assert "Get-FileHash" in wf, "CI 必须逐文件校验 Setup 与全部分卷"
    assert "数据分卷不连续" in wf, "缺卷/断号必须在实装前失败"
    assert "Assert complete asset set and verify every SHA256" in wf


def test_updater_requires_complete_asset_set() -> None:
    updater = _read("desktop/src-tauri/src/updater.rs")
    assert 'pub const DATA_PREFIX: &str = "Subtitle-Flash-Data.7z.";' in updater
    assert 'pub const SUMS_NAME: &str = "SHA256SUMS";' in updater
    assert "fn validate_set(" in updater, "完整资产集判定必须可在 install 侧复用"
    assert "fn verify_asset_set(" in updater, "必须按 SHA256SUMS 逐文件校验"
    assert "fn persist_stream" in updater
    assert "fs::rename(&temp, &target)" in updater, "分卷必须先写 .part 再原子改名"
    production = updater.split("#[cfg(test)]", 1)[0]
    assert ".bytes()?" not in production and ".to_vec()" not in production, "禁止把 2GB 分卷整体读入内存"
    assert '.join("updates")' in updater, "下载目录必须落在 <App>\\updates 并按版本分目录"
    assert "reqwest::Url::parse" in updater, "资产 URL 必须按 Url API 解析"
    assert "validate_https_url" in updater and "ASSET_HOSTS" in updater
    hosts_block = re.search(r"const ASSET_HOSTS: &\[&str\] = &\[(.*?)\];", updater, re.S)
    assert hosts_block is not None, "updater.rs 必须声明 ASSET_HOSTS 白名单"
    hosts = set(re.findall(r'"([^"]+)"', hosts_block.group(1)))
    expected_hosts = {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
    assert expected_hosts <= hosts, "资产主机白名单必须保留 GitHub 发布域"
    assert "Policy::custom" in updater and "attempt.previous().len()" in updater
    assert "kind/name 不一致" in updater
    assert "未知资产" in updater, "资产集外文件名必须拒绝，不能只拦额外 exe"


def test_install_command_refetches_trusted_release_with_version_only() -> None:
    updater = _read("desktop/src-tauri/src/updater.rs")
    page = _read("desktop/src/index.html")
    assert "pub async fn install_update(app: AppHandle, version: String)" in updater
    assert "info: UpdateInfo" not in updater
    install = updater.split("fn install_blocking", 1)[1].split("#[tauri::command]", 1)[0]
    assert "fetch_latest_release" in install and "plan_release" in install
    assert "请求版本" in install and "可信 Release 计划版本" in install
    assert 'a.kind === "data"' in page
    assert "info.assets" in page, "前端仍展示完整资产集，但安装只传版本号"
    assert "formatBytes" in page
    assert 'bridge.invoke("install_update", { version: info.version })' in page


def test_release_service_health_is_a_blocking_gate() -> None:
    workflow = _read(".github/workflows/verify-relaunch.yml")
    health = workflow.split("- name: Assert service healthy", 1)[1]
    assert "exit 0" not in health
    assert "Write-Warning" not in health
    assert 'if (-not (Test-Path -LiteralPath $candidate))' in health
    assert "throw" in health
    assert "$r.StatusCode -eq 200" in health
    assert "engine_ready" not in health, "NOT_READY 但 /api/config HTTP 200 即服务健康"
