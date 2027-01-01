# Subtitle-Flash 发版档案（RELEASE_PROFILE）

- 版本单一事实源：`pyproject.toml` 的 `version`（当前 `0.1.0`），与 `src/subtitle_flash/__init__.py` 及桌面壳三件套一致，由 `tests/test_desktop_version.py` 守护。
- 平台：Windows x64（Tauri v2 WebView2 + 当前用户 NSIS 安装器）。
- 产品名：`Subtitle-Flash`（安装显示名「Subtitle-Flash 字幕工作台」）。

## 1. 端口与启动入口

| 项 | 契约 |
| --- | --- |
| 默认开发端口 | `127.0.0.1:8765`（`uvicorn subtitle_flash.server:app --port 8765`） |
| 桌面壳端口 | 动态回环：壳用 `TcpListener::bind("127.0.0.1:0")` 预抓空闲端口，再以 `--host 127.0.0.1 --port N` 传给启动脚本；禁止固定端口 |
| 启动入口 | `desktop` 壳 → `app/scripts/desktop_launch.py` → `uvicorn.run(subtitle_flash.server:app)` |
| 端口日志锚点 | `desktop_launch.py` 首行输出 `监听端口: N`，落 `logs/desktop_python_*.log` |
| 浏览器 | 壳不调用 `webbrowser.open`；WebView 即界面。启动脚本不得打开浏览器 |

## 2. 健康与就绪

- 健康端点：`GET /api/config`，HTTP 200 且 JSON 可解析即视为服务就绪（与是否具备权重无关）。
- 字段：`version` / `engine` / `engine_state` / `engine_error` / `ready` / `missing_weights` / `models_dir` / `data_dir` / `ffmpeg` / `ffmpeg_available` / `models`。
- 壳轮询：500ms 间隔、单次 3s 超时、总超时 300s（可用 `SUBTITLE_FLASH_STARTUP_TIMEOUT_SECS` 覆盖，仅测试用）；就绪后导航主窗口到 `http://127.0.0.1:<port>/`。
- 缺权重：服务照常启动，`engine_state=NOT_READY`、`missing_weights` 列出缺失模型；页面顶部 `NOT_READY` 横幅显示 `models_dir` 与 `docs/MODELS.md` 入口；转写按钮禁用，绝不伪造推理。
- 缺 FFmpeg：`ffmpeg_available=false` 时页面显示 `FFmpeg MISSING`；MP3/MP4 导入报 `FfmpegMissingError`，WAV 仍可用。安装包随带 `app/runtime/ffmpeg/bin`，正常安装态应为 `true`。

## 3. runtime 与模型边界

| 层 | 策略 |
| --- | --- |
| Python runtime | 打包 CPython 3.12.10（项目 `.venv` 的 base）+ `.venv\Lib\site-packages`（含 `torch==2.11.0+cu128`、`transformers==4.57.6`、`qwen-asr==0.0.6`）；不重新下载大 wheel |
| FFmpeg | 随包 `app/runtime/ffmpeg/bin/{ffmpeg.exe,ffprobe.exe}`；启动脚本把该目录加入 `PATH` 并注入 `SUBTITLE_FLASH_FFMPEG_DIR` |
| 代码 | 仅归档 git 跟踪代码（`git archive`） + 指定 runtime；排除 `.venv`、`results`、缓存、日志 |
| 模型权重 | `models/Qwen3-ASR-0.6B` 与 `models/Qwen3-ForcedAligner-0.6B` **不入库、不入包**；staging 内 `*.safetensors` 零命中 |
| 权重点 | 安装态 `SUBTITLE_FLASH_MODELS_DIR=%LOCALAPPDATA%\Subtitle-Flash\models`（壳注入，可被外部环境变量覆盖）；用户把两个模型目录放到此根下 |
| 用户数据 | `SUBTITLE_FLASH_DATA_DIR=%LOCALAPPDATA%\Subtitle-Flash\data`（上传落 `data\uploads`）；壳日志 `%LOCALAPPDATA%\Subtitle-Flash\logs`；三者均不写安装目录 |
| 开发态 | 权重回退 `<repo>/models`、数据回退 `<repo>/data`（`.gitignore` 覆盖） |

