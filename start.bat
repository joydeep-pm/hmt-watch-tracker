@echo off
cd /d "%~dp0"

if not exist ".venv" (
    echo Creating Python virtual environment...
    py -3 -m venv .venv || python -m venv .venv
)

call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
python run.py %*
pause
