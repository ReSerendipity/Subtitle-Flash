# ADR：Subtitle-Flash CLI 适配与更新路线收敛

- 状态：Accepted（2026-11-26）
- 范围：仅 `C:\Users\Doro\APP\repository\Subtitle-Flash`
- 关联任务书：`04-Subtitle-Flash.md`（六项目改造提示词）

## 1. 背景与功能盘点

### 1.1 现状（源码复核，2026-11-26）

| 维度 | 实测结论 |
|---|---|
| 后端 | FastAPI ASGI `subtitle_flash.server:app`；无 Python `__main__`；模块级构造 `ModelCatalog` / `build_engine` / `JobRunner` |
| API | 9 个端点：`GET /`、`GET /api/config`、`GET /api/uploads/{name}`、`POST /api/upload`、`POST /api/jobs`、`GET /api/jobs/{id}`、`POST /api/jobs/{id}/cancel`、`PUT /api/jobs/{id}/segments`、`GET /api/jobs/{id}/export`；**无 `/v1`** |
| 引擎 | `QwenTranscriber`（懒加载 ASR 常驻；Aligner 每次对齐加载后立即释放）+ `FakeTranscriber`（测试用）；`build_engine` 二选一 |
| 权重 | `models/Qwen3-ASR-0.6B/model.safetensors`（1,876,091,704 B）+ `models/Qwen3-ForcedAligner-0.6B/model.safetensors`（1,835,544,544 B）；**不入包**，安装态落 `%LOCALAPPDATA%\Subtitle-Flash\models` |
| FFmpeg | `find_ffmpeg()` 三级解析；缺 FFmpeg 时 WAV 仍可用，MP3/MP4 抛 `FfmpegMissingError` |
| 任务 | `JobRunner` 内存态、单 worker、30 s 分块、取消事件；**分块失败即 ERROR，不重试** |
| 测试 | 84 collected，基线 `82 passed / 2 skipped`（任务书第 2 节写 75 passed，已过时） |
| 桌面壳 | Tauri v2 + Rust；`bundle.active=true`、NSIS `installMode=currentUser`，但 `targets=[]`、`windows=[]`；**全仓无 updater 模块、无 updater 插件、无检查更新 UI** |
| 工具链 | Python 3.12.10 / pytest 9.1.1 / cargo 1.100.0 / makensis 3.10 / FFmpeg 9.0.2；ruff、mypy、pre-commit、CI 均缺 |

### 1.2 与任务书第 2 节的差异清单

| 任务书结论 | 实测 | 处理 |
|---|---|---|
| 缺 `scripts/installer/setup.nsi` | 已存在（`bdcd91b`，多分卷外置数据版） | 改为在其上增补 PATH 注册 / shim / 自动重启锚点 |
| 缺 `scripts/desktop_launch.py` | 已存在，且与 Rust `--host/--port` 契约一致 | 不重写，仅补端口文件写入（S3） |
| 缺 `scripts/build_desktop_bundle.ps1` | 已存在，含 cargo 门禁 / staging 冒烟 / SHA256 | 在其上补齐 shim 入 staging |
| `docs/RELEASE_PROFILE.md` 不存在 | 已存在且引用有效 | 补充 CLI / 端口文件 / 更新路线章节 |
| 测试基线 75 passed / 2 skipped | 82 passed / 2 skipped | 以 82 为不得退化的基线 |
| Cargo 无 updater | 不仅无依赖，连 `updater.rs` / 前端入口都不存在 | U 阶段为**新建**而非收敛双路线；不存在需要删除的旧增量路线 |
| 引擎优劣「ASR 懒加载后常驻」 | 属实；但 Aligner 每次加载释放 | S3 收益面按命令分别评估，不夸大 |

### 1.3 三个 argparse 脚本不是产品 CLI

`scripts/{browser_real,download_models,real_test}.py` 是验收/工具脚本：参数是验收开关（如 `--prepare-only`、`--base-url`），输出是人类可读日志或无结构化输出，无 Result 信封 / 退出码语义 / 子命令族 / 机器可读 JSON，无法被 AI agent 稳定编排。产品 CLI 必须是独立入口，走 service layer，所有动作可 `json.loads` 且退出码可判。

## 2. 决策

### D1：CLI 形态 = 服务层直调 + 可选常驻服务复用（双模式混合）

