@echo off
REM Starts the dashboard at http://localhost:8000  (run from the SPM-Project folder)
REM Also starts the local MOCK broker MCP server (fake data) on port 8765 for testing.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 ( echo Could not create the virtual environment. Is Python 3.11+ installed? & pause & exit /b 1 )
)
set "PY=%~dp0.venv\Scripts\python.exe"
"%PY%" -c "import uvicorn, fastapi, mcp, cryptography" 2>nul
if errorlevel 1 (
  echo Installing packages...
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 ( echo Package install failed. & pause & exit /b 1 )
)
if not exist spm.db "%PY%" scripts\seed_demo.py
start "SPM mock broker MCP (fake data)" /min "%PY%" scripts\mock_broker_mcp.py
start "" http://localhost:8000
"%PY%" -m uvicorn app.main:app --port 8000
