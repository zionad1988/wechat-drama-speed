@echo off
chcp 65001 >nul
cd /d "%~dp0"

call :resolve_python
if not defined PY (
    echo 未找到可用的 Python 3.8+，请先安装 Python 3.8+（建议 3.10+）并重试。
    pause
    exit /b 1
)

for %%I in ("%PY%") do set "PYW=%%~dpIpythonw.exe"
if exist "%PYW%" (
    start "" "%PYW%" "%~dp0app\main.py"
) else (
    start "" "%PY%" "%~dp0app\main.py"
)
exit /b 0

:resolve_python
set "PY="
set "PY_ANY="
set "ALLOW_STORE=0"
if exist "%~dp0runtime\python\python.exe" (
    set "PYTHONHOME="
    set "PYTHONPATH="
    set "PYTHONNOUSERSITE=1"
    call :check_py "%~dp0runtime\python\python.exe"
)
if defined PY exit /b 0
if exist "%~dp0.venv\Scripts\python.exe" call :check_py "%~dp0.venv\Scripts\python.exe"
if defined PY exit /b 0
if exist "%~dp0venv\Scripts\python.exe" call :check_py "%~dp0venv\Scripts\python.exe"
if defined PY exit /b 0
for /f "delims=" %%P in ('where python 2^>nul') do (
    call :check_py "%%~P"
    if defined PY exit /b 0
)
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    call :check_py "%%~P"
    if defined PY exit /b 0
)
for /f "tokens=1,* delims= " %%A in ('py -0p 2^>nul') do (
    call :parse_py_line "%%~B"
    if defined PY exit /b 0
)
for /d %%D in ("%LocalAppData%\Programs\Python\Python3*" "%LocalAppData%\Python\pythoncore-3.*" "%ProgramFiles%\Python3*" "C:\Python3*" "%USERPROFILE%\scoop\apps\python\current") do (
    if exist "%%~D\python.exe" call :check_py "%%~D\python.exe"
    if defined PY exit /b 0
)
if not defined PY_ANY (
    set "ALLOW_STORE=1"
    for /f "delims=" %%P in ('where python 2^>nul') do (
        call :check_py "%%~P"
        if defined PY exit /b 0
    )
)
if not defined PY set "PY=%PY_ANY%"
exit /b 0

:parse_py_line
set "CAND=%~1"
if not defined CAND exit /b 0
if "%CAND:~0,1%"=="*" (
    for /f "tokens=1,* delims= " %%X in ("%CAND%") do set "CAND=%%~Y"
)
if defined CAND call :check_py "%CAND%"
exit /b 0

:check_py
if not exist "%~1" exit /b 0
if "%ALLOW_STORE%"=="0" (
    echo "%~1" | find /i "WindowsApps" >nul && exit /b 0
)
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info>=(3,8) else 1)" >nul 2>nul || exit /b 0
if not defined PY_ANY set "PY_ANY=%~1"
"%~1" -c "import tkinter, frida, psutil, win32api" >nul 2>nul && set "PY=%~1"
exit /b 0
