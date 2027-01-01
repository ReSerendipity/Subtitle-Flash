#!/usr/bin/env python3
"""Subtitle-Flash 产品 CLI（服务层直调 + 可选常驻服务复用）。

用法：
    python app/integrated_app/cli.py --help
    python app/integrated_app/cli.py transcribe -i samples/zh_16k.wav --engine fake --json
    python app/integrated_app/cli.py jobs list --json
    python app/integrated_app/cli.py export <job_id> -f srt -o results/
    python app/integrated_app/cli.py --json system status      # --json 任意位置
"""
from __future__ import annotations

import argparse
import os
import sys

# 脚本直跑无包上下文：把仓库根注入 sys.path，使用绝对导入。
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.integrated_app.cli_output import (  # noqa: E402
    EXIT_USAGE_ERROR,
    Result,
    begin_json_mode,
    configure_utf8_stdio,
    emit,
    end_json_mode,
)
from app.integrated_app.family_cli import handle_meta_command  # noqa: E402


def _common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--server", default="", help="显式常驻服务 URL（优先级最高）")
    common.add_argument("--no-remote", action="store_true", help="强制直调，不复用常驻服务")
    common.add_argument("--engine", default="qwen", choices=["qwen", "fake"], help="引擎（默认 qwen）")
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="subtitle", description="Subtitle-Flash CLI：本地语音转字幕与任务编排"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_help = sub.add_parser("help", help="输出完整命令树；--json 输出机器可读契约")
    p_help.add_argument("command_path", nargs="*", help="要查看的子命令路径，如 segments edit")
    sub.add_parser("doctor", help="环境自检：Python/版本源/数据目录/磁盘/端口/发布工具链")

    p = sub.add_parser("transcribe", parents=[common], help="转写单个音视频文件")
    p.add_argument("-i", "--input", required=True, help="输入 WAV/MP3/MP4 文件")
    p.add_argument("-l", "--language", default="auto", choices=["auto", "zh", "en"])
    p.add_argument("--no-timestamps", action="store_true", help="不做词级对齐（更快，无分段时间戳）")
    p.add_argument("--timeout", type=float, default=1800.0, help="任务超时秒数")

    p_jobs = sub.add_parser("jobs", parents=[common], help="任务查询与取消")
    jobs_sub = p_jobs.add_subparsers(dest="action", required=True)
    jobs_sub.add_parser("list", parents=[common], help="列出 CLI 任务快照")
    p_job_show = jobs_sub.add_parser("show", parents=[common], help="查看任务快照")
    p_job_show.add_argument("job_id")
    p_job_cancel = jobs_sub.add_parser("cancel", parents=[common], help="取消任务")
    p_job_cancel.add_argument("job_id")

    p_seg = sub.add_parser("segments", parents=[common], help="编辑字幕分段")
    seg_sub = p_seg.add_subparsers(dest="action", required=True)
    p_seg_edit = seg_sub.add_parser("edit", parents=[common], help="按 id 修改文本")
    p_seg_edit.add_argument("job_id")
    p_seg_edit.add_argument("--edits", required=True, help='JSON 数组，如 [{"id":1,"text":"新文本"}]')

    p_export = sub.add_parser("export", parents=[common], help="导出字幕文件")
    p_export.add_argument("job_id")
    p_export.add_argument("-f", "--format", default="srt", choices=["srt", "vtt", "ass", "txt", "json"])
    p_export.add_argument("-o", "--output-dir", default="output")

    p_batch = sub.add_parser("batch", parents=[common], help="批量转写（文件列表或目录）")
    p_batch.add_argument("-i", "--input", required=True, nargs="+", help="文件或目录（可多个）")
    p_batch.add_argument("-l", "--language", default="auto", choices=["auto", "zh", "en"])
    p_batch.add_argument("--no-timestamps", action="store_true")
    p_batch.add_argument(
        "-f", "--format", action="append", default=[],
        choices=["srt", "vtt", "ass", "txt", "json", "all"],
        help="all 展开为 srt/vtt/ass/txt/json",
    )
    p_batch.add_argument("-o", "--output-dir", default="output")

    p_models = sub.add_parser("models", parents=[common], help="模型清单")
    models_sub = p_models.add_subparsers(dest="action", required=True)
    models_sub.add_parser("list", parents=[common], help="列出两个官方权重及就绪状态")
    p_model_show = models_sub.add_parser("show", parents=[common], help="查看单个模型详情")
    p_model_show.add_argument("key", choices=["asr", "aligner"])

    sub.add_parser("engines", parents=[common], help="列出可用引擎")

    p_model = sub.add_parser("model", parents=[common], help="模型运维")
    model_sub = p_model.add_subparsers(dest="action", required=True)
    p_model_info = model_sub.add_parser("info", parents=[common], help="查看模型详情（models show 别名）")
    p_model_info.add_argument("key", choices=["asr", "aligner"])
    model_sub.add_parser("load", parents=[common], help="说明模型加载语义（每命令独立进程）")

    p_download = sub.add_parser("download", parents=[common], help="下载官方权重并校验")
    download_sub = p_download.add_subparsers(dest="action", required=True)
    p_dl = download_sub.add_parser("models", parents=[common], help="下载 asr/aligner/all")
    p_dl.add_argument("target", nargs="?", default="all", choices=["all", "asr", "aligner"])
    p_dl.add_argument("--endpoint", default="", help="HF_ENDPOINT（如 https://hf-mirror.com）")

    p_serve = sub.add_parser("serve", parents=[common], help="启动常驻 Web 服务（仅回环地址）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)

    p_system = sub.add_parser("system", parents=[common], help="环境与配置")
    system_sub = p_system.add_subparsers(dest="action", required=True)
    system_sub.add_parser("status", parents=[common], help="版本/GPU/权重/FFmpeg 状态")
    system_sub.add_parser("config", parents=[common], help="脱敏后的配置摘要")

    p_config = sub.add_parser("config", parents=[common], help="配置查看")
    config_sub = p_config.add_subparsers(dest="action", required=True)
    config_sub.add_parser("show", parents=[common], help="脱敏后的配置摘要")

    return parser


def _execute(command: str, fn, as_json: bool, *args, **kwargs) -> int:

    try:
        data = fn(*args, **kwargs)
    except FileNotFoundError as exc:
        return emit(Result.failure(str(exc), "USAGE_ERROR", command), as_json)
    except ValueError as exc:
        return emit(Result.failure(str(exc), "USAGE_ERROR", command), as_json)
    except Exception as exc:  # noqa: BLE001 - 统一收口，异常不再静默
        code = "NOT_READY" if type(exc).__name__ == "NotReadyError" else "BUSINESS_ERROR"
        hints = list(getattr(exc, "hints", []))
        return emit(Result.failure(f"{type(exc).__name__}: {exc}", code, command, hints), as_json)
    return emit(Result.success_result(data, command), as_json)


def _server_url(args: argparse.Namespace) -> str:
    if getattr(args, "no_remote", False):
        return ""
    from app.integrated_app.cli_remote import resolve_server

    return resolve_server(getattr(args, "server", ""))


def _remote_or_local(
    args: argparse.Namespace,
    command: str,
    as_json: bool,
    remote_fn,
    local_fn,
    remote_args: tuple,
    local_args: tuple,
    local_kwargs: dict | None = None,
) -> int:
    """远程失败（6 种降级路径）一律回落直调，行为不退化。"""
    server = _server_url(args)
    if server:
        try:
            data = remote_fn(server, *remote_args)
            return emit(Result.success_result(data, command), as_json)
        except Exception as exc:  # noqa: BLE001
            print(f"[subtitle] 常驻服务不可用，改用直调：{exc}", file=sys.stderr)
    return _execute(command, local_fn, as_json, *local_args, **(local_kwargs or {}))


def _expand_inputs(inputs: list[str]) -> list[str]:
    from app.integrated_app.cli_service import SUPPORTED_EXTENSIONS

    out: list[str] = []
    for item in inputs:
        if os.path.isdir(item):
            out.extend(
                os.path.join(item, name)
                for name in sorted(os.listdir(item))
                if os.path.splitext(name)[1].lower() in SUPPORTED_EXTENSIONS
            )
        else:
            out.append(item)
    return out


def _main_impl(raw: list[str], as_json: bool) -> int:
    from app.integrated_app import cli_service as svc

    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except SystemExit as exc:
        return EXIT_USAGE_ERROR if exc.code else 0

    cmd = args.command
    if cmd == "transcribe":
        return _remote_or_local(
            args,
            "transcribe",
            as_json,
            lambda server, src, lang, ts, timeout: __import__(
                "app.integrated_app.cli_remote", fromlist=["transcribe"]
            ).transcribe(server, src, language=lang, timestamps=ts, poll_timeout=timeout),
            svc.transcribe,
            (os.path.abspath(args.input), args.language, not args.no_timestamps, args.timeout),
            (args.input,),
            {
                "language": args.language,
                "timestamps": not args.no_timestamps,
                "engine": args.engine,
                "timeout": args.timeout,
            },
        )

    if cmd == "jobs" and args.action == "list":
        return _execute("jobs list", svc.jobs_list, as_json)
    if cmd == "jobs" and args.action == "show":
        return _remote_or_local(
            args,
            "jobs show",
            as_json,
            lambda server, jid: __import__(
                "app.integrated_app.cli_remote", fromlist=["jobs_show"]
            ).jobs_show(server, jid),
            svc.jobs_show,
            (args.job_id,),
            (args.job_id,),
        )
    if cmd == "jobs" and args.action == "cancel":
        return _remote_or_local(
            args,
            "jobs cancel",
            as_json,
            lambda server, jid: __import__(
                "app.integrated_app.cli_remote", fromlist=["jobs_cancel"]
            ).jobs_cancel(server, jid),
            svc.jobs_cancel,
            (args.job_id,),
            (args.job_id,),
        )

    if cmd == "segments" and args.action == "edit":
        try:
            import json

            edits = json.loads(args.edits)
            if not isinstance(edits, list):
                raise ValueError("--edits 必须是 JSON 数组")
        except ValueError as exc:
            return emit(Result.failure(str(exc), "USAGE_ERROR", "segments edit"), as_json)
        return _remote_or_local(
            args,
            "segments edit",
            as_json,
            lambda server, jid, ed: __import__(
                "app.integrated_app.cli_remote", fromlist=["segments_edit"]
            ).segments_edit(server, jid, ed),
            svc.segments_edit,
            (args.job_id, edits),
            (args.job_id, edits),
        )

    if cmd == "export":
        return _remote_or_local(
            args,
            "export",
            as_json,
            lambda server, jid, fmt, out: __import__(
                "app.integrated_app.cli_remote", fromlist=["export"]
            ).export(server, jid, fmt, out),
            svc.export,
            (args.job_id, args.format, args.output_dir),
            (args.job_id,),
            {"fmt": args.format, "output_dir": args.output_dir},
        )

    if cmd == "batch":
        inputs = _expand_inputs(args.input)
        if not inputs:
            return emit(Result.failure("输入为空", "USAGE_ERROR", "batch"), as_json)
        return _execute(
            "batch",
            svc.batch,
            as_json,
            inputs,
            language=args.language,
            timestamps=not args.no_timestamps,
            engine=args.engine,
            formats=args.format,
            output_dir=args.output_dir,
        )

    if cmd == "models" and args.action == "list":
        return _execute("models list", svc.models_list, as_json)
    if cmd in ("models", "model") and args.action in ("show", "info"):
        return _execute(f"{cmd} {args.action}", svc.models_show, as_json, args.key)
    if cmd == "model" and args.action == "load":
        return emit(
            Result.success_result(
                {
                    "message": "CLI 每次调用为独立进程，模型按需懒加载，load 不跨命令保持；"
                    "需要复用请使用 --server 或常驻 CLI 快照。",
                    "persistent": False,
                },
                "model load",
            ),
            as_json,
        )
    if cmd == "engines":
        return _execute("engines", svc.engines, as_json)
    if cmd == "download" and args.action == "models":
        targets = ["asr", "aligner"] if args.target == "all" else [args.target]
        return _execute("download models", svc.download, as_json, targets, args.endpoint)
    if cmd == "serve":
        return _execute("serve", svc.serve, as_json, args.host, args.port)
    if cmd == "system" and args.action == "status":
        return _execute("system status", svc.system_status, as_json)
    if (cmd == "system" and args.action == "config") or (cmd == "config" and args.action == "show"):
        return _execute("config show", svc.config_show, as_json)

    parser.print_help()
    return EXIT_USAGE_ERROR


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    meta = handle_meta_command(raw, build_parser(), prog="subtitle")
    if meta is not None:
        return meta
    as_json = "--json" in raw
    if as_json:
        raw = [a for a in raw if a != "--json"]
        # 必须在导入 cli_service / qwen-asr 之前隔离 stdout
        if not any(a in ("-h", "--help") for a in raw):
            begin_json_mode()
    try:
        return _main_impl(raw, as_json)
    finally:
        if as_json:
            end_json_mode()


if __name__ == "__main__":
    sys.exit(main())
