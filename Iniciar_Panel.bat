@echo off
cd /d "%~dp0"
echo Iniciando Panel del Agente de Ventas Gmail en http://localhost:8000 ...
start "" http://localhost:8000
".venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8000
pause
