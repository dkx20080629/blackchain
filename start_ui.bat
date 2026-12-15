@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>nul && set "PY_CMD=py"
if not defined PY_CMD (
    where python >nul 2>nul && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found. Please install Python from https://www.python.org/
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] First run: creating virtual environment .venv ...
    %PY_CMD% -m venv .venv
)

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import requests, dotenv, eth_account" >nul 2>nul
    if errorlevel 1 (
        echo [INFO] Installing dependencies from requirements.txt ...
        ".venv\Scripts\python.exe" -m pip install --upgrade pip
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    )
    ".venv\Scripts\python.exe" web_ui.py %*
) else (
    echo [WARN] Falling back to system Python ^(BTC tracker and Web UI work without extra packages^).
    %PY_CMD% web_ui.py %*
)
