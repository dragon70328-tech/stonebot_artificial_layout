@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0activate.ps1" %*
exit /b %ERRORLEVEL%
