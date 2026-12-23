@echo off
rem Clip Time: joins the good parts of the clips it has not done yet into one video. Set clip_time in config.toml to
rem this file to get a Clip Time button in the tray menu.
set PY=%~dp0.venv\Scripts\python.exe
if not exist "%PY%" set PY=python
"%PY%" "%~dp0clip_time.py" %*
pause
exit
