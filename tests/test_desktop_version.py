"""桌面壳版本三件套守护：主仓 pyproject / __version__ 与壳三件套必须一致。

三件套（`desktop/package.json`、`desktop/src-tauri/tauri.conf.json`、
`desktop/src-tauri/Cargo.toml`）都是 git 跟踪文件，发版 bump 漏改时测试立即变红。
"""
import json
import re
import tomllib
from pathlib import Path

from subtitle_flash import __version__

ROOT = Path(__file__).resolve().parents[1]


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    assert match, "pyproject.toml 缺少 version"
    return match.group(1)


def test_main_version_is_semver() -> None:
    version = _pyproject_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    assert __version__ == version


def test_desktop_version_triple_matches_main() -> None:
    version = _pyproject_version()
    package = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    conf = json.loads(
        (ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    cargo = tomllib.loads(
        (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
    )
    assert package["version"] == version, f"desktop/package.json={package['version']}"
    assert conf["version"] == version, f"tauri.conf.json={conf['version']}"
    assert cargo["package"]["version"] == version, f"Cargo.toml={cargo['package']['version']}"


def test_desktop_cli_is_pinned_locally() -> None:
    """家族惯例：CLI 只做项目内 devDependency 精确钉版，不全局安装。"""
    package = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    assert package["devDependencies"]["@tauri-apps/cli"] == "2.12.6"


def test_shell_commands_match_app_manifest() -> None:
    """build.rs AppManifest 命令清单必须与 main.rs generate_handler! 一致。"""
    build_rs = (ROOT / "desktop" / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    main_rs = (ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    manifest = set(re.findall(r'"([a-z_]+)",', build_rs))
    handler = {
        name.removeprefix("updater::")
        for name in re.findall(
            r'\n\s+((?:updater::)?(?:get_[a-z_]+|retry_start|open_[a-z_]+|check_update_command|install_update)),',
            main_rs,
        )
    }
    assert manifest, "build.rs 未声明命令"
    assert manifest == handler, f"manifest={manifest} handler={handler}"
