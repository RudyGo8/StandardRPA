# 标准任务启动脚本（默认 daily，可运行 search/monthly/doctor/status/cleanup/backup）。
# 用途：切换到项目根目录，设置 UTF-8 输出，调用 uv 执行任务，
#       并把本次执行结果追加到 logs\run_daily.log（不依赖 Python）。
# 账号与密钥只从 .env 读取，本脚本不保存任何凭据。

[CmdletBinding()]
param(
    [ValidateSet("daily", "monthly", "search", "doctor", "status", "cleanup", "backup")]
    [string]$Command = "daily",
    [switch]$Headful,   # 有头模式，便于观察浏览器和调试页面定位
    [switch]$DryRun,    # daily/monthly: 只查流程不下单；cleanup: 仅预览
    [string]$StartDate = "",  # daily: 提交日期范围起（YYYY-MM-DD，含当天）
    [string]$EndDate = "",    # daily: 提交日期范围止（YYYY-MM-DD，含当天）
    [string]$InputFile = "",   # search/monthly: 标准编号文件
    [string]$Snapshot = "",    # monthly: 历史快照 JSON
    [string]$Output = "",      # monthly/backup: 输出路径
    [switch]$Json              # 以 JSON 输出（支持的子命令）
)

$ErrorActionPreference = "Stop"

# 1. 切到项目根目录（scripts 的上一级）。计划任务的工作目录不可靠，必须显式切换。
$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath $repoRoot -PathType Container)) {
    throw "找不到项目根目录: $repoRoot"
}
Set-Location -LiteralPath $repoRoot

# 2. 统一 UTF-8，避免中文日志在控制台和计划任务里乱码。
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

# 3. 准备 PowerShell 侧的运行日志。
$logDir = Join-Path $repoRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "run_daily.log"

function Write-RunLog {
    param([string]$Message)
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    try {
        Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
    } catch {
        # 日志写不进去不应覆盖任务本身的退出码
        Write-Warning ("写运行日志失败: {0}" -f $_.Exception.Message)
    }
}

# 4. 定位 uv。
. (Join-Path $PSScriptRoot "_common.ps1")
$uvExe = Get-UvExecutable
if (-not $uvExe) {
    Write-Host "错误：未找到 uv。请把 uv 加入 PATH，或确认 E:\Tools\uv-env\Scripts\uv.exe 存在。" -ForegroundColor Red
    Write-RunLog "exit=1 mode=uv-not-found error=未找到 uv"
    exit 1
}

# 5. 组装参数并执行。按子命令只传递其支持的参数。
$uvArgs = @("run", "--no-sync", "python", "-m", "app.main", $Command)
$modeParts = @()
if ($Command -eq "daily") {
    if ($StartDate -ne "") { $uvArgs += @("--start-date", $StartDate); $modeParts += "start=$StartDate" }
    if ($EndDate -ne "") { $uvArgs += @("--end-date", $EndDate); $modeParts += "end=$EndDate" }
    if ($Headful) { $uvArgs += "--headful"; $modeParts += "headful" }
    if ($DryRun) { $uvArgs += "--dry-run"; $modeParts += "dry-run" }
} elseif ($Command -eq "search") {
    if ($InputFile -ne "") { $uvArgs += @("--file", $InputFile) }
    if ($Headful) { $uvArgs += "--headful"; $modeParts += "headful" }
    if ($Json) { $uvArgs += "--json"; $modeParts += "json" }
} elseif ($Command -eq "monthly") {
    if ($InputFile -ne "") { $uvArgs += @("--file", $InputFile) }
    if ($Snapshot -ne "") { $uvArgs += @("--snapshot", $Snapshot) }
    if ($Output -ne "") { $uvArgs += @("--output", $Output) }
    if ($DryRun) { $uvArgs += "--dry-run"; $modeParts += "dry-run" }
    if ($Headful) { $uvArgs += "--headful"; $modeParts += "headful" }
    if ($Json) { $uvArgs += "--json"; $modeParts += "json" }
} elseif ($Command -eq "cleanup") {
    if ($DryRun) { $uvArgs += "--dry-run"; $modeParts += "dry-run" }
    if ($Json) { $uvArgs += "--json"; $modeParts += "json" }
} elseif ($Command -eq "backup") {
    if ($Output -ne "") { $uvArgs += @("--output", $Output) }
} elseif ($Command -in @("doctor", "status")) {
    if ($Json) { $uvArgs += "--json"; $modeParts += "json" }
}
if ($Command -ne "daily") {
    $modeParts = @("command=$Command") + $modeParts
}
$mode = if ($modeParts.Count -gt 0) { $modeParts -join "," } else { "default" }

$exitCode = 1
try {
    & $uvExe @uvArgs
    $exitCode = $LASTEXITCODE
    if ($null -eq $exitCode) {
        $exitCode = 1
    }
} catch {
    Write-Host ("执行失败: {0}" -f $_.Exception.Message) -ForegroundColor Red
    $exitCode = 1
}

# 6. 记录本次执行并原样返回退出码，供任务计划判断成功/失败。
Write-RunLog ("exit={0} mode={1}" -f $exitCode, $mode)
exit $exitCode
