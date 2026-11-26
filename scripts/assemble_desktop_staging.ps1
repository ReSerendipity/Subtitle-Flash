#Requires -Version 5.1
<#
.SYNOPSIS
  Subtitle-Flash 桌面版 staging 组装：只归档 git 跟踪代码 + 指定 runtime。

.DESCRIPTION
  产物布局（staging 根 = 安装根，壳按 <exe_dir>\app\scripts\desktop_launch.py 判定）：
    <StagingDir>\app\
      src\subtitle_flash\ static\ config\ docs\
      scripts\desktop_launch.py scripts\download_models.py
      runtime\python.exe ... runtime\ffmpeg\bin\ffmpeg.exe
      pyproject.toml requirements.txt README.md LICENSE NOTICE THIRD_PARTY_NOTICES

  硬约束：
  - 代码只来自 `git archive`（默认 HEAD；预检可传 -SourceRef <暂存树>）。
  - models\、data\、.venv\、__pycache__、*.safetensors 一律不进 staging。
  - 归档用 Windows System32\tar.exe，不用 MSYS tar。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$StagingDir,
    [string]$Version = '',
    [string]$Root = '',
    [string]$RuntimeDir = '',
    [string]$SourceRef = 'HEAD',
    [switch]$SkipRuntime
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Remove-TreeFast([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = (Resolve-Path -LiteralPath $Path).Path
    if ($full.Length -lt 12) { throw "拒绝删除可疑路径：$full" }
    Invoke-NativeCapture 'cmd' @('/c', "rmdir /s /q `"$full`"") | Out-Null
}
function Invoke-NativeCapture([string]$Exe, [string[]]$Arguments) {
    # Windows PowerShell 5.1 在 ErrorActionPreference=Stop 时会把原生 stderr 当作终止错误
    # （NativeCommandError）；git/python/robocopy 正常写 stderr 就会中断 staging 组装。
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
function Copy-TreeBulk([string]$Source, [string]$Dest) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $r = Invoke-NativeCapture 'robocopy' @($Source, $Dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1', '/XD', '__pycache__', '/XF', '*.pyc')
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$($r.Output | Select-Object -Last 5)" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}

if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path

if (-not $Version) {
    $pyproject = Join-Path $Root 'pyproject.toml'
    $match = [regex]::Match((Get-Content -LiteralPath $pyproject -Raw), '(?m)^version\s*=\s*"([^"]+)"')
    if (-not $match.Success) { throw '无法从 pyproject.toml 解析版本号' }
    $Version = $match.Groups[1].Value
}

Write-Host '=============================================='
Write-Host " Subtitle-Flash staging 组装 v$Version"
Write-Host " staging：$StagingDir"
Write-Host " 源码引用：$SourceRef"
Write-Host '=============================================='

$appDir = Join-Path $StagingDir 'app'
Remove-TreeFast $StagingDir
New-Item -ItemType Directory -Path $appDir -Force | Out-Null

# ------------------------------------------------------------ 代码归档 ----
Write-Step '[归档] git archive（只含跟踪代码）'
$tarPath = Join-Path $env:TEMP ("subtitle-stage-{0}.tar" -f [guid]::NewGuid().ToString('N'))
$archivePaths = @(
    'src',
    'app',
    'static',
    'config',
    'docs',
    'scripts/desktop_launch.py',
    'scripts/download_models.py',
    'scripts/installer/subtitle.cmd',
    'pyproject.toml',
    'requirements.txt',
    'README.md',
    'LICENSE',
    'NOTICE',
    'THIRD_PARTY_NOTICES'
)
$gitArgs = @('-C', $Root, 'archive', '--format=tar', "--output=$tarPath", $SourceRef, '--') + $archivePaths
$r = Invoke-NativeCapture 'git' $gitArgs
if ($r.Code -ne 0) { throw ("git archive 失败（$($r.Code)）：" + ($r.Output -join "`n")) }
$r = Invoke-NativeCapture "$env:SystemRoot\System32\tar.exe" @('-xf', $tarPath, '-C', $appDir)
if ($r.Code -ne 0) { throw ("解包 git archive 失败（$($r.Code)）：" + ($r.Output -join "`n")) }
Remove-Item -LiteralPath $tarPath -Force

$launch = Join-Path $appDir 'scripts\desktop_launch.py'
if (-not (Test-Path -LiteralPath $launch)) { throw 'staging 缺少 scripts/desktop_launch.py' }

$stagedPyproject = Get-Content -LiteralPath (Join-Path $appDir 'pyproject.toml') -Raw
$match = [regex]::Match($stagedPyproject, '(?m)^version\s*=\s*"([^"]+)"')
if (-not $match.Success -or $match.Groups[1].Value -ne $Version) {
    throw "staging pyproject.toml 版本与 $Version 不一致"
}
$initPy = Get-Content -LiteralPath (Join-Path $appDir 'src\subtitle_flash\__init__.py') -Raw
$match = [regex]::Match($initPy, '(?m)^__version__\s*=\s*"([^"]+)"')
if (-not $match.Success -or $match.Groups[1].Value -ne $Version) {
    throw "src/subtitle_flash/__init__.py __version__ 与 $Version 不一致"
}

# ---------------------------------------------------------------- runtime ----
Write-Step '[归档] 指定 Python runtime（含 FFmpeg）'
if ($SkipRuntime) {
    Write-Warning '跳过 runtime 归档（-SkipRuntime，仅开发冒烟）'
} else {
    if (-not $RuntimeDir) { throw '必须传 -RuntimeDir（含 python.exe 的独立运行时目录）' }
    $RuntimeDir = (Resolve-Path -LiteralPath $RuntimeDir).Path
    if (-not (Test-Path -LiteralPath (Join-Path $RuntimeDir 'python.exe'))) {
        throw "RuntimeDir 缺少 python.exe：$RuntimeDir"
    }
    foreach ($exe in @('ffmpeg\bin\ffmpeg.exe', 'ffmpeg\bin\ffprobe.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $RuntimeDir $exe))) {
            throw "RuntimeDir 缺少 $exe（安装包必须随带 FFmpeg）"
        }
    }
    $destRuntime = Join-Path $appDir 'runtime'
    Copy-TreeBulk $RuntimeDir $destRuntime
    if (-not (Test-Path -LiteralPath (Join-Path $destRuntime 'python.exe'))) {
        throw "runtime 复制后缺少 python.exe：$destRuntime"
    }
    $r = Invoke-NativeCapture (Join-Path $destRuntime 'python.exe') @(
        '-B', '-c',
        'import sys, fastapi, uvicorn, numpy, soundfile, librosa, torch, transformers, qwen_asr; print(sys.version.split()[0], torch.__version__)'
    )
    if ($r.Code -ne 0) { throw ("staging runtime 无法执行：" + ($r.Output -join "`n")) }
    Write-Host "    · runtime Python/torch：$(($r.Output | Select-Object -Last 1))"
}

# ------------------------------------------------------------ 缓存清理 ----
# 字节码缓存不进入安装包：安装目录必须保持只读，包内也不得携带 __pycache__/*.pyc。
$cacheDirs = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $appDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }

# ------------------------------------------------------- 权重/数据零容忍 ----
Write-Step '[校验] 权重、数据与缓存零容忍'
foreach ($p in @('models', 'data', 'results', '.venv', '.pytest_cache', '__pycache__')) {
    if (Test-Path -LiteralPath (Join-Path $appDir $p)) { throw "staging 内出现 $p" }
}
$leftCaches = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
if ($leftCaches.Count -gt 0) { throw "staging 内仍有 $($leftCaches.Count) 个 __pycache__ 目录" }
$leftPyc = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
if ($leftPyc.Count -gt 0) { throw "staging 内仍有 $($leftPyc.Count) 个 .pyc 文件" }

$modelFiles = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -in @('.safetensors', '.ckpt') -or $_.Name -like 'Qwen3-*' })
if ($modelFiles.Count -gt 0) {
    throw ("staging 内出现模型权重：" + (($modelFiles | Select-Object -First 5).FullName -join '; '))
}

