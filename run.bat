@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".env" (
    echo Файл .env не найден.
    echo Скопируйте .env.example в .env и заполните TELEGRAM_TOKEN и USER_ID.
    exit /b 1
)

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    python main.py
)
