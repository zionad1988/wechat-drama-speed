@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYW="
for /f "delims=" %%P in ('where pythonw 2^>nul') do (
    if not defined PYW set "PYW=%%P"
    echo "%%P" | find /i "WindowsApps" >nul || (set "PYW=%%P" & goto :got_pyw)
)
:got_pyw

set "PY="
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY set "PY=%%P"
    echo "%%P" | find /i "WindowsApps" >nul || (set "PY=%%P" & goto :got_py)
)
:got_py

if not defined PY if not defined PYW (
    echo 未找到 Python，请确认已安装 Python 3.10+ 并加入 PATH。
    pause
    exit /b 1
)

if not defined PY goto :launch

"%PY%" "%~dp0app\main.py" --check-elevation
if not "%errorlevel%"=="2" goto :launch

echo 检测到微信以管理员权限运行，正在请求管理员权限启动插件...
set "GB_RUN_EXE=%PYW%"
if not defined GB_RUN_EXE set "GB_RUN_EXE=%PY%"
set "GB_APP_SCRIPT=%~dp0app\main.py"
set "GB_WORKDIR=%CD%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath $env:GB_RUN_EXE -ArgumentList ([char]34 + $env:GB_APP_SCRIPT + [char]34) -WorkingDirectory $env:GB_WORKDIR -Verb RunAs } catch { exit 1 }"
exit /b %errorlevel%

:launch
if defined PYW (
    start "" "%PYW%" "%~dp0app\main.py"
) else (
    start "" "%PY%" "%~dp0app\main.py"
)
exit /b 0
