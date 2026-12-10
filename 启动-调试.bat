@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -u "%~dp0app\main.py"
pause