放置指南：`docs/MODELS.md`（官方地址、SHA256、镜像、许可）；安装后同一文档随包在 `app/docs/MODELS.md`。模型目录结构：

```
%LOCALAPPDATA%\Subtitle-Flash\models\
├─ Qwen3-ASR-0.6B\model.safetensors
└─ Qwen3-ForcedAligner-0.6B\model.safetensors
```

## 4. staging / 安装 / 卸载契约

### staging（`scripts/assemble_desktop_staging.ps1`）

```
<staging>/
├─ Subtitle-Flash.exe         # cargo build --release 产物（仅冒烟/打包用，不入数据卷）
└─ app/                       # 应用根（数据卷内容）
   ├─ scripts/desktop_launch.py scripts/download_models.py scripts/installer/subtitle.cmd
   ├─ src/subtitle_flash/ app/integrated_app/ static/ config/ docs/
   ├─ runtime/python.exe ... runtime/ffmpeg/bin/{ffmpeg,ffprobe}.exe
   └─ pyproject.toml requirements.txt README.md LICENSE NOTICE THIRD_PARTY_NOTICES
```

- staging 根即「安装根」：壳的 `resolve_app_dir()` 认 `<exe_dir>\app\scripts\desktop_launch.py`。
- 归档命令：Windows `System32\tar.exe` 解 `git archive` 的 tar；`pyproject.toml` 必须随包（版本来源）。
- 禁止归档：`models/`、`data/`、`.venv/`、`__pycache__`、`*.pyc`、`*.safetensors`、日志、`.git`。

### 安装（`scripts/installer/setup.nsi`）

