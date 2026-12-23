@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
set RESULT=%ERRORLEVEL%
if not defined CI pause
exit /b %RESULT%
