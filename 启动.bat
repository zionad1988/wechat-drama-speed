@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0app\main.py"
) else (
    start "" python "%~dp0app\main.py"
)
exit
