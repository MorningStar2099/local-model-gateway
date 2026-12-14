# 卸载 ModelHub 开机自启任务计划
$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "ModelHub" -Confirm:$false
Write-Output "[OK] 已移除开机自启任务计划: ModelHub"
