"""桌面壳启动入口：接收 --host/--port，启动现有 FastAPI 服务。

与 Tauri 壳的双向契约：
- `--host` / `--port` 必填（端口由壳先绑定 127.0.0.1:0 抓空闲端口后传入，脚本不再探测）。
- 开头打印一行 `监听端口: N`，作为装后动态端口的唯一日志锚点。
- 不调用 `webbrowser.open`（WebView 即浏览器），也不做 pip 安装（runtime 已随包）。
- stdout/stderr 由壳重定向到 `logs/desktop_python_*.log`。

目录契约（安装态由壳注入环境变量）：
- 代码/静态/配置：`<app>`（本脚本上溯两级）
- 权重：`SUBTITLE_FLASH_MODELS_DIR`，缺省 `<app>/models`
- 数据：`SUBTITLE_FLASH_DATA_DIR`，缺省 `<app>/data`
- FFmpeg：`runtime/ffmpeg/bin` 随包时自动注入 PATH/`SUBTITLE_FLASH_FFMPEG_DIR`
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _prepare_environment(app_root: Path) -> dict[str, str]:
    src_dir = app_root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    models_dir = os.environ.get("SUBTITLE_FLASH_MODELS_DIR") or str(app_root / "models")
    data_dir = os.environ.get("SUBTITLE_FLASH_DATA_DIR") or str(app_root / "data")
    os.environ["SUBTITLE_FLASH_MODELS_DIR"] = models_dir
    os.environ["SUBTITLE_FLASH_DATA_DIR"] = data_dir
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    ffmpeg_dir = app_root / "runtime" / "ffmpeg" / "bin"
    bundled_ffmpeg = ffmpeg_dir / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if bundled_ffmpeg.is_file():
        os.environ.setdefault("SUBTITLE_FLASH_FFMPEG_DIR", str(ffmpeg_dir))
        os.environ.setdefault("SUBTITLE_FLASH_FFMPEG", str(bundled_ffmpeg))
        os.environ["PATH"] = str(ffmpeg_dir) + os.pathsep + os.environ.get("PATH", "")

    for path in (models_dir, data_dir):
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    return {
        "models_dir": models_dir,
        "data_dir": data_dir,
        "ffmpeg_dir": str(ffmpeg_dir),
        "port_file": str(Path(data_dir) / ".server_port"),
    }


def _write_port_file(path: str, port: int) -> None:
    """写纯数字端口文件，供 CLI 服务发现读取（原子替换，避免读到半个数字）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".port.tmp")
    tmp.write_text(str(port), encoding="ascii")
    tmp.replace(target)


def _remove_port_file(path: str, port: int) -> None:
    """仅清理本次进程写的端口，避免删掉后来者的文件。"""
    target = Path(path)
    try:
        if target.read_text(encoding="ascii").strip() == str(port):
            target.unlink()
    except (OSError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Subtitle-Flash 桌面壳后端启动器")
    parser.add_argument("--host", required=True, help="监听地址（壳固定传 127.0.0.1）")
    parser.add_argument("--port", required=True, type=int, help="监听端口（由壳预分配）")
    args = parser.parse_args(argv)

    app_root = Path(__file__).resolve().parent.parent
    paths = _prepare_environment(app_root)

    # 先打印端口锚点：即使后续导入/加载模型失败，壳也能在日志里定位本次端口。
    print(f"监听端口: {args.port}", flush=True)
    print(f"[Subtitle-Flash] 应用目录：{app_root}", flush=True)
    print(f"[Subtitle-Flash] 模型目录：{paths['models_dir']}", flush=True)
    print(f"[Subtitle-Flash] 数据目录：{paths['data_dir']}", flush=True)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"[Subtitle-Flash] 警告：正在监听 {args.host}，服务将对网络可达；"
            "桌面壳只会传 127.0.0.1。",
            file=sys.stderr,
            flush=True,
        )

    try:
        import uvicorn

        from subtitle_flash import __version__
        from subtitle_flash.audio import find_ffmpeg
        from subtitle_flash.engine import ModelCatalog
        from subtitle_flash.server import app

        catalog = ModelCatalog()
        missing = catalog.missing_model_names()
        print(
            f"[Subtitle-Flash] 版本：{__version__}；权重："
            + ("READY" if not missing else "NOT_READY（缺少 " + "、".join(missing) + "）"),
            flush=True,
        )
        print(f"[Subtitle-Flash] FFmpeg：{find_ffmpeg() or '未找到'}", flush=True)
    except Exception as exc:  # noqa: BLE001 - 打包 runtime 缺依赖时必须明确失败
        print(f"[Subtitle-Flash] 启动失败：导入依赖异常（{exc}）", file=sys.stderr, flush=True)
        return 2

    _write_port_file(paths["port_file"], args.port)
    print(f"[Subtitle-Flash] 端口文件：{paths['port_file']}", flush=True)
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    finally:
        _remove_port_file(paths["port_file"], args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
