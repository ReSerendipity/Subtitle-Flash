"""Subtitle-Flash 浏览器真实链路验收脚本。

阶段 A（--prepare-only）只验证 NOT_READY 页面语义、语言下拉（auto/zh/en）与文件选择，
不触发上传/任务；真实阶段按 --language 转写、编辑 segment、导出 SRT 并校验文件名与内容。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

PROJECT = "Subtitle-Flash"
DEFAULT_PORT = 8873
VIEWPORT = {"width": 1440, "height": 1000}
CJK = re.compile(r"[\u4e00-\u9fff]")
LATIN = re.compile(r"[A-Za-z]")
SRT_TIME = re.compile(r"\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}")
SUPPORTED_INPUT_SUFFIXES = {".wav", ".mp3", ".mp4", ".m4a", ".mkv", ".mov", ".webm"}
LANGUAGE_CHOICES = ("auto", "zh", "en")


def text_matches_language(text: str, language: str) -> bool:
    if not (text or "").strip():
        return False
    if language == "zh":
        return bool(CJK.search(text))
    if language == "en":
        return bool(LATIN.search(text))
    return True


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Subtitle-Flash 浏览器验收（--prepare-only 只验证 NOT_READY 语义）"
    )
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{DEFAULT_PORT}")
    parser.add_argument("--input", default="assets/samples/zh_16k.wav")
    parser.add_argument(
        "--language",
        choices=LANGUAGE_CHOICES,
        default="zh",
        help="转写语言；准备阶段只校验下拉选项与选中值（英文样例用 --input assets/samples/en_16k.wav --language en）",
    )
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--timeout", type=float, default=900.0, help="秒；默认 900")
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="只验证页面状态、文件选择与按钮禁用语义，禁止上传与创建任务",
    )
    return parser.parse_args(argv)


def write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def validate_screenshot(path: Path, viewport: dict) -> dict:
    from PIL import Image, ImageStat

    image = Image.open(path).convert("RGB")
    stat = ImageStat.Stat(image)
    stddev = sum(stat.stddev) / 3.0
    ok = image.size == (viewport["width"], viewport["height"]) and stddev > 3.0
    return {"file": path.name, "size": list(image.size), "stddev": round(stddev, 2), "ok": ok}


def validate_srt(text: str, marker: str) -> dict:
    lines = [line.strip() for line in text.splitlines()]
    indexes = [line for line in lines if line.isdigit()]
    timecodes = SRT_TIME.findall(text)
    text_lines = [line for line in lines if CJK.search(line)]
    return {
        "lines": len(lines),
        "index_lines": len(indexes),
        "timecodes": len(timecodes),
        "cjk_lines": len(text_lines),
        "has_marker": marker in text,
        "ok": bool(indexes) and bool(timecodes) and bool(text_lines) and marker in text,
    }


def main(argv=None) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    port = urlparse(base).port

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.is_file():
        print(f"[blocked] 样本不存在：{input_path}", file=sys.stderr)
        return 2
    if input_path.suffix.lower() not in SUPPORTED_INPUT_SUFFIXES:
        print(
            f"[blocked] 不支持的输入格式：{input_path.suffix or '(无扩展名)'}；"
            f"支持 {', '.join(sorted(SUPPORTED_INPUT_SUFFIXES))}",
            file=sys.stderr,
        )
        return 2

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    prefix = "browser-prep" if args.prepare_only else "browser-real"
    out_dir = Path(args.output_dir) if args.output_dir else Path("results") / f"{prefix}-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print(f"[blocked] Playwright 不可用：{exc}", file=sys.stderr)
        return 2

    marker = "验收编辑标记"
    started = now_iso()
    t0 = time.time()
    checks = {
        "engine_ready": False,
        "engine_not_ready": False,
        "notready_badge": False,
        "weights_absent_in_prepare": False,
        "weights_present_in_real": False,
        "ffmpeg_available": False,
        "file_selected": False,
        "language_options_present": False,
        "language_selected": False,
        "transcribe_disabled_in_not_ready": False,
        "no_upload_or_job": False,
        "no_third_party_requests": False,
        "screenshots_valid": False,
        "job_done": False,
        "segments_rendered": False,
        "segments_chinese": False,
        "segments_language_match": False,
        "edit_applied": False,
        "srt_downloaded": False,
        "srt_filename_ok": False,
        "srt_content_valid": False,
        "player_ready": False,
        "no_demo": False,
    }
    console_lines: list[str] = []
    page_errors: list[str] = []
    network: list[dict] = []
    screenshots: list[dict] = []
    artifacts: dict = {}
    status_payload: dict = {}
    error_msg = ""

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge", headless=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 无法启动系统 Edge：{exc}", file=sys.stderr)
            return 2

        ctx = browser.new_context(viewport=VIEWPORT, accept_downloads=True, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: console_lines.append(f"[{m.type}] {m.text}"))
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: network.append(
            {"method": r.request.method, "url": r.url, "status": r.status,
             "resource_type": r.request.resource_type}
        ))

        def same_origin(url: str) -> bool:
            p = urlparse(url)
            if p.scheme not in ("http", "https"):
                return True
            return p.hostname in ("127.0.0.1", "localhost", "::1") and p.port == port

        def shot(name: str) -> None:
            path = out_dir / name
            page.screenshot(path=str(path), full_page=False)
            screenshots.append(validate_screenshot(path, VIEWPORT))

        try:
            status_payload = ctx.request.get(f"{base}/api/config", timeout=30_000).json()
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 配置端点不可用：{exc}", file=sys.stderr)
            browser.close()
            return 2

        state = status_payload.get("engine_state")
        present = [m.get("present") for m in status_payload.get("models", [])]
        checks["engine_ready"] = state == "READY"
        checks["engine_not_ready"] = state == "NOT_READY"
        checks["ffmpeg_available"] = bool(status_payload.get("ffmpeg_available"))
        checks["weights_present_in_real"] = bool(present) and all(present)
        checks["weights_absent_in_prepare"] = bool(present) and not any(present)

        if args.prepare_only:
            if state != "NOT_READY":
                error_msg = f"准备阶段要求 NOT_READY 开发模式，但 /api/config 返回 {state}"
            if any(present):
                error_msg = error_msg or "准备阶段权重仍被判定为存在，无法证明 NOT_READY 语义"
        else:
            if state != "READY" or not all(present):
                print(f"[blocked] 真实阶段要求 READY 且权重齐全，当前 {state} / {present}", file=sys.stderr)
                browser.close()
                return 2

        page.goto(base + "/", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_function(
            "document.getElementById('engineBadge').textContent !== 'NOT_READY'"
            " || document.getElementById('configBox').textContent.length > 0",
            timeout=30_000,
        )
        page.wait_for_function(
            "document.getElementById('configBox').textContent.indexOf('引擎') !== -1",
            timeout=30_000,
        )
        layout = page.evaluate(
            "(() => { const m = document.querySelector('main'); const r = m ? m.getBoundingClientRect() : null;"
            " return { title: document.title, scrollWidth: document.documentElement.scrollWidth,"
            " innerWidth: window.innerWidth, mainWidth: r ? r.width : 0, mainHeight: r ? r.height : 0,"
            " mainRight: r ? r.right : 0 }; })()"
        )
        badge_text = page.locator("#engineBadge").inner_text()
        config_text = page.locator("#configBox").inner_text()
        checks["no_demo"] = "DEMO" not in badge_text + config_text
        checks["notready_badge"] = "NOT_READY" in badge_text

        lang_options = page.evaluate(
            "(() => Array.from(document.getElementById('langSelect').options).map(o => o.value))()"
        )
        checks["language_options_present"] = sorted(lang_options) == sorted(LANGUAGE_CHOICES)
        page.select_option("#langSelect", args.language)
        selected_language = page.evaluate("document.getElementById('langSelect').value")
        checks["language_selected"] = selected_language == args.language
        if not checks["language_options_present"]:
            error_msg = error_msg or f"语言下拉选项不完整：{lang_options}"

        if args.prepare_only:
            shot("01-notready.png")
        else:
            shot("01-ready.png")

        page.set_input_files("#fileInput", str(input_path))
        selected_name = page.evaluate(
            "(() => { const f = document.getElementById('fileInput').files;"
            " return f && f.length ? f[0].name : ''; })()"
        )
        checks["file_selected"] = selected_name == input_path.name

        if args.prepare_only:
            checks["transcribe_disabled_in_not_ready"] = page.locator("#transcribeBtn").is_disabled()
            shot("02-file-selected-notready.png")
            posts = [n for n in network if n["method"] == "POST"
                     and ("/api/upload" in n["url"] or "/api/jobs" in n["url"])]
            checks["no_upload_or_job"] = not posts and not page.locator("#errorBox").inner_text().strip()
        else:
            page.select_option("#langSelect", args.language)
            page.click("#transcribeBtn")
            page.wait_for_function(
                "(() => { const b = document.querySelector('#segmentsBox table tbody');"
                " return b && b.querySelectorAll('tr').length > 0; })()",
                timeout=int(args.timeout * 1000),
            )
            checks["job_done"] = True
            row_count = page.evaluate(
                "(() => { const b = document.querySelector('#segmentsBox table tbody');"
                " return b ? b.querySelectorAll('tr').length : 0; })()"
            )
            checks["segments_rendered"] = row_count > 0
            first_text = page.evaluate(
                "(() => { const i = document.querySelector('#segmentsBox input[data-id]');"
                " return i ? i.value : ''; })()"
            )
            checks["segments_chinese"] = bool(CJK.search(first_text or ""))
            checks["segments_language_match"] = text_matches_language(first_text or "", args.language)
            shot("02-segments.png")

            page.wait_for_function(
                "(() => { const p = document.getElementById('player');"
                " return p && p.src && (p.readyState >= 1 || p.duration > 0); })()",
                timeout=60_000,
            )
            checks["player_ready"] = True

            page.fill("#segmentsBox input[data-id]", marker)
            page.click("#applyEditBtn")
            page.wait_for_function(
                "document.getElementById('stage').textContent.indexOf('编辑已保存') !== -1",
                timeout=60_000,
            )
            checks["edit_applied"] = True
            shot("03-edited.png")

            with page.expect_download(timeout=60_000) as download_info:
                page.click("button[data-export=srt]")
            download = download_info.value
            suggested = download.suggested_filename or ""
            target = out_dir / (suggested or "export.srt")
            download.save_as(str(target))
            text = target.read_text(encoding="utf-8", errors="replace")
            srt = validate_srt(text, marker)
            checks["srt_downloaded"] = target.stat().st_size > 0
            checks["srt_filename_ok"] = (
                suggested.lower().endswith(".srt") and Path(suggested).stem == input_path.stem
            )
            checks["srt_content_valid"] = srt["ok"]
            artifacts = {"file": target.name, "download_filename": suggested,
                         "bytes": target.stat().st_size,
                         "sha256": sha256_file(target), "srt": srt,
                         "marker": marker}
            if not srt["ok"]:
                error_msg = error_msg or f"SRT 校验失败：{srt}"
            if not checks["srt_filename_ok"]:
                error_msg = error_msg or f"下载文件名缺少 .srt 或与输入主名不一致：{suggested!r}"
            shot("04-exported.png")

        third_party = [n for n in network if not same_origin(n["url"])]
        checks["no_third_party_requests"] = not third_party
        checks["screenshots_valid"] = all(s["ok"] for s in screenshots) and bool(screenshots)
        if layout["scrollWidth"] > layout["innerWidth"] + 1:
            error_msg = error_msg or "页面存在横向溢出，截图右缘可能被裁切"
        if layout["mainWidth"] <= 0 or layout["mainHeight"] <= 0:
            error_msg = error_msg or "页面主体不可见"

        ctx.close()
        browser.close()

    required = (
        ["engine_not_ready", "notready_badge", "weights_absent_in_prepare", "file_selected",
         "language_options_present", "language_selected",
         "transcribe_disabled_in_not_ready", "no_upload_or_job"]
        if args.prepare_only
        else ["engine_ready", "no_demo", "weights_present_in_real", "ffmpeg_available",
              "file_selected", "language_options_present", "language_selected",
              "job_done", "segments_rendered", "segments_language_match",
              "edit_applied", "srt_downloaded", "srt_filename_ok", "srt_content_valid",
              "player_ready"]
    )
    ok = (
        not error_msg
        and all(checks[key] for key in required)
        and checks["screenshots_valid"]
        and checks["no_third_party_requests"]
    )

    finished = now_iso()
    acceptance = {
        "project": PROJECT,
        "base_url": base,
        "started_at": started,
        "finished_at": finished,
        "prepare_only": bool(args.prepare_only),
        "language": args.language,
        "browser": {"channel": "msedge", "headless": True, "viewport": VIEWPORT},
        "input": {"path": str(input_path), "bytes": input_path.stat().st_size,
                  "sha256": sha256_file(input_path)},
        "checks": checks,
        "artifacts": artifacts,
        "screenshots": screenshots,
        "service_log": "见 console.log 与服务端日志",
        "ok": ok,
        "error": error_msg,
    }
    metrics = {
        "project": PROJECT,
        "mode": "prepare-only" if args.prepare_only else "real",
        "base_url": base,
        "port": port,
        "language": args.language,
        "duration_s": round(time.time() - t0, 2),
        "config_payload": status_payload,
        "badge": badge_text,
        "layout": layout,
        "requests": len(network),
        "third_party_requests": len(third_party),
        "exit_code": 0 if ok else 1,
    }
    write_json(out_dir / "acceptance.json", acceptance)
    write_json(out_dir / "metrics.json", metrics)
    write_json(out_dir / "network.json", network)
    (out_dir / "console.log").write_text("\n".join(console_lines), encoding="utf-8")
    (out_dir / "pageerror.log").write_text("\n".join(page_errors), encoding="utf-8")

    print(f"[{PROJECT}] {'OK' if ok else 'FAIL'} -> {out_dir}")
    for key, value in checks.items():
        print(f"  {key}: {value}")
    if error_msg:
        print(f"  error: {error_msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
