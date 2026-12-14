#!/usr/bin/env bash
# 맥/리눅스에서 실행:  bash start.sh
set -e
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 처음 한 번만 필요한 패키지를 설치합니다..."
  python3 -m venv .venv
  ./.venv/bin/python -m pip install --upgrade pip >/dev/null
  ./.venv/bin/python -m pip install -r requirements.txt
fi

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo ".env 파일을 만들었습니다. 열어서 값을 채운 뒤 다시 실행하세요."
  exit 0
fi

echo "[2/3] 봇을 시작합니다. 멈추려면 Ctrl+C."
exec ./.venv/bin/python bot.py
