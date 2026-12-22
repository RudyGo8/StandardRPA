# 初始化/升级安装 StandardRPA（非管理员用户可用）：
# 程序文件放入安装目录，配置/日志/数据库/下载放入独立数据目录，升级不会覆盖数据。
[CmdletBinding()]
param(
    [string]$SourceDir = "",
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$SkipBrowser,
    [switch]$CreateDesktopShortcut
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$repoRoot = Split-Path -Parent $PSScriptRoot
$localAppData = [Environment]::GetFolderPath("LocalApplicationData")
if ([string]::IsNullOrWhiteSpace($SourceDir)) { $SourceDir = Join-Path $repoRoot "dist\StandardRPA" }
if ([string]::IsNullOrWhiteSpace($InstallDir)) { $InstallDir = Join-Path $localAppData "Programs\StandardRPA" }
if ([string]::IsNullOrWhiteSpace($DataDir)) { $DataDir = Join-Path $localAppData "StandardRPA" }

$SourceDir = [IO.Path]::GetFullPath($SourceDir)
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$DataDir = [IO.Path]::GetFullPath($DataDir)
$sourceExe = Join-Path $SourceDir "StandardRPA.exe"
if (-not (Test-Path -LiteralPath $sourceExe -PathType Leaf)) {
    throw "未找到构建产物: $sourceExe，请先执行 .\scripts\build_exe.ps1"
}

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
foreach ($name in @("config", "logs", "downloads", "downloads\monthly", ".cache", "backups")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $name) | Out-Null
}

# 先复制程序文件到临时目录再替换，降低升级中断导致半更新状态的风险
Copy-Item -Path (Join-Path $SourceDir "*") -Destination $InstallDir -Recurse -Force
$exePath = Join-Path $InstallDir "StandardRPA.exe"
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw "安装失败: 未找到 $exePath"
}

# 配置模板只在缺失时复制，升级保留用户已有配置
$dataConfig = Join-Path $DataDir "config\settings.yaml"
$bundledConfig = Join-Path $InstallDir "_internal\config\settings.yaml"
if (-not (Test-Path -LiteralPath $dataConfig) -and (Test-Path -LiteralPath $bundledConfig)) {
    Copy-Item -LiteralPath $bundledConfig -Destination $dataConfig
    Write-Host "已复制默认配置模板: $dataConfig"
}
$dataEnv = Join-Path $DataDir ".env"
$envExample = Join-Path $InstallDir "_internal\config\.env.example"
if (-not (Test-Path -LiteralPath $dataEnv) -and (Test-Path -LiteralPath $envExample)) {
    Copy-Item -LiteralPath $envExample -Destination $dataEnv
    Write-Host "已创建 .env 模板，请填写真实密钥（不会打包进分发物）。" -ForegroundColor Yellow
}

# 让独立数据目录对所有启动方式（GUI / 调度任务 / 手动 CLI）一致生效
[Environment]::SetEnvironmentVariable("STANDARD_RPA_HOME", $DataDir, "User")
$env:STANDARD_RPA_HOME = $DataDir

$versionText = & $exePath --version
if ($LASTEXITCODE -ne 0) {
    throw "程序自检失败，无法执行 --version（退出码 $LASTEXITCODE）"
}
Write-Host ("程序版本: {0}" -f $versionText)

if (-not $SkipBrowser) {
    & $exePath install-browser
    if ($LASTEXITCODE -ne 0) {
        throw "Chromium 安装失败（退出码 $LASTEXITCODE）；可稍后重新执行: `"$exePath`" install-browser"
    }
    & $exePath browser-check
    if ($LASTEXITCODE -ne 0) {
        throw "Chromium 启动自检失败（退出码 $LASTEXITCODE）；请检查浏览器运行资源。"
    }
}

if ($CreateDesktopShortcut) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcutPath = Join-Path $desktop "StandardRPA.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $exePath
    $shortcut.WorkingDirectory = $InstallDir
    $shortcut.Description = "StandardRPA 标准查新助手"
    $shortcut.Save()
    Write-Host "已创建桌面快捷方式: $shortcutPath"
}

Write-Host ""
Write-Host "安装完成"
Write-Host ("  程序目录: {0}" -f $InstallDir)
Write-Host ("  数据目录: {0}" -f $DataDir)
Write-Host ("  配置文件: {0}" -f $dataConfig)
Write-Host ("  密钥文件: {0}" -f $dataEnv)
Write-Host "  启动 GUI: 双击 StandardRPA.exe 或桌面快捷方式"
Write-Host "  命令行示例: `"$exePath`" run-schedule --id daily"
