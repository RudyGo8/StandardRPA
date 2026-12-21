# 注册 Windows 计划任务：每天定时执行 scripts\run_daily.ps1。
# 任务名固定为 StandardRPA-Daily；重复执行会先删除同名任务再注册，保证幂等。
#
# 关于 -Highest：
#   默认以普通权限（Limited）运行。只有任务确实需要管理员令牌时才加 -Highest，
#   例如访问受保护目录、由管理员安装的浏览器目录等。注册/删除最高权限任务
#   必须从“以管理员身份运行”的 PowerShell 中执行；日常查新不需要 -Highest。

[CmdletBinding()]
param(
    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string]$Time = "08:30",  # 每天触发时间，24 小时制 HH:mm

    [switch]$Unregister,      # 只删除任务，不注册

    [string]$RunAsUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name,

    [switch]$Highest          # 以最高权限运行（通常需要管理员身份注册）
)

$ErrorActionPreference = "Stop"

$TaskName = "StandardRPA-Daily"
$TaskPath = "\"

# 删除任务：幂等，不存在也算成功。
if ($Unregister) {
    $existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
    if ($null -eq $existing) {
        Write-Host ("任务不存在，无需删除: {0}" -f $TaskName)
        return
    }
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Confirm:$false
    Write-Host ("已删除计划任务: {0}" -f $TaskName)
    return
}

# 注册前先确认被调用的脚本存在，避免注册一个必然失败的任务。
$repoRoot = Split-Path -Parent $PSScriptRoot
$runScript = Join-Path $repoRoot "scripts\run_daily.ps1"
if (-not (Test-Path -LiteralPath $runScript -PathType Leaf)) {
    throw "找不到日常运行脚本: $runScript"
}

# 动作：用 Windows PowerShell 5.1 执行 run_daily.ps1，固定工作目录为项目根。
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $runScript) `
    -WorkingDirectory $repoRoot

# 触发器：每天一次。
$runAt = [datetime]::ParseExact($Time, "HH:mm", [System.Globalization.CultureInfo]::InvariantCulture)
$trigger = New-ScheduledTaskTrigger -Daily -At $runAt

# 设置：允许电池供电时启动、错过尽快补跑、不允许并发、超时 2 小时。
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

# 以当前用户（或 -RunAsUser 指定用户）的交互式令牌运行。
# 不加 -Highest 时使用 Limited，避免不必要的提权。
$runLevel = if ($Highest) { "Highest" } else { "Limited" }
$principal = New-ScheduledTaskPrincipal `
    -UserId $RunAsUser `
    -LogonType Interactive `
    -RunLevel $runLevel

# 幂等：同名任务已存在时先删除。
$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Confirm:$false
    Write-Host ("已删除同名旧任务: {0}" -f $TaskName)
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -TaskPath $TaskPath `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "StandardRPA 每日标准查新任务" | Out-Null

# 输出注册结果。
$info = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $TaskPath
$nextRun = if ($null -ne $info.NextRunTime) {
    $info.NextRunTime.ToString("yyyy-MM-dd HH:mm:ss")
} else {
    "未计划"
}

Write-Host ""
Write-Host "计划任务注册成功"
Write-Host ("  任务名称: {0}" -f $TaskName)
Write-Host ("  运行用户: {0}" -f $RunAsUser)
Write-Host ("  触发时间: 每天 {0}" -f $Time)
Write-Host ("  运行级别: {0}" -f $runLevel)
Write-Host ("  下次运行: {0}" -f $nextRun)
if ($Highest) {
    Write-Host "  提示: 已使用最高权限，注册和删除都需要管理员 PowerShell。"
}
