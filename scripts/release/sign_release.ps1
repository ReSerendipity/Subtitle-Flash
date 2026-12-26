# FAM-07：用 SSH Ed25519 给 Subtitle-Flash 发布清单签名（Windows 自带 ssh-keygen）
# 用法：
#   $env:FAMILY_RELEASE_KEY = "C:\keys\family-release-ssh"
#   .\scripts\release\sign_release.ps1 -DistDir .\dist -Files Subtitle-Flash-Setup-v0.2.0.exe,Subtitle-Flash-Data.7z.001,Subtitle-Flash-Data.7z.002
param(
  [Parameter(Mandatory = $true)][string]$DistDir,
  [Parameter(Mandatory = $true)][string[]]$Files
)
$ErrorActionPreference = 'Stop'
$key = $env:FAMILY_RELEASE_KEY
if (-not $key -or -not (Test-Path $key)) { throw 'FAMILY_RELEASE_KEY 未指向发布私钥' }
$lines = foreach ($name in $Files) {
  $path = Join-Path $DistDir $name
  if (-not (Test-Path -LiteralPath $path)) { throw "发布文件不存在: $path" }
  $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
  "$hash  $name"
}
$sums = Join-Path $DistDir 'SHA256SUMS'
[IO.File]::WriteAllText($sums, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
& ssh-keygen -Y sign -f $key -n family-release $sums | Out-Null
if (-not (Test-Path "$sums.sig")) { throw 'ssh-keygen 未生成 SHA256SUMS.sig' }
Write-Output "已签名: $sums.sig"

