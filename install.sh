#!/usr/bin/env bash
set -e

echo "=== CAI DAT LINH LUNG AI DISCORD BOT ==="
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "[!] Da tao file .env tu .env.example. Vui long dien Token, Webhook va API Key vao .env truoc khi chay!"
fi

echo "=== HOAN TAT CAI DAT ==="
echo "1. Kiem tra API Key: ./venv/bin/python3 test_gemini_keys.py"
echo "2. Chay thu bot:     ./venv/bin/python3 main.py"
