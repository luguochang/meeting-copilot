@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\backend\python.exe" -I -B -X utf8 "%~dp0app\launcher.py" --stop
exit /b %errorlevel%
