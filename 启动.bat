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

set "BRAND=%~dp0绿泡泡短剧助手.exe"
if exist "%BRAND%" (
    start "" "%BRAND%" "%~dp0app\main.py"
) else if defined PYW (
    start "" "%PYW%" "%~dp0app\main.py"
) else (
    start "" "%PY%" "%~dp0app\main.py"
)
exit /b 0
