# 注册 ModelHub 开机自启（Windows 任务计划程序，仅当前用户登录时以托盘模式启动）
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $root "hub\.venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) {
    throw "找不到 $pyw，请先完成 hub/.venv 安装"
}

$action = New-ScheduledTaskAction -Execute $pyw -Argument "-m hub.desktop --tray" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

Register-ScheduledTask -TaskName "ModelHub" -Action $action -Trigger $trigger -Settings $settings -Description "ModelHub 本地模型总管家开机自启" -Force | Out-Null
Write-Output "[OK] 已注册开机自启任务计划: ModelHub"
