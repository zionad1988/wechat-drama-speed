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

"%PY%" "%~dp0app\main.py" --check-elevation
if not "%errorlevel%"=="2" goto :run_debug

echo 检测到微信以管理员权限运行，正在请求管理员权限启动调试窗口...
set "GB_SELF=%~f0"
set "GB_WORKDIR=%CD%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath 'cmd.exe' -ArgumentList ('/c ' + [char]34 + $env:GB_SELF + [char]34) -WorkingDirectory $env:GB_WORKDIR -Verb RunAs } catch { exit 1 }"
if not errorlevel 1 exit /b 0
echo 未获得管理员权限，已取消启动。
pause
exit /b 1

:run_debug
"%PY%" -u "%~dp0app\main.py"
pause
