"""S1 安装器契约：PATH 增删 8 边界（等价语言模拟）+ NSIS/shim 静态断言。

Windows 工具环境禁止直接调 cmd.exe，故 .cmd 逻辑以等价 Python 函数模拟；
NSIS 侧用 makensis 实编译验证（见报告），此处钉住源码契约防止回退。
"""
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 合成夹具：按本机环境动态拼出同形态安装目录，源码不写死机器路径。
_INSTDIR_ROOT = os.environ.get("LOCALAPPDATA", tempfile.gettempdir()).rstrip("\\")
INSTDIR = _INSTDIR_ROOT + r"\Programs\Subtitle-Flash"


def add_to_user_path(current: str, instdir: str = INSTDIR) -> str:
    """NSIS AddToUserPath 的等价实现：两端补 ; 精确整段匹配，幂等追加。"""
    padded = ";" + current + ";"
    if ";" + instdir + ";" in padded:
        return current
    if not current:
        return instdir
    if current.endswith(";"):
        return current + instdir
    return current + ";" + instdir


def remove_from_user_path(current: str, instdir: str = INSTDIR) -> str:
    """NSIS un.RemoveFromUserPath 的等价实现：精确整段移除 + 折叠分隔符。"""
    padded = ";" + current + ";"
    if ";" + instdir + ";" not in padded:
        return current
    out = padded
    marker = ";" + instdir + ";"
    while marker in out:  # StrFunc::StrRep 循环替换，重复段一并清掉
        out = out.replace(marker, ";", 1)
    while ";;" in out:
        out = out.replace(";;", ";")
    return out.strip(";")


CASES = [
    ("empty", "", INSTDIR, ""),
    ("normal", r"C:\Windows", r"C:\Windows;" + INSTDIR, r"C:\Windows"),
    ("trailing_sep", r"C:\Windows;", r"C:\Windows;" + INSTDIR, r"C:\Windows"),
    ("idempotent", r"C:\Windows;" + INSTDIR, r"C:\Windows;" + INSTDIR, r"C:\Windows"),
    (
        "substring_only",
        INSTDIR + r"-Other;C:\Windows",
        INSTDIR + r"-Other;C:\Windows;" + INSTDIR,
        INSTDIR + r"-Other;C:\Windows",
    ),
    ("leading", INSTDIR + r";C:\Windows", INSTDIR + r";C:\Windows", r"C:\Windows"),
    ("duplicate", INSTDIR + ";" + INSTDIR, INSTDIR + ";" + INSTDIR, ""),
    ("case_sensitive", INSTDIR.lower(), INSTDIR.lower() + ";" + INSTDIR, INSTDIR.lower()),
]


def test_path_add_eight_boundaries() -> None:
    for name, current, expected, _ in CASES:
        assert add_to_user_path(current) == expected, f"add/{name}"


def test_path_remove_eight_boundaries() -> None:
    for name, _, added, expected in CASES:
        assert remove_from_user_path(added) == expected, f"remove/{name}"

    assert remove_from_user_path(INSTDIR + ";;" + r"C:\Windows") == r"C:\Windows"


def test_setup_nsi_contains_path_and_cli_contract() -> None:
    text = (ROOT / "scripts/installer/setup.nsi").read_text(encoding="utf-8-sig")
    assert '!include "StrFunc.nsh"' in text
    assert "${Using:StrFunc} StrStr" in text
    assert "${Using:StrFunc} UnStrStr" in text
    assert "${Using:StrFunc} UnStrRep" in text
    assert "${Using:StrFunc} StrRep" not in text, "安装段未用 StrRep，不要 Using"
    assert '!include "WinMessages.nsh"' in text
    assert "${WM_SETTINGCHANGE}" in text
    assert 'WriteRegExpandStr HKCU "Environment" "Path"' in text
    assert "Call un.RemoveFromUserPath" in text
    assert 'File /oname=subtitle.cmd "${SRC_DIR}\\app\\scripts\\installer\\subtitle.cmd"' in text
    assert '"$SYSDIR\\cmd.exe"' in text
    assert "Subtitle-Flash CLI.lnk" in text
    assert "installMode" not in text  # 该配置在 tauri.conf.json，不在 NSIS


def test_shim_is_ascii_and_forwards_everything() -> None:
    raw = (ROOT / "scripts/installer/subtitle.cmd").read_bytes()
    raw.decode("ascii")  # .cmd 按活动代码页解析，必须纯 ASCII
    text = raw.decode("ascii")
    assert '"%PYEXE%" "%CLIPY%" %*' in text
    assert "exit /b %ERRORLEVEL%" in text
    assert "bootstrap" not in text  # 本仓用 runtime/python.exe
    assert "runtime\\python.exe" in text
    assert "app\\integrated_app\\cli.py" in text


def test_tauri_bundle_targets_nsis() -> None:
    import json

    conf = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert "nsis" in conf["bundle"]["targets"], conf["bundle"]["targets"]
    assert conf["bundle"]["windows"]["nsis"]["installMode"] == "currentUser"
    # 窗口由 window.rs::build_main_window 运行时创建；config 里保持空数组避免重复 label
    assert conf["app"]["windows"] == []
