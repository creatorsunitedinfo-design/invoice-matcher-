@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo === Invoice Matcher ===
echo.
echo Starting Streamlit...
echo Browser will open at http://localhost:8501
echo (Press Ctrl+C to stop)
echo.
python -m streamlit run streamlit_app.py
pause
