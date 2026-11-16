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

echo Checking the two Python packages the game needs (anthropic, pyserial)...
%PY% -c "import anthropic, serial" >nul 2>nul
if not errorlevel 1 goto packages_ok

echo Installing them (needs the internet, about a minute)...
%PY% -m pip install --disable-pip-version-check -r requirements.txt
if not errorlevel 1 goto packages_ok
echo.
echo Trying again as a per-user install...
%PY% -m pip install --user --disable-pip-version-check -r requirements.txt
if not errorlevel 1 goto packages_ok
echo.
echo Could not install the packages. Take a photo of the messages above and send it to Claude.
echo The Python being used is:
%PY% -c "import sys; print(sys.executable, sys.version)"
pause
exit /b 1

:packages_ok
echo Packages OK.

echo.
echo Starting the game. Keep this window open while you play; close it to stop the game.
echo Open in Chrome:  http://localhost:8020
echo.
start "" cmd /c "timeout /t 4 >nul & start "" http://localhost:8020"
%PY% server.py
pause
