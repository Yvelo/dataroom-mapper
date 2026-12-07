@echo off
rem Dataroom Mapper - starts the local app (creates its Python environment on first run)
cd /d "%~dp0"
if not exist .venv (
  echo First run: creating the Python environment...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip >nul
)
rem Install or update the libraries (quick when nothing changed)
.venv\Scripts\python -m pip install -q -r requirements.txt
.venv\Scripts\python -m dataroom_mapper serve
pause
