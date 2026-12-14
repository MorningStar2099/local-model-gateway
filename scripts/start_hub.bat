@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONPATH=%CD%"
start "" "%CD%\hub\.venv\Scripts\pythonw.exe" -m hub.desktop %*
endlocal
