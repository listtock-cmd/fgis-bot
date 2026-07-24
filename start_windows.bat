@echo off
cd /d "%~dp0"
py -3 main.py
if errorlevel 1 (
  echo.
  echo Не удалось запустить приложение. Установите Python 3 с https://www.python.org/downloads/
  pause
)
