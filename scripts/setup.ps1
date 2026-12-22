# 环境初始化脚本：uv sync、安装 Chromium、按需创建 .env（不覆盖已有）、运行 doctor。
# 不修改生产计划任务，不输出任何密钥内容。

[CmdletBinding()]
param(
    [switch]$SkipBrowserInstall,
    [switch]$SkipDoctor
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

. (Join-Path $PSScriptRoot "_common.ps1")
$uvExe = Get-UvExecutable
if (-not $uvExe) {
    Write-Host "错误：未找到 uv。请把 uv 加入 PATH，或确认 E:\Tools\uv-env\Scripts\uv.exe 存在。" -ForegroundColor Red
    exit 1
}

function Invoke-UvStep {
    param([string[]]$Arguments)
    & $uvExe @Arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Host ("步骤失败（退出码 {0}）: uv {1}" -f $LASTEXITCODE, ($Arguments -join " ")) -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

Invoke-UvStep @("sync", "--extra", "gui", "--extra", "scheduler", "--extra", "build")
if (-not $SkipBrowserInstall) {
    Invoke-UvStep @("run", "--no-sync", "playwright", "install", "chromium")
}

$envPath = Join-Path $repoRoot ".env"
$envExample = Join-Path $repoRoot ".env.example"
if (-not (Test-Path -LiteralPath $envPath)) {
    if (Test-Path -LiteralPath $envExample) {
        Copy-Item -LiteralPath $envExample -Destination $envPath
        Write-Host "已从 .env.example 创建 .env，请填写真实密钥后重新运行 doctor。" -ForegroundColor Yellow
    } else {
        Write-Host "缺少 .env 与 .env.example，请先准备配置文件。" -ForegroundColor Red
    }
}

if (-not $SkipDoctor) {
    & $uvExe run --no-sync python -m app.main doctor
    exit $LASTEXITCODE
}
exit 0
