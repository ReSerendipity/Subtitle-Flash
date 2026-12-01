# Subtitle-Flash 对内维护说明

> 本文件记录维护者、运行时、版本与验收边界；对外入口见根 `README.md`。

## 项目定位与真实状态

- 中文/英文语音转字幕桌面与 Web 工作台。
- 首版固定两个官方引擎：Qwen3-ASR-0.6B、Qwen3-ForcedAligner-0.6B。
- Windows 原生使用 Transformers，不接 vLLM、不接 SenseVoiceSmall。
- 本机 RTX 5070 Ti Laptop 12 GB 已完成中英文真实识别与时间戳链路；
  Edge 浏览器已完成上传、转写、编辑、导出和播放闭环。
- 当前公开测试口径：75 passed / 2 skipped；2 skipped 为真实权重标记测试。

## 目录与数据

- 源码：`src/subtitle_flash/`。
- 集成入口与 CLI：`app/integrated_app/cli.py`。
- 模型下载与实测脚本：`scripts/`。
- 权重：`models/`，不入库。
- 浏览器及真实推理产物：`results/`、项目外报告目录，不入库。
- 用户任务快照：`data/cli_jobs/<id>.json`。
- 桌面壳：`desktop/`；发布检查：`docs/RELEASE_PROFILE.md`。

## 环境与启动

- 开发环境必须隔离，推荐 Python 3.12 与项目内 `.venv/`。
- torch 使用独立 cu128 环境，不继承宿主 site-packages。
- 服务默认回环监听 `127.0.0.1:8765`。
- 缺权重时状态为 NOT_READY；缺 FFmpeg 时视频处理明确报错，不伪造成功。

```powershell
$env:PYTHONPATH="src"
.venv\Scripts\python.exe -m uvicorn subtitle_flash.server:app --host 127.0.0.1 --port 8765
```

## 验证与边界

```powershell
.venv\Scripts\python.exe -m pytest -q
```

- 合成 95 秒音频只覆盖分块契约，不等同真实长音频推理。
- MP4/MKV fake/合成契约与真实模型识别是两类证据。
- R5-A 未覆盖真实长音频、多语种大规模、复杂影视音轨、低信噪比和强噪声。
- 浏览器验收固定系统 Edge，不代表 Firefox 或 Safari 已验收。
- 产品 CLI 与浏览器脚本是两套入口；不要把 pytest 成功等同浏览器真实闭环成功。

## 发布与更新

- 完整包资产为 Setup EXE、数据分卷和 SHA256SUMS，不维护增量更新第二条线。
- 安装器使用 `/S /RELAUNCH`，权重不随包分发。
- 重新设置版本位、CHANGELOG 和桌面壳时要核对 Release Profile，而不是只改根 README。
