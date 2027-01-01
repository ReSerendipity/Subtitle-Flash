# Subtitle-Flash

[![CI](https://github.com/ReSerendipity/Subtitle-Flash/actions/workflows/ci.yml/badge.svg)](https://github.com/ReSerendipity/Subtitle-Flash/actions/workflows/ci.yml) · [![License](https://img.shields.io/github/license/ReSerendipity/Subtitle-Flash)](LICENSE)

> 治理规范：[ReSerendipity/.github/governance](https://github.com/ReSerendipity/.github/tree/main/governance)
> 公开契约：[docs/agent-contract.md](docs/agent-contract.md)

本地中文/英文语音转字幕工作台。首版只使用两个 Qwen 官方模型：
**Qwen3-ASR-0.6B**（语音识别）+ **Qwen3-ForcedAligner-0.6B**（词级时间戳）。
不接入 SenseVoiceSmall，不使用 vLLM（Windows 原生走 Transformers 后端）。

> 状态：源码、真实权重与浏览器真实链路均在本机验证。中英文转写与 ForcedAligner 时间戳已在
> RTX 5070 Ti Laptop 12GB 实测；Edge 真实页面已完成上传 → 转写 → 编辑 → 导出 SRT → 播放器闭环。
> 详见 `docs/MODELS.md` 与阶段报告。R5-A 追加了下载文件名、95 s 长音频、多语种参数与
> MP4/MKV 解码的 fake/合成契约测试，不等同真实模型长音频回归。

## 功能

- 导入 WAV / MP3 / MP4 等；视频用本地 FFmpeg 提取音频，缺 FFmpeg 会明确报错。
- 中文 / 英文转写（可选自动语种检测），输出 **SRT / VTT / ASS / TXT / JSON**；导出响应带
  `Content-Disposition`，下载文件名保留源文件主名与正确后缀（如 `zh_16k.srt`）。
- 时间段列表、文本编辑、点击播放定位、编辑后重新导出。
- 长音频按 30 秒分块，显示进度，支持协作取消；分块瞬时失败默认最多重试 2 次（共 3 次尝试），
  仅非 `AudioError` / `JobCancelled`（含引擎协作取消）的错误才重试；`JobRunner(max_retries=0)` 可关闭。
  取消不承诺中断正在执行的 native 推理，当前调用返回后丢弃结果并生效。
- 无权重时界面明确显示 `NOT_READY`；有权重后显示真实 `READY / LOADING / ERROR`。
- ASR 模型按需懒加载；ForcedAligner 仅在需要时间戳时加载，推理后立即释放显存。

**工作台实拍（2026-12-14，真实运行界面，仓内公开样例音频）**

![中文转写结果：时间段列表、可编辑文本与导出菜单](docs/assets/readme-subtitle-flash-01-zh-transcript-20261214.png)

![英文转写结果：同面板展示英文段时间码与文本](docs/assets/readme-subtitle-flash-02-en-transcript-20261214.png)

*图注：上为中文样例 `zh_16k.wav` 真实转写结果（3 段时间码 + 可编辑文本，顶部为 SRT/VTT/ASS/TXT/JSON 导出菜单与播放器）；下为英文样例 `en_16k.wav` 真实转写结果。画面仅截取右侧结果面板，不含本机路径等可识别元素。*

## 安装（项目内干净隔离环境，不动全局 Python/torch）

```powershell
py -3.12 -m venv .venv                          # 不继承系统 site-packages
.\.venv\Scripts\python.exe -m pip install --index-url https://download.pytorch.org/whl/cu128 "torch==2.11.0+cu128"
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check          # 期望：No broken requirements found.
```

依赖全部装在 `.venv` 内并锁定版本；`pip check` 退出码 0。全局环境不被修改。
（旧版曾用 `--system-site-packages` 复用宿主 torch，会导致宿主 gradio/diffusers 与
transformers 4.57.6 的 `huggingface-hub<1.0` 约束冲突；现改为完全隔离，已废弃该做法。）

## 下载权重（仅这两个官方仓库）

```powershell
$env:HF_ENDPOINT="https://hf-mirror.com"   # 可选：HF 官方地址不可达时使用镜像
.\.venv\Scripts\python.exe scripts\download_models.py
```

脚本通过 `huggingface_hub.snapshot_download` 拉取并逐文件校验字节数与 SHA256：

| 模型 | 文件 | 字节数 | SHA256 |
|---|---|---|---|
| Qwen/Qwen3-ASR-0.6B | model.safetensors | 1,876,091,704 | `79d6cbd4…40323ea` |
| Qwen/Qwen3-ForcedAligner-0.6B | model.safetensors | 1,835,544,544 | `47831d0e…b65ce0e7` |

完整哈希与许可见 `docs/MODELS.md`。权重不入库（`.gitignore` 已排除 `models/`）。

## 启动

```powershell
$env:PYTHONPATH="src"
.\.venv\Scripts\python.exe -m uvicorn subtitle_flash.server:app --host 127.0.0.1 --port 8765
```

浏览器打开 <http://127.0.0.1:8765/>。服务默认只监听 `127.0.0.1`。

## 桌面版（Windows x64，Tauri + NSIS）

- 安装器：`Subtitle-Flash-Setup-v<version>.exe`，与 `Subtitle-Flash-Data.7z.001..NNN`
  放在同一目录后运行（当前用户安装，无需管理员）。
- 安装位置：`%LOCALAPPDATA%\Programs\Subtitle-Flash`；模型权重放
  `%LOCALAPPDATA%\Subtitle-Flash\models\Qwen3-*\model.safetensors`（见 `docs/MODELS.md`）。
- 上传与日志：`%LOCALAPPDATA%\Subtitle-Flash\{data,logs}`，不写安装目录。
- 无权重可启动，页面显示 `NOT_READY`；随包 FFmpeg 支持 MP3/MP4。
- 启动页有「检查更新」：与官网下载同一完整安装包；点「下载并安装」后应用退出、
  `/S /RELAUNCH` 静默安装，装完自动重启（无需手动点图标）。权重不入包，需按
  `docs/MODELS.md` 放置；Release 资产与验收 workflow 见 `docs/RELEASE_PROFILE.md`。
- 发版契约（端口/健康端点/staging/安装/卸载/CLI/更新）见 `docs/RELEASE_PROFILE.md`。

```powershell
# 构建（默认 <仓库根>\build，可用 -BuildRoot 覆盖；含 cargo 门禁与隔离冒烟）
.\scripts\build_desktop_bundle.ps1
# 静默安装 / 卸载
Start-Process .\dist\Subtitle-Flash-Setup-v0.1.0.exe -ArgumentList '/S' -Wait
Start-Process "$env:LOCALAPPDATA\Programs\Subtitle-Flash\uninstall.exe" -ArgumentList '/S' -Wait
```

## 产品 CLI（`subtitle`）

人 / AI agent 可稳定调用的命令行入口，与浏览器验收脚本（`scripts/*.py`）不是一回事。

```powershell
# 开发态：源码直跑
.\.venv\Scripts\python.exe app\integrated_app\cli.py --help
.\.venv\Scripts\python.exe app\integrated_app\cli.py transcribe -i assets\samples\zh_16k.wav `
  --engine fake --no-remote --json

# 安装态：桌面安装包把 <InstallDir> 加入当前用户 PATH，任意目录可用
subtitle models list --json
subtitle jobs list --json
subtitle export <job_id> -f ass -o results\
subtitle batch -i assets\samples\*.wav --engine fake -f all -o results\
```

- 子命令：`transcribe` / `jobs`(list|show|cancel) / `segments edit` / `export` /
  `batch` / `models`(list|show) / `engines` / `model`(info|load) / `download models` /
  `serve` / `system`(status|config) / `config show`。
- 输出：`--json` 可写在任意位置，stdout 只有严格 JSON（依赖库 import 期 print 被隔离到 stderr）；
  人读模式输出 `[OK] / [ERROR]`。退出码：0 成功 / 1 运行时错误 / 2 用法错误 / 3 未就绪。
- 跨进程：CLI 每命令独立进程，任务快照落 `data/cli_jobs/<id>.json`，
  因此 `jobs` / `segments` / `export` 可在后续调用中继续操作同一任务。
- 常驻复用：显式 `--server http://127.0.0.1:<port>` 或环境变量 `SUBTITLE_CLI_SERVER`
  走 HTTP 复用已运行服务；`--no-remote` 强制直调。ASR 模型常驻得到复用，
  ForcedAligner 仍每次对齐加载后释放，这部分不宣称提速。
- 导出：`export -f` 支持 `srt/vtt/ass/txt/json`；`batch -f all` 展开为这五种格式，
  每个成功结果附带 `contract_check`（SRT/VTT/ASS 渲染回读一致性及失败原因），单文件失败不中断整批。
- 缺权重 / 缺 FFmpeg 返回退出码 3 并附修复指引；`--engine fake` 仅用于契约验证，不产出真实字幕。

完整决策与收益面见 `docs/ADR-CLI-AND-UPDATE.md`。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q                    # 假引擎/格式/音频/长音频/视频契约
$env:SUBTITLE_FLASH_REAL="1"; .\.venv\Scripts\python.exe -m pytest -q -m real   # 真实 Qwen
```

格式、API、CLI、更新器静态契约、权重完整性与取消/重试回归均使用 `FakeTranscriber`、
小文件模拟或静态检查；不加载真实权重、不下载、不跑 GPU。真实权重测试仍需显式环境变量开启。

### 覆盖与边界（R5-A）

已由自动化测试覆盖：

- **导出文件名**：SRT/VTT/ASS/TXT/JSON 均返回 `Content-Disposition: attachment`，文件名为源文件主名 +
  正确后缀；中文名用 RFC 5987 `filename*=UTF-8''…` 保留，ASCII 回退为 `subtitle.<ext>`。
- **字幕契约**：共享排序/夹紧/去空/重编号与原始数据校验；ASS 使用厘秒时间码并安全转义文本；
  SRT/VTT/ASS 渲染回读后核对段落数、顺序、文本和时间；CLI `batch -f all` 输出五种格式与 `contract_check`。
- **长音频**：95 s 合成 WAV → 4 个 30 s 分块（30/30/30/5 s），绝对时间戳叠加分块及重试偏移；进度中间态
  单调递增到 1.0；取消丢弃部分结果；瞬时失败最多重试 2 次，持续失败封顶 ERROR，`max_retries=0` 可关闭。
- **多语种参数**：`zh → Chinese`、`en → English`、`auto → None` 的引擎入参映射；浏览器准备阶段
  校验语言下拉 `auto/zh/en` 完整、`--language` 选中值正确、文件选择与 NOT_READY 按钮禁用。
- **视频解码**：本机 FFmpeg 现场生成 1.5 s MP4/MKV（H.264 + AAC 立体声 44.1/48 kHz），验证
  `probe` 读时长/声道，`decode_to_mono_16k` 输出 16 kHz、PCM_16、单声道且丢弃视频流。

未覆盖（需要真实模型/真实素材）：

- 真实 ASR 的长音频（>30 s）推理、真实多语种识别质量、并发多任务（`max_workers=1`）。
- 真实影视/录屏视频：可变帧率、旋转元数据、5.1 声道、字幕烧录、损坏容器/无音轨。
- 其他 28 种语言/方言、数小时级超长音频、低信噪比与强噪声鲁棒性。
- 非 Edge 浏览器通道；真实下载文件名仅在 API 层与真实浏览器阶段断言，准备阶段不触发下载。

### 浏览器验收（`scripts/browser_real.py`）

```powershell
$PY = "<装有 Playwright 的 Python>"                     # 复用本机已有解释器，不下载浏览器二进制

# 准备阶段（中文）：验证 NOT_READY 语义、语言选项与文件选择，禁止上传与创建任务
& $PY scripts\browser_real.py --prepare-only --base-url http://127.0.0.1:8873 `
  --language zh --input assets\samples\zh_16k.wav

# 准备阶段（英文样例）
& $PY scripts\browser_real.py --prepare-only --base-url http://127.0.0.1:8873 `
  --language en --input assets\samples\en_16k.wav

# 真实阶段：服务已启动且 /api/config 为 READY
& $PY scripts\browser_real.py --base-url http://127.0.0.1:8873 `
  --language zh --input assets\samples\zh_16k.wav `
  --output-dir results\browser-real-<YYYYMMDD-HHMMSS>
```

- 固定系统 Edge（Playwright `channel="msedge"`）、headless、viewport 1440×1000，只访问 `127.0.0.1`。
- `--language` 取 `auto|zh|en`；准备阶段断言下拉选项完整且选中值一致，真实阶段按该语言转写并校验
  首段文本语种特征。
- 真实阶段强制 `no_demo`，并逐项断言：页面 READY、上传、转写完成、段落渲染、编辑标记进入导出 SRT、
  下载文件名以 `.srt` 结尾且与输入主名一致、播放器可播放。
- 产物：阶段截图、`acceptance.json`（`ok=true`）、`metrics.json`、`network.json`、`console.log`、`pageerror.log`；`results/` 不入库。

## 真实测试结果（本机 RTX 5070 Ti Laptop 12GB / torch 2.11.0+cu128 / bfloat16）

| 用例 | 时长 | 文本命中 | 时间戳范围 | 峰值显存 |
|---|---|---|---|---|
| 中文 WAV | 11.40 s | “字幕精简版”等关键词全部命中 | 0.08–10.64 s | 3.52 GB |
| 英文 WAV | 13.66 s | 关键词命中（品牌词被识别为“Subtitle Light”） | 0.08–12.96 s | 3.54 GB |

上表只覆盖约 11–14 s 的中/英文真实样本；长音频、多语种与视频解码的契约边界见上文
「覆盖与边界（R5-A）」，真实模型的长音频回归留待 R5-B。命令与原始输出见阶段报告
`phase-b.md`（项目外 orchestrator reports 目录）。

## 许可

- 项目代码：Apache-2.0（见 `LICENSE`）。
- 模型权重：Qwen3-ASR-0.6B 与 Qwen3-ForcedAligner-0.6B 均为 Apache-2.0，**不随项目分发**，
  归属与许可声明见 `NOTICE` / `THIRD_PARTY_NOTICES` / `docs/MODELS.md`。

## English

Subtitle-Flash is a local Chinese/English speech-to-subtitle workbench built on two official Qwen models: Qwen3-ASR-0.6B for recognition and Qwen3-ForcedAligner-0.6B for word-level timestamps. It accepts WAV/MP3/MP4 (via local FFmpeg), transcribes in Chinese or English, and exports SRT/VTT/ASS/TXT/JSON through a FastAPI web UI and a product CLI (`subtitle`). Real transcription and timestamping were verified on an RTX 5070 Ti Laptop (12 GB), and the Edge browser loop covers upload, editing, export, and playback. Weights are pulled on demand from the official Qwen Hugging Face repositories and are not committed or bundled.

![English transcript: per-segment time codes, editable text and export menu](docs/assets/readme-subtitle-flash-02-en-transcript-20261214.png)

*Caption: real transcription of the bundled English sample `en_16k.wav` — three segments with time codes and editable text, plus the SRT/VTT/ASS/TXT/JSON export menu. Screenshot taken on 2026-12-14 from the real running local server.*

## 架构

组件依赖、数据流、外部运行时与变更影响面见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 发布与更新（FAM-07/08/09）

- FAM-07：Release 强制 `SHA256SUMS` + `SHA256SUMS.sig`（SSH Ed25519，`family-release-2026` / `family-release`）。更新器先验签清单，再校验安装包与数据卷；缺签名拒绝更新。发布时执行 `scripts/release/sign_release.ps1`。
- FAM-08：`family_update.ps1` 助手备份 `app/`、等待安装结果，并按 `StartupStore` 记录的端口轮询 `http://127.0.0.1:{port}/api/config`；失败回滚并重启旧版本；NSIS 失败分支写入结果文件。
- FAM-09：内置 `family_licensing.py`，提供 `/license` 与 `/api/license/*`；EULA 接受记录持久化。
