#!/usr/bin/env sh
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  python3 -m pip install -r requirements.txt
  python3 web_app.py
else
  echo "Не найден Python 3. Установите Python 3 и Java."
  read -r _
fi
