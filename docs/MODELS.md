# Models

Subtitle-Flash 首版只使用两个 Qwen 官方模型。**权重不入库、不随安装包分发**，
由用户按 README 说明自行下载到 `models/`（已在 `.gitignore` 中排除）。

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

## 明确不使用的模型

- SenseVoiceSmall（许可冲突未解决，且本轮用户授权只覆盖两个 Qwen 模型）。
- Qwen3-ASR-1.7B（超出首版授权范围）。
