@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY set "PY=%%P"
    echo "%%P" | find /i "WindowsApps" >nul || (set "PY=%%P" & goto :got_py)
)
:got_py

if not defined PY (
    echo 未找到 Python，请确认已安装 Python 3.10+ 并加入 PATH。
    pause
    exit /b 1
)

"%PY%" -u "%~dp0app\main.py"
pause
