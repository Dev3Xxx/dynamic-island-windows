@echo off
cd /d "%~dp0"
py -3 -m venv .venv || python -m venv .venv
if not exist .venv\Scripts\python.exe goto fail
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto fail
start "" .venv\Scripts\pythonw.exe dynamic_island.py
echo Done. Right-click the island to enable autostart.
pause
exit /b 0
:fail
echo Install failed. Check that Python is installed and see the errors above.
pause
exit /b 1
