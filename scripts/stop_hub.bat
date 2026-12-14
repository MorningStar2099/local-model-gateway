@echo off
setlocal
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -like 'python*' -or $_.Name -like 'llama-swap*') -and ($_.CommandLine -like '*hub.desktop*' -or $_.CommandLine -like '*hub.main*' -or $_.CommandLine -like '*llama-swap.generated.yaml*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo ModelHub processes stopped.
endlocal
