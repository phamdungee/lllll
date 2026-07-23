@echo off
chcp 65001 >nul
title Auto Installer & Launcher for Shopee WebCheck VPS
color 0A

echo ====================================================
echo    TỰ ĐỘNG CÀI ĐẶT & CHẠY DỰ ÁN TRÊN WINDOWS VPS
echo ====================================================
echo.

cd /d "%~dp0"

:: 1. Kiểm tra Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [LỖI] Không tìm thấy Python! Vui lòng cài Python 3.11 trở lên và tích "Add python.exe to PATH".
    pause
    exit /b 1
)

:: 2. Tạo .venv nếu chưa có
if not exist ".venv" (
    echo [1/4] Đang tạo môi trường ảo Python (.venv)...
    python -m venv .venv
)

:: 3. Active .venv & Cài thư viện Python
echo [2/4] Đang cài đặt thư viện Python (requirements.txt)...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt

:: 4. Cài Chromium cho Playwright
echo [3/4] Đang kiểm tra và cài đặt Playwright Chromium Browser...
python -m playwright install chromium

:: 5. Cài gói Node.js nếu có node
node -v >nul 2>&1
if %errorlevel% equ 0 (
    echo [4/4] Đang cài đặt thư viện Node.js (package.json)...
    call npm install --production
    echo Starting Node API Server in separate window...
    start "Node API Server" cmd /k "node index.js"
) else (
    echo [CẢNH BÁO] Không tìm thấy Node.js, chỉ khởi chạy Python Bot.
)

echo.
echo ====================================================
echo    KHỞI CHẠY TELEGRAM BOT SHOPEE...
echo ====================================================
echo.

python bot.py

pause
