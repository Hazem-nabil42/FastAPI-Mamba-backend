@echo off
echo Starting Mario GPT FastAPI Server...
cd /d "%~dp0"
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8000 --host 0.0.0.0
pause
