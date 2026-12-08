@echo off
title AI Subtitles
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
  "venv\Scripts\python.exe" app\server.py
) else (
  python app\server.py
)
if errorlevel 1 pause
