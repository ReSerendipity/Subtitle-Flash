#Requires -Version 5.1
<#
.SYNOPSIS
  Subtitle-Flash 桌面版完整构建：runtime → 门禁 → staging → 冒烟 → 数据分卷 → NSIS → SHA256SUMS。

.DESCRIPTION
  所有 target/staging/分卷/临时解包落构建根（默认 <仓库根>\build，可用 -BuildRoot 覆盖）：
    cargo-target\              CARGO_TARGET_DIR
    tmp\                       TEMP/TMP
    runtime\                   base Python + .venv site-packages + 随包 FFmpeg
    staging\                   app\ + 冒烟用壳 exe
    dist\                      Setup / Data 分卷 / SHA256SUMS / upload-list.json
    logs\                      每步构建日志
    smoke\                     冒烟日志与隔离的 models/data/logs

  门禁（可用开关跳过，跳过后报告必须如实标注）：
    cargo test / cargo clippy -D warnings / cargo build --release
    staging 直启 → /api/config → 关窗退出清理
    7z t 回读、Setup ProductVersion、SHA256 校验（LF 行尾）
#>
[CmdletBinding()]
param(
    [string]$Version = '',
    [string]$Root = '',
    [string]$BuildRoot = '',
    [string]$BasePython = '',
    [string]$VenvDir = '',
    [string]$FfmpegBin = '',
    [string]$SevenZipStandalone = '',
    [string]$SourceRef = 'HEAD',
    [string]$MaxPartBytes = '1900MB',
    [int]$Level = 5,
    [switch]$SkipCargoGates,
    [switch]$SkipSmoke,
    [switch]$SkipInstaller,
    [switch]$ReuseRuntime,
    [switch]$KeepStaging
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Convert-ToBytes([string]$Text) {
    if ($Text -match '^\s*(\d+(?:\.\d+)?)\s*(MB|GB|B)?\s*$') {
        $value = [double]$Matches[1]
        switch ($Matches[2]) {
            'GB' { return [long]($value * 1GB) }
            'MB' { return [long]($value * 1MB) }
            default { return [long]$value }
        }
    }
    return [long]$Text
}
function Remove-TreeFast([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = (Resolve-Path -LiteralPath $Path).Path
    if ($full.Length -lt 12) { throw "拒绝删除可疑路径：$full" }
    Invoke-NativeCapture 'cmd' @('/c', "rmdir /s /q `"$full`"") | Out-Null
}
function Invoke-NativeCapture([string]$Exe, [string[]]$Arguments) {
    # Windows PowerShell 5.1 在 ErrorActionPreference=Stop 时会把原生 stderr 当作终止错误
    # （NativeCommandError），cargo/7z/python 正常写 stderr 就会中断整个构建。
    # 仅在本调用内放宽 EAP，退出码仍由调用方严格校验。
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Exe @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ Code = $code; Output = @($output) }
}
function Copy-TreeBulk([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @(), [string[]]$ExcludeFiles = @()) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $roboArgs = @($Source, $Dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1')
    if ($ExcludeDirs.Count -gt 0) { $roboArgs += '/XD'; $roboArgs += $ExcludeDirs }
    if ($ExcludeFiles.Count -gt 0) { $roboArgs += '/XF'; $roboArgs += $ExcludeFiles }
    $r = Invoke-NativeCapture 'robocopy' $roboArgs
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$($r.Output | Select-Object -Last 5)" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}
function Invoke-Logged([string]$Name, [string]$LogDir, [string]$Exe, [string[]]$Arguments) {
    $log = Join-Path $LogDir "$Name.log"
    $r = Invoke-NativeCapture $Exe $Arguments
    $r.Output | Tee-Object -FilePath $log | Out-Null
    return [pscustomobject]@{ Code = $r.Code; Output = @($r.Output) }
}
function Find-Standalone7za([string]$Explicit) {
    $candidates = @(
        $Explicit,
        $env:SUBTITLE_FLASH_7ZA,
        (Join-Path $Root 'scripts\installer\7za.exe'),
        'C:\Program Files\7-Zip\7za.exe',
        'C:\Program Files (x86)\7-Zip\7za.exe'
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return (Resolve-Path -LiteralPath $c).Path }
    }
    throw ('未找到独立版 7za.exe。NSIS 内嵌工具必须是单文件版（7z.exe 依赖 7z.dll，嵌入后会静默失败）；' +
        '请用 -SevenZipStandalone 指定，或把 7za.exe 放到 scripts\installer\。')
}
function Find-FfmpegBin([string]$Explicit) {
    $candidates = @(
        $Explicit,
        $env:SUBTITLE_FLASH_FFMPEG_BIN,
        'C:\ProgramData\chocolatey\lib\ffmpeg\tools\ffmpeg\bin'
    )
    $cmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += (Split-Path -Parent $cmd.Source) }
    foreach ($c in $candidates) {
        if (-not $c) { continue }
        $ffmpeg = Join-Path $c 'ffmpeg.exe'
        $ffprobe = Join-Path $c 'ffprobe.exe'
        if ((Test-Path -LiteralPath $ffmpeg) -and (Test-Path -LiteralPath $ffprobe)) {
            if ((Get-Item -LiteralPath $ffmpeg).Length -lt 1MB) { continue }  # 跳过 chocolatey shim
            return (Resolve-Path -LiteralPath $c).Path
        }
    }
    throw '未找到可随包的 ffmpeg.exe + ffprobe.exe（用 -FfmpegBin 指定 bin 目录）。'
}
function Get-ShellVersion([string]$ExePath) {
    return (Get-Item -LiteralPath $ExePath).VersionInfo.ProductVersion
}
function Write-LfText([string]$Path, [string[]]$Lines) {
    $text = ($Lines -join "`n") + "`n"
    [System.IO.File]::WriteAllText($Path, $text, [System.Text.UTF8Encoding]::new($false))
}

# ---------------------------------------------------------------- 环境 ----
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path
if (-not $VenvDir) { $VenvDir = Join-Path $Root '.venv' }
if (-not $BasePython) {
    $cfg = Join-Path $VenvDir 'pyvenv.cfg'
    if (-not (Test-Path -LiteralPath $cfg)) { throw "找不到 pyvenv.cfg：$cfg" }
    $line = (Get-Content -LiteralPath $cfg | Where-Object { $_ -match '^home\s*=' } | Select-Object -First 1)
    if (-not $line) { throw 'pyvenv.cfg 缺少 home 行' }
    $BasePython = ($line -split '=', 2)[1].Trim()
}
$BasePython = (Resolve-Path -LiteralPath $BasePython).Path
if (-not (Test-Path -LiteralPath (Join-Path $BasePython 'python.exe'))) {
    throw "BasePython 缺少 python.exe：$BasePython"
}

if (-not $Version -and (Test-Path -LiteralPath (Join-Path $Root 'version.json'))) {
    $Version = (Get-Content -LiteralPath (Join-Path $Root 'version.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
}
if (-not $Version) {
    $match = [regex]::Match((Get-Content -LiteralPath (Join-Path $Root 'pyproject.toml') -Raw), '(?m)^version\s*=\s*"([^"]+)"')
    if (-not $match.Success) { throw '无法从 pyproject.toml 解析版本号' }
    $Version = $match.Groups[1].Value
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "版本号必须是三段数字：$Version" }

if (-not $BuildRoot) { $BuildRoot = Join-Path $Root 'build' }
$BuildRoot = [System.IO.Path]::GetFullPath($BuildRoot)
$targetDir = Join-Path $BuildRoot 'cargo-target'
$tempDir = Join-Path $BuildRoot 'tmp'
$runtimeDir = Join-Path $BuildRoot 'runtime'
$stagingDir = Join-Path $BuildRoot 'staging'
$distDir = Join-Path $BuildRoot 'dist'
$logDir = Join-Path $BuildRoot 'logs'
$smokeDir = Join-Path $BuildRoot 'smoke'
foreach ($dir in @($targetDir, $tempDir, $stagingDir, $distDir, $logDir, $smokeDir)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

$env:CARGO_TARGET_DIR = $targetDir
$env:TEMP = $tempDir
$env:TMP = $tempDir
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONUNBUFFERED = '1'

Write-Host '=============================================='
Write-Host " Subtitle-Flash 桌面版构建 v$Version"
Write-Host " 仓库：$Root"
Write-Host " 构建根：$BuildRoot"
Write-Host " 源码引用：$SourceRef"
Write-Host '=============================================='

# ------------------------------------------------------- 版本三件套 ----
Write-Step '[门禁] 版本三件套与主仓一致'
$pkgVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\package.json') -Raw -Encoding utf8 | ConvertFrom-Json).version
$confVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\tauri.conf.json') -Raw -Encoding utf8 | ConvertFrom-Json).version
$cargoVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\Cargo.toml') -Raw -Encoding utf8),
    '(?m)^version\s*=\s*"([^"]+)"'
).Groups[1].Value
$initVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'src\subtitle_flash\__init__.py') -Raw -Encoding utf8),
    '(?m)^__version__\s*=\s*"([^"]+)"'
).Groups[1].Value
foreach ($v in @($pkgVersion, $confVersion, $cargoVersion, $initVersion)) {
    if ($v -ne $Version) {
        throw "版本不一致：pyproject=$Version __init__=$initVersion package.json=$pkgVersion tauri.conf=$confVersion Cargo=$cargoVersion"
    }
}
Write-Host "    · pyproject / __init__ / package.json / tauri.conf.json / Cargo.toml = $Version"

# --------------------------------------------------------- runtime ----
Write-Step '[准备] 独立 Python runtime（base + .venv site-packages + FFmpeg）'
if ($ReuseRuntime -and (Test-Path -LiteralPath (Join-Path $runtimeDir 'python.exe'))) {
    Write-Host '    [复用] 已有 runtime（-ReuseRuntime）'
} else {
    Remove-TreeFast $runtimeDir
    New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
    $sitePackagesExclude = Join-Path $BasePython 'Lib\site-packages'
    Copy-TreeBulk $BasePython $runtimeDir `
        -ExcludeDirs @(
            $sitePackagesExclude,
            (Join-Path $BasePython 'include'),
            (Join-Path $BasePython 'libs'),
            (Join-Path $BasePython 'tcl'),
            (Join-Path $BasePython 'Lib\test'),
            (Join-Path $BasePython 'Lib\tkinter'),
            (Join-Path $BasePython 'Lib\turtledemo'),
            (Join-Path $BasePython 'Lib\idlelib')
        ) `
        -ExcludeFiles @('*.pdb', '*.lib', '*.exp')
    $venvSite = Join-Path $VenvDir 'Lib\site-packages'
    if (-not (Test-Path -LiteralPath $venvSite)) { throw "缺少 .venv site-packages：$venvSite" }
    $targetSite = Join-Path $runtimeDir 'Lib\site-packages'
    Remove-TreeFast $targetSite
    Copy-TreeBulk $venvSite $targetSite -ExcludeDirs @('__pycache__')
}

$ffmpegBin = Find-FfmpegBin $FfmpegBin
$ffmpegDest = Join-Path $runtimeDir 'ffmpeg\bin'
New-Item -ItemType Directory -Path $ffmpegDest -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $ffmpegBin 'ffmpeg.exe') -Destination (Join-Path $ffmpegDest 'ffmpeg.exe') -Force
Copy-Item -LiteralPath (Join-Path $ffmpegBin 'ffprobe.exe') -Destination (Join-Path $ffmpegDest 'ffprobe.exe') -Force
Write-Host "    · FFmpeg 随包：$ffmpegBin"

$runtimePython = Join-Path $runtimeDir 'python.exe'
if (-not (Test-Path -LiteralPath $runtimePython)) { throw "runtime 缺少 python.exe：$runtimeDir" }
$probeResult = Invoke-NativeCapture $runtimePython @(
    '-B', '-c',
    "import sys, fastapi, uvicorn, numpy, soundfile, librosa, torch, transformers, qwen_asr; print('runtime_ok', sys.version.split()[0], 'torch', torch.__version__, 'cuda', torch.version.cuda)"
)
if ($probeResult.Code -ne 0) { throw ("runtime 冒烟失败：" + ($probeResult.Output -join "`n")) }
Write-Host "    · $(($probeResult.Output | Where-Object { $_ -match 'runtime_ok' } | Select-Object -Last 1))"
$rtStats = Get-TreeStats $runtimeDir
Write-Host ("    · runtime {0} 文件 / {1}" -f $rtStats.Files, (Format-Size $rtStats.Bytes))

# ------------------------------------------------------- cargo 门禁 ----
if ($SkipCargoGates) {
    Write-Warning '跳过 cargo test/clippy/build（-SkipCargoGates）'
} else {
    $manifestPath = Join-Path $Root 'desktop\src-tauri\Cargo.toml'
    $cargoExe = (Get-Command cargo -ErrorAction SilentlyContinue).Source
    if (-not $cargoExe) { throw '未找到 cargo' }

    Write-Step '[门禁] cargo test'
    $r = Invoke-Logged 'cargo-test' $logDir $cargoExe @('test', '--manifest-path', $manifestPath)
    if ($r.Code -ne 0) { throw ("cargo test 失败（$($r.Code)），日志：$logDir\cargo-test.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[门禁] cargo clippy --all-targets -- -D warnings'
    $r = Invoke-Logged 'cargo-clippy' $logDir $cargoExe @('clippy', '--manifest-path', $manifestPath, '--all-targets', '--', '-D', 'warnings')
    if ($r.Code -ne 0) { throw ("cargo clippy 失败（$($r.Code)），日志：$logDir\cargo-clippy.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[构建] cargo build --release'
    $r = Invoke-Logged 'cargo-build' $logDir $cargoExe @('build', '--manifest-path', $manifestPath, '--release')
    if ($r.Code -ne 0) { throw ("cargo build --release 失败（$($r.Code)），日志：$logDir\cargo-build.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }
}

$shellExe = Join-Path $targetDir 'release\Subtitle-Flash.exe'
if (-not (Test-Path -LiteralPath $shellExe)) { throw "找不到壳产物：$shellExe" }
$shellVersion = Get-ShellVersion $shellExe
if ($shellVersion -ne $Version) { throw "壳 ProductVersion=$shellVersion 与主仓 $Version 不一致" }
Write-Host "    · 壳 ProductVersion = $shellVersion"

# ---------------------------------------------------------- staging ----
Write-Step '[组装] staging（代码 + runtime）'
& (Join-Path $PSScriptRoot 'assemble_desktop_staging.ps1') `
    -StagingDir $stagingDir -Version $Version -Root $Root -RuntimeDir $runtimeDir -SourceRef $SourceRef
if ($LASTEXITCODE -ne 0) { throw "assemble_desktop_staging.ps1 失败（$LASTEXITCODE）" }
Copy-Item -LiteralPath $shellExe -Destination (Join-Path $stagingDir 'Subtitle-Flash.exe') -Force
$stagedShell = Join-Path $stagingDir 'Subtitle-Flash.exe'
if ((Get-ShellVersion $stagedShell) -ne $Version) { throw 'staging 壳 ProductVersion 不一致' }
$stagingStats = Get-TreeStats $stagingDir
Write-Host ("    · staging {0} 文件 / {1}" -f $stagingStats.Files, (Format-Size $stagingStats.Bytes))

# ----------------------------------------------------------- 冒烟 ----
if ($SkipSmoke) {
    Write-Warning '跳过 staging 直启冒烟（-SkipSmoke）'
} else {
    Write-Step '[冒烟] staging 直启 → /api/config → 关窗退出'
    Remove-TreeFast $smokeDir
    foreach ($sub in @('logs', 'models', 'data')) {
        New-Item -ItemType Directory -Path (Join-Path $smokeDir $sub) -Force | Out-Null
    }
    $env:SUBTITLE_FLASH_LOG_DIR = Join-Path $smokeDir 'logs'
    $env:SUBTITLE_FLASH_MODELS_DIR = Join-Path $smokeDir 'models'
    $env:SUBTITLE_FLASH_DATA_DIR = Join-Path $smokeDir 'data'
    $env:SUBTITLE_FLASH_STARTUP_TIMEOUT_SECS = '180'

    $shellLog = Join-Path $smokeDir 'logs\subtitle-flash-shell.log'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $process = Start-Process -FilePath $stagedShell -WorkingDirectory $stagingDir -PassThru
    $deadline = (Get-Date).AddSeconds(120)
    $readyLine = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-Path -LiteralPath $shellLog) {
            $readyLine = (Get-Content -LiteralPath $shellLog -Raw -Encoding utf8 -ErrorAction SilentlyContinue |
                Select-String -Pattern 'Python 服务就绪，端口=(\d+)' | Select-Object -First 1)
            if ($readyLine) { break }
        }
        if ($process.HasExited) { throw "壳提前退出（ExitCode=$($process.ExitCode)），日志：$shellLog" }
    }
    if (-not $readyLine) { throw "120s 内未见「Python 服务就绪」日志：$shellLog" }
    $port = [int]$readyLine.Matches[0].Groups[1].Value

    $config = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/config" -TimeoutSec 10
    if ($config.version -ne $Version) { throw "staging /api/config 版本 $($config.version) != $Version" }
    if ($config.engine_state -ne 'NOT_READY') { throw "staging 冒烟不应带入权重（engine_state=$($config.engine_state)）" }
    foreach ($name in @('Qwen3-ASR-0.6B', 'Qwen3-ForcedAligner-0.6B')) {
        if (-not ($config.missing_weights -contains $name)) {
            throw "NOT_READY 缺失清单缺少 $name：$($config.missing_weights -join ',')"
        }
    }
    if ($config.models_dir -ne (Join-Path $smokeDir 'models')) { throw "staging 模型目录未采纳环境覆盖：$($config.models_dir)" }
    if ($config.data_dir -ne (Join-Path $smokeDir 'data')) { throw "staging 数据目录未采纳环境覆盖：$($config.data_dir)" }
    if (-not $config.ffmpeg_available) { throw 'staging 未探测到随包 FFmpeg' }

    $page = Invoke-WebRequest -Uri "http://127.0.0.1:$port/" -TimeoutSec 10 -UseBasicParsing
    if ($page.StatusCode -ne 200 -or $page.Content -notmatch 'Subtitle-Flash') { throw '工作台页面异常' }

    $pythonLog = Get-ChildItem -LiteralPath (Join-Path $smokeDir 'logs') -Filter 'desktop_python_*.log' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $pythonLog) { throw '未生成 desktop_python_*.log' }
    $anchor = Select-String -LiteralPath $pythonLog.FullName -Pattern '监听端口: (\d+)' -Encoding utf8 | Select-Object -First 1
    if (-not $anchor -or [int]$anchor.Matches[0].Groups[1].Value -ne $port) {
        throw "端口日志锚点不一致：shell=$port，python日志=$($anchor.Line)"
    }

    Write-Host "    · 端口 $port；engine_state=NOT_READY；FFmpeg=OK"
    Write-Host "    · shell 日志：$shellLog"
    Write-Host "    · python 日志：$($pythonLog.FullName)"

    # 温和关闭：taskkill 不带 /F 发 WM_CLOSE，让壳走 RunEvent::Exit 自清理
    Invoke-NativeCapture 'taskkill' @('/PID', "$($process.Id)") | Out-Null
    $graceDeadline = (Get-Date).AddSeconds(25)
    while (-not $process.HasExited -and (Get-Date) -lt $graceDeadline) { Start-Sleep -Milliseconds 500 }
    if (-not $process.HasExited) {
        Write-Warning '壳未在 25s 内退出，强制杀进程树'
        Invoke-NativeCapture 'taskkill' @('/PID', "$($process.Id)", '/T', '/F') | Out-Null
    }
    Start-Sleep -Seconds 1

    $orphans = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$stagingDir*desktop_launch.py*" })
    if ($orphans.Count -gt 0) { throw "退出后仍有 $($orphans.Count) 个孤儿 python 进程" }
    $exitLog = Select-String -LiteralPath $shellLog -Pattern 'Python 进程树已停止|Subtitle-Flash 壳已退出' -Encoding utf8 -ErrorAction SilentlyContinue
    if (-not $exitLog) { Write-Warning '壳日志未出现退出清理锚点（可能被强制终止）' }
    Write-Host '    · 退出后无孤儿 python 进程'
    Remove-Item Env:SUBTITLE_FLASH_LOG_DIR, Env:SUBTITLE_FLASH_MODELS_DIR, Env:SUBTITLE_FLASH_DATA_DIR, Env:SUBTITLE_FLASH_STARTUP_TIMEOUT_SECS, Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue
}

# ------------------------------------------------ 包前缓存零容忍 ----
$cacheDirs = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $stagingDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
$leftCaches = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
$leftPyc = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
if ($leftCaches.Count -gt 0 -or $leftPyc.Count -gt 0) {
    throw "打包前 staging 仍含字节码缓存：__pycache__=$($leftCaches.Count)，pyc=$($leftPyc.Count)"
}

# --------------------------------------------------------- 数据分卷 ----
Write-Step '[打包] 7z 数据分卷（只含 staging\app）'
$sevenZip = (Get-Command 7z -ErrorAction SilentlyContinue).Source
if (-not $sevenZip) {
    foreach ($c in @('C:\Program Files\7-Zip\7z.exe', 'C:\Program Files (x86)\7-Zip\7z.exe')) {
        if (Test-Path -LiteralPath $c) { $sevenZip = $c; break }
    }
}
if (-not $sevenZip) { throw '未找到 7z.exe' }
$maxBytes = Convert-ToBytes $MaxPartBytes
if ($maxBytes -gt 1900MB) { throw "单卷上限不得超过 1900MB（当前 $MaxPartBytes）" }

$archiveBase = Join-Path $distDir 'Subtitle-Flash-Data.7z'
$stale = @(Get-ChildItem -LiteralPath $distDir -Filter 'Subtitle-Flash-Data.7z.*' -File -ErrorAction SilentlyContinue)
foreach ($f in $stale) { Remove-Item -LiteralPath $f.FullName -Force }
Push-Location $stagingDir
try {
    $r = Invoke-NativeCapture $sevenZip @('a', '-t7z', "-mx=$Level", "-v${maxBytes}b", $archiveBase, 'app', '-bso0', '-bsp0')
    if ($r.Code -ne 0) { throw ("7z 打包失败（$($r.Code)）：" + ($r.Output -join "`n")) }
} finally {
    Pop-Location
}
$volumes = @(Get-ChildItem -LiteralPath $distDir -Filter 'Subtitle-Flash-Data.7z.*' -File | Sort-Object Name)
if ($volumes.Count -eq 0) { throw '未生成任何数据分卷' }
$firstVolume = $volumes[0].FullName
$r = Invoke-NativeCapture $sevenZip @('t', $firstVolume, '-bso0', '-bsp0')
if ($r.Code -ne 0) { throw ("7z t 回读失败（$($r.Code)）：" + ($r.Output -join "`n")) }
foreach ($v in $volumes) {
    if ($v.Length -gt 1900MB) { throw "分卷 $($v.Name) 超过 1900MB" }
    Write-Host ("    · {0} {1}" -f $v.Name, (Format-Size $v.Length))
}
Write-Host '    · 7z t 回读通过'
$r = Invoke-NativeCapture $sevenZip @('l', $firstVolume, '-bso0', '-bsp0')
if ($r.Code -ne 0) { throw "7z l 失败（$($r.Code)）" }
$cacheList = @($r.Output)
$cacheHits = @($cacheList | Select-String -Pattern '__pycache__|\.pyc$' -SimpleMatch:$false)
if ($cacheHits.Count -gt 0) { throw "数据卷含字节码缓存 $($cacheHits.Count) 项，拒绝出包" }
$modelHits = @($cacheList | Select-String -Pattern '\.safetensors|Qwen3-ASR-0\.6B\\model|Qwen3-ForcedAligner-0\.6B\\model' -SimpleMatch:$false)
if ($modelHits.Count -gt 0) { throw "数据卷含模型权重 $($modelHits.Count) 项，拒绝出包" }
if (@($cacheList | Select-String -Pattern ' app\\models\\' -SimpleMatch:$false).Count -gt 0) { throw '数据卷含 app\\models 目录' }
if (@($cacheList | Select-String -Pattern ' app\\data\\' -SimpleMatch:$false).Count -gt 0) { throw '数据卷含 app\\data 目录' }
Write-Host '    · 数据卷无 __pycache__/*.pyc/权重/data'

# ------------------------------------------------------------ NSIS ----
$setupExe = Join-Path $distDir "Subtitle-Flash-Setup-v$Version.exe"
if ($SkipInstaller) {
    Write-Warning '跳过 NSIS 安装器（-SkipInstaller）'
} else {
    Write-Step '[打包] NSIS 当前用户安装器（多分卷外置模式）'
    $sevenZipStandalone = Find-Standalone7za $SevenZipStandalone
    if ((Split-Path -Leaf $sevenZipStandalone) -ne '7za.exe') {
        throw "内嵌解压器必须是独立版 7za.exe：$sevenZipStandalone"
    }
    $makensis = (Get-Command makensis -ErrorAction SilentlyContinue).Source
    if (-not $makensis) { throw '未找到 makensis（NSIS 3.x）' }
    $icon = Join-Path $Root 'desktop\src-tauri\icons\icon.ico'
    $nsi = Join-Path $PSScriptRoot 'installer\setup.nsi'
    if (-not (Test-Path -LiteralPath $nsi)) { throw "缺少 $nsi" }
    $appBytes = [long](Get-TreeStats (Join-Path $stagingDir 'app')).Bytes + [long](Get-Item -LiteralPath $stagedShell).Length
    $sizeKb = [string][math]::Round($appBytes / 1KB, 0)

    $r = Invoke-NativeCapture $makensis @(
        "/DAPP_VERSION=$Version",
        "/DSRC_DIR=$stagingDir",
        "/DOUT_DIR=$distDir",
        "/DSRC_DATA_DIR=$distDir",
        "/DSRC_SHELL=$stagedShell",
        "/DSRC_7ZA=$sevenZipStandalone",
        "/DAPP_ICON=$icon",
        "/DAPP_SIZE_KB=$sizeKb",
        $nsi
    )
    $r.Output | Tee-Object -FilePath (Join-Path $logDir 'makensis.log') | Out-Null
    if ($r.Code -ne 0) { throw ("makensis 失败（$($r.Code)），日志：$logDir\makensis.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }
    if (-not (Test-Path -LiteralPath $setupExe)) { throw "未生成安装器：$setupExe" }
    $setupVersion = (Get-Item -LiteralPath $setupExe).VersionInfo.ProductVersion
    if ($setupVersion -ne $Version) { throw "安装器 ProductVersion=$setupVersion != $Version" }
    Write-Host ("    · {0} / {1} / ProductVersion {2}" -f (Split-Path -Leaf $setupExe), (Format-Size (Get-Item $setupExe).Length), $setupVersion)
}

# ------------------------------------------------- SHA256 / 清单 ----
Write-Step '[产出] SHA256SUMS 与 upload-list.json'
$artifacts = @()
if (Test-Path -LiteralPath $setupExe) {
    $artifacts += Get-Item -LiteralPath $setupExe
}
$artifacts += $volumes
$sumLines = @()
$upload = @()
foreach ($file in $artifacts) {
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLower()
    $sumLines += "$hash  $($file.Name)"
    $upload += [pscustomobject]@{
        file   = $file.Name
        bytes  = $file.Length
        sha256 = $hash
        kind   = if ($file.Name -like '*Setup*') { 'installer' } else { 'data' }
    }
}
Write-LfText (Join-Path $distDir 'SHA256SUMS') $sumLines
$upload | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $distDir 'upload-list.json') -Encoding utf8
$upload | Format-Table -AutoSize | Out-String -Width 220 | Write-Host

if (-not $KeepStaging) { Write-Host '    · staging 保留在 D 盘审计（可用 -KeepStaging 显式声明）' }

Write-Host ''
Write-Host ("[完成] v{0} 产物目录：{1}" -f $Version, $distDir) -ForegroundColor Green
Get-ChildItem -LiteralPath $distDir | Select-Object Name, Length | Format-Table -AutoSize | Out-String -Width 120 | Write-Host
