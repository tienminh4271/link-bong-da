@echo off
chcp 65001 >nul
cd /d "%~dp0"
python get_links.py
echo.
pause
