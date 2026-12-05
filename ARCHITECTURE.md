# 架构 — Subtitle-Flash

> 台账：`delivery=tool`、`lifecycle=active`（`governance/desired-state.json`）。

## 1. 定位

本地中英文语音转字幕工作台：用 Qwen3-ASR-0.6B 转写，并用 Qwen3-ForcedAligner-0.6B 生成词级时间戳；支持上传、分段编辑和 SRT/VTT/ASS/TXT/JSON 导出。它不接入 SenseVoiceSmall、不使用 vLLM，也不是云端转写或影视翻译平台。

## 2. 组件与依赖方向

```text
desktop/src-tauri → scripts/desktop_launch.py
  → src/subtitle_flash/server.py 或 app/integrated_app/cli.py
  → jobs.py + audio.py + engine.py + formats.py
  → 本地 Qwen/Transformers 运行时与 FFmpeg
```

| 组件 | 目录/入口 | 职责 | 入库 |
|---|---|---|---|
| 核心服务 | `src/subtitle_flash/` | FastAPI、音频探测/解码、任务重试取消、Qwen 引擎和字幕格式 | 是 |
| CLI | `app/integrated_app/` | 转写、任务、编辑、导出、批量和服务复用；跨进程任务快照 | 是 |
| Web UI | `static/` | 上传、语言选择、段落编辑、播放定位和导出 | 是 |
| 配置与样例 | `config/models.json`、`assets/samples/` | 模型清单/校验信息和公开测试音频 | 是；用户模型否 |
| 桌面与打包 | `desktop/`、`scripts/installer/`、`scripts/assemble_desktop_staging.ps1` | Tauri 壳、随包 FFmpeg/runtime、NSIS 与 PATH | 是 |
| 模型与运行数据 | `models/`、`data/uploads|jobs|cli_jobs/`、`results/` | 权重、上传、任务快照和导出 | 否 |

Web/CLI 依赖任务与格式层，任务层调用 `audio.py` 和 `engine.py`；模型目录只读，`SUBTITLE_FLASH_DATA_DIR` 指向的上传/任务目录可写。CLI 快照位于 `data/cli_jobs/<id>.json`，与服务进程内任务注册表不是同一存储。

## 3. 数据流

1. **输入**：`server.py` 保存上传到 `data/uploads/`；`audio.py` 用 FFmpeg/FFprobe 探测时长和声道，并解码为 16 kHz 单声道 PCM。WAV 等可直接处理，缺 FFmpeg 时给出明确错误。
2. **处理**：`jobs.py` 以单 worker 串行执行，长音频由引擎按 30 秒分块并叠加绝对时间戳；瞬时失败有界重试。`engine.py` 懒加载 ASR，ForcedAligner 仅在需要词级时间戳时加载，对齐后释放。取消在分块/协作边界生效，不声称中断正在执行的 native 前向。
3. **输出/持久化**：`formats.py` 排序、夹紧、去空和重编号，渲染 SRT/VTT/ASS/TXT/JSON；API 提供导出，CLI 将任务快照写入 `data/cli_jobs/`，批量导出到 `-o` 目录并做回读一致性检查。

## 4. 外部依赖

| 依赖 | 用途 | 缺失或不可用时的行为 |
|---|---|---|
| Python、FastAPI/Uvicorn、Pydantic | HTTP 服务与任务接口 | 缺失则无法启动；坏音频/参数返回明确错误 |
| torch、Transformers、qwen-asr 与两套 Qwen 权重 | 真实转写和强制对齐 | 权重/依赖缺失为 `NOT_READY` 或引擎错误，CLI 退出码 3；`--engine fake` 只用于契约测试并明确不产出真实字幕 |
| FFmpeg + FFprobe | 视频/音频探测与解码 | `/api/config` 报告不可用；需要解码的任务明确失败，构建时可用 `-FfmpegBin` 或 `SUBTITLE_FLASH_FFMPEG_BIN` 指定 |
| Tauri/Rust/Node、NSIS、独立 7za | 桌面打包与安装 | 仅影响构建；7za 按显式参数、`SUBTITLE_FLASH_7ZA`、本仓或系统路径查找，缺失清晰失败，不依赖任何兄弟仓 |

## 5. 边界与非目标

- 不做说话人分离、翻译、云转写、多任务 GPU 并发或任意视频容器的完整兼容承诺；真实长音频、多语种和复杂视频的未测范围以 README 为准。
- 不把模型权重、上传的音视频、`data/`、`results/`、缓存、虚拟环境或 `local/` 私有文件入库。
- 不与兄弟仓共享模型目录、FFmpeg、7za 或任务存储；安装包内的 runtime/FFmpeg 属于本仓产品负载。

## 6. 变更影响面

| 改什么 | 必须同步 | 由谁校验 |
|---|---|---|
| 模型 id、权重布局/哈希、引擎参数 | `config/models.json`、`engine.py`、`scripts/download_models.py`、`docs/MODELS.md` 与下载/引擎测试 | 维护者；真实模型回归另行执行 |
| 分块、重试、取消或任务快照 | `jobs.py`、`engine.py`、`app/integrated_app/cli_service.py`、API/CLI 测试 | 维护者 |
| 字幕格式或时间码 | `formats.py`、导出端点、CLI 批量 `contract_check` 与格式测试 | 维护者 |
| 音频/FFmpeg 行为 | `audio.py`、`scripts/build_desktop_bundle.ps1`、安装包 FFmpeg 布局和音视频测试 | 维护者 |
| 版本、入口、打包源 | `pyproject.toml`、`src/subtitle_flash/__init__.py`、桌面三件套、staging/NSIS 和 installer 测试 | 维护者 |
