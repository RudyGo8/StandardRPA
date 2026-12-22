# 构建 Windows EXE（PyInstaller onedir）：dist\StandardRPA\StandardRPA.exe
# 不包含 .env、真实密钥、登录态、日志、下载文件或本地数据库。
[CmdletBinding()]
param(
    [switch]$SkipSync
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repoRoot
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

. (Join-Path $PSScriptRoot "_common.ps1")
$uvExe = Get-UvExecutable
if (-not $uvExe) {
    throw "未找到 uv，请先安装 uv 并加入 PATH。"
}

if (-not $SkipSync) {
    & $uvExe sync --extra gui --extra scheduler --extra build
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync 失败，退出码 $LASTEXITCODE"
    }
}

$spec = Join-Path $repoRoot "packaging\StandardRPA.spec"
& $uvExe run --no-sync pyinstaller --noconfirm --clean $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 构建失败，退出码 $LASTEXITCODE"
}

$distDir = Join-Path $repoRoot "dist\StandardRPA"
$exePath = Join-Path $distDir "StandardRPA.exe"
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw "构建产物不存在: $exePath"
}

# 分发安全检查：禁止把本地密钥、登录态、日志、下载、数据库打包进去
$forbidden = @()
$forbidden += Get-ChildItem -LiteralPath $distDir -Recurse -Force -File |
    Where-Object { $_.Name -eq ".env" -or $_.Name -eq "state.json" -or $_.Name -eq "state.db" }
foreach ($name in @(".cache", "logs", "downloads", "backups")) {
    $candidate = Join-Path $distDir $name
    if (Test-Path -LiteralPath $candidate) { $forbidden += Get-Item -LiteralPath $candidate }
}
if ($forbidden.Count -gt 0) {
    $paths = ($forbidden | ForEach-Object { $_.FullName }) -join "; "
    throw "分发物包含禁止的本地数据: $paths"
}

$totalBytes = (Get-ChildItem -LiteralPath $distDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
$sizeMb = [math]::Round($totalBytes / 1MB, 1)
Write-Host ""
Write-Host "构建成功"
Write-Host ("  程序目录: {0}" -f $distDir)
Write-Host ("  可执行文件: {0}" -f $exePath)
Write-Host ("  目录大小: {0} MB" -f $sizeMb)
Write-Host "  下一步: .\scripts\init_install.ps1"
