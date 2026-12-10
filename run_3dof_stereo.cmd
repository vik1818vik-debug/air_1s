@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
python app\virtual_screen.py --monitor 1 --stereo --capture
pause
