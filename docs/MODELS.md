# Models

Subtitle-Flash 首版只使用两个 Qwen 官方模型。**权重不入库、不随安装包分发**，
由用户按 README 说明自行下载到 `models/`（已在 `.gitignore` 中排除）。

## 安装版放置位置（%LOCALAPPDATA%）

桌面壳把权重根固定指向 `%LOCALAPPDATA%\Subtitle-Flash\models`（可用环境变量
`SUBTITLE_FLASH_MODELS_DIR` 覆盖），**不要放进安装目录**：

```
%LOCALAPPDATA%\Subtitle-Flash\models\
├─ Qwen3-ASR-0.6B\model.safetensors
└─ Qwen3-ForcedAligner-0.6B\model.safetensors
```

用随包脚本下载（在安装目录执行）：

```powershell
& "$env:LOCALAPPDATA\Programs\Subtitle-Flash\app\runtime\python.exe" `
  "$env:LOCALAPPDATA\Programs\Subtitle-Flash\app\scripts\download_models.py" `
  --models-dir "$env:LOCALAPPDATA\Subtitle-Flash\models"
```

也可手动从 Hugging Face / ModelScope 下载同名 `model.safetensors`，按上表校验字节数与 SHA256。
运行时在 ASR / ForcedAligner 加载前再次校验字节数与 SHA256；同尺寸但哈希错误的文件会硬停，
不会进入模型加载。状态检查按 `path/size/mtime_ns` 缓存校验结论，避免每次 `/api/config` 重复读取约 1.8 GB 权重。
页面顶部 `NOT_READY` 横幅与「打开模型目录」按钮显示的就是该目录。

## 1. Qwen3-ASR-0.6B（语音识别）

| 项目 | 值 |
|---|---|
| Hugging Face | https://huggingface.co/Qwen/Qwen3-ASR-0.6B |
| ModelScope | https://modelscope.cn/models/Qwen/Qwen3-ASR-0.6B |
| 官方代码仓库 | https://github.com/QwenLM/Qwen3-ASR |
| 代码许可 | Apache-2.0 |
| 权重许可 | Apache-2.0（HF 模型卡元数据 `license: apache-2.0`） |
| 权重文件 | `model.safetensors` |
| 字节数 | 1,876,091,704（约 1.747 GiB，BF16） |
| SHA256 | `79d6cbd4c98c7bbffe9db2edac07f56cd6637d0d5944b27f6c2b8353840323ea` |
| 能力 | 中文、英文等 30 种语言 + 22 种中国方言；自动语种识别 |

## 2. Qwen3-ForcedAligner-0.6B（强制对齐 / 时间戳）

| 项目 | 值 |
|---|---|
| Hugging Face | https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B |
| ModelScope | https://modelscope.cn/models/Qwen/Qwen3-ForcedAligner-0.6B |
| 官方代码仓库 | https://github.com/QwenLM/Qwen3-ASR |
| 代码许可 | Apache-2.0 |
| 权重许可 | Apache-2.0 |
| 权重文件 | `model.safetensors` |
| 字节数 | 1,835,544,544（约 1.710 GiB，BF16） |
| SHA256 | `47831d0e82f96b20e9034dba01a075ee06436654719f6a68289e49f1b65ce0e7` |
| 能力 | 词/字级时间戳，单段最长 180 秒，支持 11 种语言（含中英文） |

## 推理后端

- **Windows 原生路径**：`qwen-asr` 官方包的 **transformers backend**（`Qwen3ASRModel.from_pretrained`），
  底层为 PyTorch + Transformers。
- **不使用 vLLM**：vLLM 官方仅支持 Linux（"vLLM does not support Windows natively"），
  因此本项目不把 vLLM 当作 Windows 原生后端。
- ASR 模型按需懒加载并常驻；ForcedAligner 仅在勾选“生成时间戳”时加载，推理后立即释放显存。
- 本文及 README 中的显存数字是特定历史样本、驱动与运行环境下的观测口径，不是所有输入的固定上限。
  任务字段 `vram_gb` 当前取 PyTorch `torch.cuda.max_memory_allocated()` 的进程峰值统计，
  用于相对观测，不能视为模型显存硬上限或跨任务重置值。

## 输入解码边界（R5-A 契约测试）

- 所有输入最终统一为 **16 kHz、单声道、float32**：WAV 用 soundfile 直接读取并按需线性重采样；
  MP3/MP4/M4A/MKV/MOV/WEBM 经本机 FFmpeg `-vn -ac 1 -ar 16000 -c:a pcm_s16le` 提取，视频流丢弃。
- 本机 FFmpeg 缺失时抛出 `FfmpegMissingError`，任务状态为 `ERROR`，不会静默跳过或伪造成功。
- 合成契约测试（`tests/test_video_decode.py`）只证明**解码路径**：1.5 s H.264 + AAC 立体声
  44.1/48 kHz 的 MP4/MKV → 16 kHz PCM_16 单声道；不代表真实影视/录屏视频的全部鲁棒性。
- 长音频契约测试（`tests/test_long_audio.py`）使用 95 s 合成音与 `FakeTranscriber`，只证明 30 s
  分块、重试时间偏移、进度、协作取消与最多 2 次有界重试；**不代表真实 ASR 在长音频上的识别质量**。
- 浏览器脚本的语言选项（`--language auto|zh|en`）通过准备阶段与 API 契约验证；真实多语种识别
  质量仍需逐语言真实权重回归（本轮只实测中文与英文短样本）。

## 明确不使用的模型

- SenseVoiceSmall（许可冲突未解决，且本轮用户授权只覆盖两个 Qwen 模型）。
- Qwen3-ASR-1.7B（超出首版授权范围）。
