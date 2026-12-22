# 公共 PowerShell 函数（由其他脚本点源引用）。

function Get-UvExecutable {
    # 优先 PATH 中的 uv，找不到时回退到本机固定安装位置
    $uvCommand = Get-Command -Name "uv" -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($uvCommand) {
        return $uvCommand.Source
    }
    $fallback = "E:\Tools\uv-env\Scripts\uv.exe"
    if (Test-Path -LiteralPath $fallback) {
        return $fallback
    }
    return $null
}
