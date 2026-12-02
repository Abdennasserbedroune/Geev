@echo off
cd /d "%~dp0"
if not exist .env (
  copy .env.example .env >nul
  echo .env created - open it, paste your TELEGRAM_TOKEN, then run start.bat again.
  notepad .env
  pause
  exit /b
)
python geev_bot.py
pause