# ---------------------------------------------------------------- 统计 ----
$codeStats = Get-TreeStats (Join-Path $appDir 'src')
$allStats = Get-TreeStats $appDir
Write-Host ''
Write-Host ("[统计] app 合计 {0} 文件 / {1}" -f $allStats.Files, (Format-Size $allStats.Bytes))
Write-Host ("       其中 src/ {0} 文件 / {1}" -f $codeStats.Files, (Format-Size $codeStats.Bytes))

# ------------------------------------------------------------ manifest ----
$r = Invoke-NativeCapture 'git' @('-C', $Root, 'rev-parse', $SourceRef)
if ($r.Code -ne 0) { throw ("git rev-parse 失败：" + ($r.Output -join "`n")) }
$sourceCommit = (@($r.Output) -join '').Trim()
$manifest = [pscustomobject]@{
    schema         = 1
    product        = 'Subtitle-Flash-Desktop'
    app_version    = $Version
    git_head       = (& git -C $Root rev-parse HEAD).Trim()
    source_ref     = $SourceRef
    source_commit  = $sourceCommit
    arch           = 'win-x64'
    created_utc    = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    staging_dir    = $StagingDir
    app_files      = $allStats.Files
    app_bytes      = $allStats.Bytes
    runtime_source = if ($SkipRuntime) { '(skipped)' } else { $RuntimeDir }
    weights_policy = 'Qwen3-ASR-0.6B / Qwen3-ForcedAligner-0.6B 权重不入包；安装后 SUBTITLE_FLASH_MODELS_DIR 指向 %LOCALAPPDATA%\\Subtitle-Flash\\models'
}
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $StagingDir 'staging-manifest.json') -Encoding utf8

Write-Host ''
Write-Host '[完成] staging 已组装（数据卷只打包 app/）' -ForegroundColor Green
