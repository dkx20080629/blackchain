#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if command -v python3 >/dev/null 2>&1; then
    PY_CMD="python3"
elif command -v python >/dev/null 2>&1; then
    PY_CMD="python"
else
    echo "[ERROR] Python 3.10+ not found. Please install Python first."
    exit 1
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    cp ".env.example" ".env"
    echo "[INFO] Created .env from .env.example"
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "[INFO] First run: creating virtual environment .venv ..."
    "$PY_CMD" -m venv .venv
fi

if [ -x ".venv/bin/python" ]; then
    if ! ".venv/bin/python" -c "import requests, dotenv, eth_account" >/dev/null 2>&1; then
        echo "[INFO] Installing dependencies from requirements.txt ..."
        ".venv/bin/python" -m pip install --upgrade pip
        ".venv/bin/python" -m pip install -r requirements.txt
    fi
    exec ".venv/bin/python" web_ui.py "$@"
else
    exec "$PY_CMD" web_ui.py "$@"
fi
