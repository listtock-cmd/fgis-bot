@echo off
cd /d "%~dp0"
py -3 -m pip install -r requirements.txt
py -3 web_app.py
if errorlevel 1 (
  echo.
  echo Не удалось запустить веб-приложение. Установите Python 3 и Java, затем повторите запуск.
  pause
)
