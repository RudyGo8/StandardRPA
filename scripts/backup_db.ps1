# 备份 SQLite 状态数据库。使用 SQLite 在线备份 API，备份后校验完整性。
# 默认输出到 backups\state-时间戳.db，可通过 -Output 指定路径。

[CmdletBinding()]
param(
    [string]$Output = ""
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

$uvArgs = @("run", "--no-sync", "python", "-m", "app.main", "backup")
if ($Output -ne "") {
    $uvArgs += @("--output", $Output)
}
& $uvExe @uvArgs
$exitCode = $LASTEXITCODE
if ($null -eq $exitCode) {
    $exitCode = 1
}
exit $exitCode
