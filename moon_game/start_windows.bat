@echo off
rem Who Stole the Moon? - Windows launcher. Double-click this file.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1

set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY (where python >nul 2>nul && set PY=python)
if not defined PY (
  echo.
  echo Python is not installed. Install Python 3.11 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during installation. Then double-click this file again.
  echo.
  pause
  exit /b 1
)

echo Installing / checking the two Python packages the game needs...
%PY% -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Could not install the packages. Check the internet connection and try again.
  pause
  exit /b 1
)

echo.
echo Starting the game. Keep this window open while you play; close it to stop the game.
echo Open in Chrome:  http://localhost:8020
echo.
start "" cmd /c "timeout /t 4 >nul & start "" http://localhost:8020"
%PY% server.py
pause
