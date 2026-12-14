@echo off
chcp 65001 >nul
title 여우비서
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating Python environment...
  python -m venv .venv
  if errorlevel 1 (
    echo.
    echo Python was not found.
    echo Install Python from python.org and check "Add python.exe to PATH" during setup.
    pause
    exit /b 1
  )
)

rem Check required packages
".venv\Scripts\python.exe" -c "import telegram, openai, dotenv, httpx, PIL, playwright" >nul 2>&1
if errorlevel 1 (
  echo [1/3] Installing Python packages. This takes 2-5 minutes...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Package install failed. Check your internet connection and try again.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install ddgs >nul 2>&1
)

rem Check browser for Naver blog - use Edge if installed
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" goto browser_ready
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" goto browser_ready
".venv\Scripts\python.exe" -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(); b.close(); p.stop()" >nul 2>&1
if errorlevel 1 (
  echo [1/4] Downloading browser for Naver blog. This takes 2-5 minutes...
  ".venv\Scripts\python.exe" -m playwright install chromium
)
:browser_ready

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo.
  echo A new .env file was created and will open in Notepad.
  echo Fill in TELEGRAM_BOT_TOKEN, OPENAI_API_KEY and ALLOWED_USER_ID, save it,
  echo then run start.bat again.
  notepad .env
  pause
  exit /b 0
)

echo [2/3] Starting the bot. Press Ctrl+C to stop.
echo.
".venv\Scripts\python.exe" bot.py
echo.
echo The bot has stopped.
pause
