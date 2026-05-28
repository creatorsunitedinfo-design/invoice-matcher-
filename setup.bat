@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo === Initial Setup ===
echo.
echo [1/3] Installing Python packages...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Install failed.
    pause
    exit /b 1
)

echo.
echo [2/3] Preparing .env file...
if not exist .env (
    copy .env.example .env
    echo   .env created. Edit it if needed.
) else (
    echo   .env already exists.
)

echo.
echo [3/3] Generating sample data...
python scripts/generate_samples.py

echo.
echo DONE. Now double-click run.bat to launch.
pause
