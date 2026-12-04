@echo off
cd /d "%~dp0"
py -3 -c "import sys, tkinter; assert sys.version_info >= (3,10)"
if errorlevel 1 goto error
if not exist .venv\Scripts\python.exe py -3 -m venv .venv
if errorlevel 1 goto error
.venv\Scripts\python.exe -c "import discord,aiohttp"
if errorlevel 1 .venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto error
.venv\Scripts\python.exe setup_app.py
if errorlevel 1 goto error
exit /b 0
:error
echo Setup failed. Install Python 3.10 or newer with Tcl/Tk and the Python launcher.
pause
exit /b 1
