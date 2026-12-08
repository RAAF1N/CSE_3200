@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw -B "%~dp0gui_app.py"
) else (
    start "" python -B "%~dp0gui_app.py"
)
