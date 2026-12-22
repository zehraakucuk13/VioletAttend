@echo off
setlocal
cd /d "%~dp0"
set "VIOLET_ATTEND_OPEN_BROWSER=1"
python app.py
if errorlevel 1 (
  echo.
  echo Violet Attend could not start. Make sure Python and the required packages are installed.
  pause
)
endlocal
