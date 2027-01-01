"""CLI 输出契约：Result 信封、Human/JSON 双输出、退出码语义。

JSON 模式必须在导入 qwen-asr / torch 之前调用 `begin_json_mode()`：
这些依赖（及部分 vendored 代码）在 import 期 print，会污染 stdout 的 JSON 流。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, TextIO

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_USAGE_ERROR = 2
EXIT_NOT_READY = 3

_CODE_TO_EXIT = {
    "OK": EXIT_OK,
    "USAGE_ERROR": EXIT_USAGE_ERROR,
    "NOT_READY": EXIT_NOT_READY,
    "BUSINESS_ERROR": EXIT_RUNTIME_ERROR,
}

def configure_utf8_stdio() -> None:
    """Windows 管道/重定向下 stdout/stderr 可能是 cp1252，强制 UTF-8 防止中文输出报错。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


_real_stdout: TextIO | None = None


class _StderrProxy:
    """把依赖库的 import 期 print 转到 stderr，保持 stdout 只剩 JSON。"""

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return sys.stderr.fileno()

    def writable(self) -> bool:
        return True

    def writelines(self, lines: Any) -> None:
        sys.stderr.writelines(lines)


def begin_json_mode() -> None:
    global _real_stdout
    if _real_stdout is None:
        _real_stdout = sys.stdout
        sys.stdout = _StderrProxy()  # type: ignore[assignment]


def end_json_mode() -> None:
    global _real_stdout
    if _real_stdout is not None:
        sys.stdout = _real_stdout
        _real_stdout = None


def _out() -> TextIO:
    return _real_stdout or sys.stdout


@dataclass
class Result:
    success: bool
    data: Any = None
    error: str | None = None
    code: str = "OK"
    command: str = ""
    hints: list[str] = field(default_factory=list)

    @classmethod
    def success_result(cls, data: Any, command: str = "") -> "Result":
        return cls(success=True, data=data, command=command, code="OK")

    @classmethod
    def failure(
        cls, error: str, code: str = "BUSINESS_ERROR", command: str = "", hints: list[str] | None = None
    ) -> "Result":
        return cls(success=False, error=error, code=code, command=command, hints=hints or [])

    def exit_code(self) -> int:
        if self.success:
            return EXIT_OK
        return _CODE_TO_EXIT.get(self.code, EXIT_RUNTIME_ERROR)

    def to_payload(self) -> dict:
        payload: dict[str, Any] = {
            "success": self.success,
            "code": self.code,
            "command": self.command,
        }
        if self.success:
            payload["data"] = self.data
        else:
            payload["error"] = self.error
            if self.hints:
                payload["hints"] = self.hints
        return payload


def emit(result: Result, as_json: bool = False) -> int:
    """渲染结果并返回进程退出码。"""
    if as_json:
        print(json.dumps(result.to_payload(), ensure_ascii=False, default=str), file=_out())
    else:
        if result.success:
            label = result.command or "完成"
            print(f"[OK] {label}")
            if isinstance(result.data, dict):
                for key in ("message", "path", "output", "job_id", "status"):
                    if key in result.data:
                        print(f"  {key}: {result.data[key]}")
        else:
            print(f"[ERROR] {result.error}", file=sys.stderr)
            for hint in result.hints:
                print(f"  提示: {hint}", file=sys.stderr)
    return result.exit_code()


__all__ = [
    "EXIT_OK",
    "EXIT_RUNTIME_ERROR",
    "EXIT_USAGE_ERROR",
    "EXIT_NOT_READY",
    "Result",
    "begin_json_mode",
    "emit",
    "end_json_mode",
]
