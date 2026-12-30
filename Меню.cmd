@echo off
cd /d "%~dp0"
where pyw.exe >nul 2>nul
if errorlevel 1 (
    echo Python for Windows with Tkinter is required.
    pause
    exit /b 1
)
start "" pyw.exe -3 gui.py