- MUI2、`RequestExecutionLevel user`、`InstallDir "$LOCALAPPDATA\Programs\Subtitle-Flash"`，无需管理员。
- **多分卷外置模式**：`Subtitle-Flash-Data.7z.001..NNN` 与 Setup 同目录分发；安装器从 `$EXEDIR` 复制全部分卷到 `$INSTDIR`，用独立 `7za.exe` 解压后删除分卷。缺 `.001` 时静默 Abort（交互模式给出明确提示）。
- 快捷方式：桌面 + 开始菜单；卸载信息写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\Subtitle-Flash`（DisplayName/DisplayVersion/UninstallString/QuietUninstallString/InstallLocation/EstimatedSize）。
- 安装时创建 `%LOCALAPPDATA%\Subtitle-Flash\{models,data\uploads,logs}`，覆盖安装不清理。
- 所有 MessageBox 均有 `IfSilent` 守卫：`/S` 静默安装不弹窗、不挂起。

### 卸载

- 静默 `/S`：默认**保留**用户数据（模型/上传/日志），只删程序目录与快捷方式/注册表。
- 交互卸载：询问「是否保留用户数据」，默认保留；选择删除才移除 `%LOCALAPPDATA%\Subtitle-Flash`。绝不静默删权重。

## 5. 产物

| 文件 | 说明 |
| --- | --- |
| `Subtitle-Flash-Setup-v<version>.exe` | NSIS 当前用户安装器（不含数据卷，需与分卷同目录） |
| `Subtitle-Flash-Data.7z.001..NNN` | 数据卷（`app/` 全量，单卷 ≤1900MB） |
| `SHA256SUMS` | 覆盖 Setup 与全部分卷（LF 行尾，支持 Git Bash `sha256sum -c`） |
| `upload-list.json` | 待上传清单（文件名/字节/SHA256/kind） |

构建根：默认 `<仓库根>/build/`，可用 `-BuildRoot` 覆盖；`cargo-target`、`runtime`、`staging`、`dist`、`tmp`、`smoke` 均位于该目录。

## 6. CLI 与端口文件

- 产品 CLI：`app/integrated_app/{cli,cli_output,cli_service,cli_remote}.py`；安装器把
  `%LOCALAPPDATA%\Programs\Subtitle-Flash` 追加到 HKCU `Environment\Path`（幂等 + `WM_SETTINGCHANGE`），
  任意目录可用 `subtitle ...`；卸载时精确移除该条 Path。
- `subtitle.cmd` 为纯 ASCII shim：用随包 `app\runtime\python.exe` 启动
  `app\app\integrated_app\cli.py`，透传 `%*` 与 `%ERRORLEVEL%`，缺解释器/入口退出码 3。
- CLI 任务快照：`%LOCALAPPDATA%\Subtitle-Flash\data\cli_jobs\<job_id>.json`（每命令独立进程，
  `jobs` / `segments` / `export` 依赖它跨调用可见）。
- 服务发现：`--server` > `SUBTITLE_CLI_SERVER` > `data\.server_port`（纯数字，由
  `scripts/desktop_launch.py` 原子写入，优雅退出时只删本进程写入的值）；2 s 探测，
  不可用/版本不符/端点缺失/非 JSON/超时/认证失败六类全部降级直调。
- 强制 kill 可能留下陈旧 `.server_port`；CLI 探测失败会降级，不影响行为。

## 7. 更新路线（单一完整包）

- 完整安装资产集：唯一 `Subtitle-Flash-Setup-v<version>.exe` + `Subtitle-Flash-Data.7z.001..NNN`
  + `SHA256SUMS`，必须同版本、同 Release 发布。权重不随包，安装后按 `docs/MODELS.md`
  放置到 `%LOCALAPPDATA%\Subtitle-Flash\models`。
- Rust 侧 `desktop/src-tauri/src/updater.rs`：查 GitHub Release（仓库可用
  `SUBTITLE_FLASH_UPDATE_REPO=owner/repo` 覆盖，默认 `ReSerendipity/Subtitle-Flash`），
  只认上述精确资产集（缺 Setup / 缺 `.001` / 卷号不连续 / 缺 `SHA256SUMS` 均显式失败，
  不回退增量 zip 或任意 exe）；全部资产流式下载到 `%LOCALAPPDATA%\Subtitle-Flash\updates\<version>`
  （先写 `.part`，成功后原子改名），再按 `SHA256SUMS` 逐文件校验 Setup 与全部分卷，
  任一缺失或哈希不符即失败且不启动安装器；校验通过才发 `update-progress` / `update-installing`
  → 有序 `exit(0)` → 安装器接管。
- 自写 NSIS 不认 Tauri 的 `/ARGS`：安装段末尾检测 `$CMDLINE` 中的 `/RELAUNCH`，
  `Exec '"$INSTDIR\Subtitle-Flash.exe"'` 完成第 7 步自动重启。
- **无第二条路线**：不引入 `tauri-plugin-updater`，不维护增量 zip / 原子换载 / 回滚产线。
- 验收三层：L1 `tests/test_update_contract.py`（静态契约含完整资产集）；L2 最小 NSIS 探针（本机
  makensis 3.10，`/S /RELAUNCH` 后标记文件生成）；L3 `.github/workflows/verify-relaunch.yml`
  （`workflow_dispatch` 输入 tag，下载 Setup + 全部分卷 + SHA256SUMS 并逐文件校验后实装；
  本机无真实 Release 资产时不声称已跑）。
- 用词：新用户是「全新安装」，老用户重复运行安装包才是「覆盖安装」；Release 历史资产默认不动。

## FAM-07/08/09 状态

发布清单/安装包必须带 SSH Ed25519 分离签名（`family-release-2026`，命名空间 `family-release`），更新器验签失败即拒绝。安装由 `family_update.ps1` 备份并轮询健康接口，失败回滚。许可接受记录由内置 `family_licensing.py` 持久化。权威细节见仓库 README 的「发布与更新（FAM-07/08/09）」。
