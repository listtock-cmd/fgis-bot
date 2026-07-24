#!/usr/bin/env sh
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  python3 main.py
else
  echo "Не найден Python 3. Установите его с https://www.python.org/downloads/"
  read -r _
fi