- 新增 `app/integrated_app/`：`cli.py`（解析/派发）、`cli_output.py`（Result/双输出/退出码）、`cli_service.py`（直调 service layer）、`cli_remote.py`（HTTP 复用）。
- 默认直调，行为不退化；`--server` / `SUBTITLE_CLI_SERVER` / 端口文件三级发现，2 s 短探测；`--no-remote` 强制直调。
- 理由：转写类命令需要长驻 ASR；查询/运维类命令直调更简单；远程不可用时全部降级直调。

### D2：输出与退出码契约

- `Result(success/data/error/code/command)` + `emit()` Human/JSON 双渲染；`--json` argv 预提取，任意位置生效。
- `begin_json_mode()` 在导入 qwen-asr / torch 前把 stdout 重定向到 stderr，保证 JSON 流纯净。
- 退出码：0 成功 / 1 运行时错误 / 2 用法错误 / 3 NOT_READY（缺权重 / 缺 FFmpeg）；`sys.exit(main())` 透传。
- 跨进程可见性：CLI 每次调用独立进程，`JobRunner` 内存态不可跨调用。CLI 侧把任务快照落 `data/cli_jobs/<id>.json`（随 `SUBTITLE_FLASH_DATA_DIR`），`jobs` / `segments` / `export` 从快照重建，不修改服务端内存态。

### D3：两个前置缺口

- 桌面启动链：`desktop_launch.py` 与 Rust 契约已存在且一致，不重写；S3 在其 `_prepare_environment` 后追加端口文件写入。
- 安装器：`setup.nsi` 已存在；S1 增补 `StrFunc.nsh`、`AddToUserPath` / `un.RemoveFromUserPath`（HKCU `Environment\Path` + `WM_SETTINGCHANGE`）、`subtitle.cmd` 复制、CLI 开始菜单快捷方式（`$SYSDIR\cmd.exe`）、`/RELAUNCH` 重启锚点（U）。
- `tauri.conf.json`：`app.windows` 补一个主窗口定义，`bundle.targets` 填 `["nsis"]`；保持 `installMode=currentUser`。

### D4：S3 收益面（如实）

| 命令 | 走 HTTP 是否真复用 | 说明 |
|---|---|---|
| `transcribe` / `batch` | 是（ASR 常驻） | 省掉每次 3.7 GB ASR 加载；Aligner 仍每次加载释放，**不宣称这部分提速** |
| `jobs` / `segments` / `export` | 部分 | 服务端内存任务可直接查；CLI 自身快照用于跨进程；HTTP 失败即降级 |
| `models` / `config` / `model` / `engines` / `download` / `system` | 否 | 直调，避免无意义 HTTP |

KPI 以墙钟时间与日志计数（ASR "自动加载" 计数为 0）为准；GPU 占用会让绝对数字失真，必须注明测量条件。

**实测记录（2026-11-26，RTX 5070 Ti Laptop 12GB，torch 2.11.0+cu128，bfloat16，11.40 s 中文 WAV，
服务由 `scripts/desktop_launch.py --port 8899` 启动，`--language zh`）：**

| 用例 | 墙钟 | 退出码 | 说明 |
|---|---|---|---|
| HTTP 第 1 次 | 111.51 s | 0 | 服务端首次 `ensure_asr()`，日志出现 1 次「自动加载 ASR 权重」 |
| HTTP 第 2 次 | 22.05 s | 0 | **日志「自动加载」仍为 1 次（新增 0 次）**，证明真复用；相对首次约 5.1× |
| 直调 | 115.12 s | 0 | 独立进程重新加载权重，与 HTTP 首次同量级 |

测量条件：本机同一 GPU，无其它 GPU 任务并发；绝对数字受模型加载磁盘缓存影响，
结论只取「第二次调用显著更快 + 加载日志计数未增加」这一相对证据。
Aligner 每次对齐仍加载并释放，未宣称这部分提速。

端口文件写 `data/.server_port`（纯数字，原子替换）；优雅退出时仅清理本进程写入的值，
强制 kill 会留陈旧文件——CLI 的 2 s 探测会失败并降级直调，行为不退化。

### D5：更新路线 = 单一完整包

