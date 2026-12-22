# 卸载 StandardRPA：移除程序文件、计划任务与开机启动项；默认保留数据目录。
# 仅在显式提供 -PurgeData 时删除数据目录（配置、日志、数据库、下载）。
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$localAppData = [Environment]::GetFolderPath("LocalApplicationData")
if ([string]::IsNullOrWhiteSpace($InstallDir)) { $InstallDir = Join-Path $localAppData "Programs\StandardRPA" }
if ([string]::IsNullOrWhiteSpace($DataDir)) { $DataDir = Join-Path $localAppData "StandardRPA" }
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$DataDir = [IO.Path]::GetFullPath($DataDir)

function Assert-SafeRemovalPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { throw "拒绝删除空路径" }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd("\")
    $root = [IO.Path]::GetPathRoot($full).TrimEnd("\")
    if ($full -eq $root -or $full.Length -le $root.Length + 1) {
        throw "拒绝删除根目录或过短路径: $full"
    }
}

# 1) 删除 StandardRPA 自有计划任务
foreach ($taskName in @("StandardRPA-Schedule-Daily", "StandardRPA-Schedule-Monthly", "StandardRPA-Daily")) {
    try {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
            Write-Host ("已删除计划任务: {0}" -f $taskName)
        }
    } catch {
        Write-Warning ("删除计划任务 {0} 失败: {1}" -f $taskName, $_.Exception.Message)
    }
}

# 2) 删除当前用户开机启动项
try {
    $runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    if ($null -ne (Get-ItemProperty -Path $runKey -Name "StandardRPA" -ErrorAction SilentlyContinue)) {
        Remove-ItemProperty -Path $runKey -Name "StandardRPA" -ErrorAction Stop
        Write-Host "已删除开机启动项"
    }
} catch {
    Write-Warning ("删除开机启动项失败: {0}" -f $_.Exception.Message)
}

# 3) 删除程序目录（安装目录不含用户数据）
if (Test-Path -LiteralPath $InstallDir) {
    Assert-SafeRemovalPath $InstallDir
    Remove-Item -LiteralPath $InstallDir -Recurse -Force
    Write-Host ("已删除程序目录: {0}" -f $InstallDir)
}

# 4) 数据目录默认保留，显式 -PurgeData 才清理
if ($PurgeData) {
    if (Test-Path -LiteralPath $DataDir) {
        Assert-SafeRemovalPath $DataDir
        Remove-Item -LiteralPath $DataDir -Recurse -Force
        Write-Host ("已删除数据目录: {0}" -f $DataDir)
    }
    try { [Environment]::SetEnvironmentVariable("STANDARD_RPA_HOME", $null, "User") } catch { }
} else {
    Write-Host ("数据目录已保留: {0}" -f $DataDir)
    Write-Host "如需彻底清理，请重新执行并加 -PurgeData。"
}

Write-Host "共享的 Playwright 浏览器缓存（%LOCALAPPDATA%\ms-playwright）未自动删除；如无其他程序使用可手动清理。"
