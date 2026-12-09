@echo off
title KRONOS 24x7 Autonomous AI Clone
cd /d "%~dp0"

REM Launch standalone App Mode window once backend is ready
start "" /min powershell -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0open_kronos_window.ps1"

:loop
echo [%date% %time%] Starting KRONOS server on http://127.0.0.1:8000 ...
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
echo [%date% %time%] KRONOS stopped or crashed. Restarting in 3 seconds...
timeout /t 3 /nobreak >nul
goto loop
