# Subtitle-Flash

本地中文/英文语音转字幕工作台。首版只使用两个 Qwen 官方模型：
**Qwen3-ASR-0.6B**（语音识别）+ **Qwen3-ForcedAligner-0.6B**（词级时间戳）。
不接入 SenseVoiceSmall，不使用 vLLM（Windows 原生走 Transformers 后端）。

> 状态：源码、真实权重与浏览器真实链路均在本机验证。中英文转写与 ForcedAligner 时间戳已在
> RTX 5070 Ti Laptop 12GB 实测；Edge 真实页面已完成上传 → 转写 → 编辑 → 导出 SRT → 播放器闭环。
> 详见 `docs/MODELS.md` 与阶段报告。

## 功能

- 导入 WAV / MP3 / MP4 等；视频用本地 FFmpeg 提取音频，缺 FFmpeg 会明确报错。
- 中文 / 英文转写（可选自动语种检测），输出 **SRT / VTT / TXT / JSON**。
- 时间段列表、文本编辑、点击播放定位、编辑后重新导出。
- 长音频按 30 秒分块，显示进度，支持取消。
- 无权重时界面明确显示 `NOT_READY`；有权重后显示真实 `READY / LOADING / ERROR`。
- ASR 模型按需懒加载；ForcedAligner 仅在需要时间戳时加载，推理后立即释放显存。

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

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q                    # 假引擎/格式/音频分支
$env:SUBTITLE_FLASH_REAL="1"; .\.venv\Scripts\python.exe -m pytest -q -m real   # 真实 Qwen
```

### 浏览器验收（`scripts/browser_real.py`）

```powershell
$PY = "<装有 Playwright 的 Python>"                     # 复用本机已有解释器，不下载浏览器二进制

# 准备阶段：仅验证 NOT_READY 语义与文件选择，禁止上传与创建任务
& $PY scripts\browser_real.py --prepare-only --base-url http://127.0.0.1:8873

# 真实阶段：服务已启动且 /api/config 为 READY
& $PY scripts\browser_real.py --base-url http://127.0.0.1:8873 `
  --input assets\samples\zh_16k.wav --output-dir results\browser-real-<YYYYMMDD-HHMMSS>
```

- 固定系统 Edge（Playwright `channel="msedge"`）、headless、viewport 1440×1000，只访问 `127.0.0.1`。
- 真实阶段强制 `no_demo`，并逐项断言：页面 READY、上传、转写完成、段落渲染、编辑标记进入导出 SRT、播放器可播放。
- 产物：阶段截图、`acceptance.json`（`ok=true`）、`metrics.json`、`network.json`、`console.log`、`pageerror.log`；`results/` 不入库。

## 真实测试结果（本机 RTX 5070 Ti Laptop 12GB / torch 2.11.0+cu128 / bfloat16）

| 用例 | 时长 | 文本命中 | 时间戳范围 | 峰值显存 |
|---|---|---|---|---|
| 中文 WAV | 11.40 s | “字幕精简版”等关键词全部命中 | 0.08–10.64 s | 3.52 GB |
| 英文 WAV | 13.66 s | 关键词命中（品牌词被识别为“Subtitle Light”） | 0.08–12.96 s | 3.54 GB |

未覆盖边界：其他 28 种语言/方言、超过数小时的长音频、并发多任务。
命令与原始输出见阶段报告 `phase-b.md`（项目外 orchestrator reports 目录）。

## 许可

- 项目代码：Apache-2.0（见 `LICENSE`）。
- 模型权重：Qwen3-ASR-0.6B 与 Qwen3-ForcedAligner-0.6B 均为 Apache-2.0，**不随项目分发**，
  归属与许可声明见 `NOTICE` / `THIRD_PARTY_NOTICES` / `docs/MODELS.md`。