- 现状**没有第二条路线**（无 updater 插件、无增量资产、无检查更新 UI），因此不是"删旧路线"，而是"直接建单一路线"。
- 官网下载与客户端检查更新取同一套完整资产集：唯一 `Subtitle-Flash-Setup-v{version}.exe`
  + `Subtitle-Flash-Data.7z.001..NNN` + `SHA256SUMS`（三者同 Release 发布，Setup 与分卷同目录使用）。
- 权重不入包（1.8 GB × 2）；按应用内下载管理器口径，`docs/RELEASE_PROFILE.md` 写清契约。维护成本 > 流量成本，不为省流量引入双路线。
- 自更新七步的第 7 步由 NSIS 承担：Rust 下载完整资产集并逐文件校验 → 追加 `/S /RELAUNCH` 启动安装器 → 发 `update-installing` 事件 → 有序退出 → 安装段末尾 `Exec` 拉起主程序。
- R5 修正（2026-11-27）：客户端此前只取 Setup，缺数据分卷会被 NSIS 直接 Abort。现改为完整资产集：
  缺 Setup / 缺 `.001` / 卷号不连续 / 缺 `SHA256SUMS` 显式失败；全部资产流式落盘
  `%LOCALAPPDATA%\Subtitle-Flash\updates\<version>` 并按清单校验后才启动安装器；
  CI `verify-relaunch.yml` 同步下载全部分卷并全量校验哈希。
- 三层验收：L1 `tests/test_update_contract.py` 全过；L2 本机 makensis 3.10 实编译主安装器
  退出码 0 无警告，另用最小 NSIS 探针 `/S /RELAUNCH` 实跑后标记文件生成（安装器退出码 0）；
  L3 `.github/workflows/verify-relaunch.yml` 已就绪但**未跑**——本机无真实 Release 资产/tag，
  按纪律标为待办而非声称通过。

### D6：引擎阻塞修复

- 分派表：`build_engine` 增加显式 `engine` 注册表，`--engine` choices 与注册表一致，CLI / service / remote 三处同步。
- NOT_READY / 缺 FFmpeg：CLI 映射退出码 3 + 修复指引（模型目录、FFmpeg 安装命令）。
- 分块失败：实现**有界重试**（默认最多 2 次，仅对可恢复的 `Exception` 且非 `AudioError` / `JobCancelled`），保留最长/最完整结果；保留 `JobRunner(max_retries=0)` 关闭开关供既有"不重试"契约测试使用，避免无声破坏既有行为。
- 字幕质量先人眼定性再数值回归；真实长音频冒烟记录时长 / 墙钟 / 显存 / 日志计数。

**S4 实测（2026-11-26，真实 Qwen 权重，RTX 5070 Ti Laptop 12GB）：**
把已验证的 11.40 s 中文样本按 0.3 s 静音拼接为 34.802 s（预期 2 个 30 s 分块），
`subtitle transcribe --engine qwen --no-remote` 退出码 0，`status=DONE`，
`word_count=117`、`segment_count=9`、`vram_gb=3.661`、`retries=0`，墙钟 672.75 s。
分段文本按「大家好欢迎使用字幕精简版…希望结果准确」重复三次，与合成素材的三次重复
一一对应，末段时间 34.08 s 覆盖整段音频；**人眼定性通过**（非自然长语音，不能据此宣称
真实影视长音频的字幕质量，只验证分块/时间戳/文本链路稳定）。原始记录见本机
`D:\R5Build\Subtitle-Flash\s4-smoke\real-long-smoke.json`。

## 3. 分阶段决策记录

| 阶段 | 决策 | 关键理由 |
|---|---|---|
| S1 | 在既有安装器上增量改，不重写；shim ASCII-only；PATH 增删算法用 Python 边界测试模拟 | NSIS 编译期与 .cmd 调用在工具环境受限，静态+模拟可覆盖 |
| S2 | ADR 先行；Result 信封为地基；任务快照落磁盘实现跨进程 | 每命令独立进程是硬约束 |
| S3 | 先实测端点契约再设计；端口文件由桌面壳写入 `data/.server_port` | 任务书基线"无端口文件"属实 |
| S4 | 重试有界且可关闭；根因优先，不打表面补丁 | 既有测试明确断言"失败不重试"，需显式契约迁移 |
| U | 自写 updater 模块（不引入 tauri-plugin-updater 的签名/pubkey 体系）；单一完整包 | 与家族其他项目一致，避免签名密钥管理成本 |
