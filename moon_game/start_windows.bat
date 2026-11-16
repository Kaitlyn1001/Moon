@echo off
rem Who Stole the Moon? - Windows launcher. Double-click this file.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1

rem Find a Python that really runs. Windows ships a "python" shortcut that only opens the
rem Microsoft Store and does nothing here, so each candidate must actually print something.
set PY=
py -3 -c "print(1)" >nul 2>nul && set PY=py -3
if not defined PY python -c "print(1)" >nul 2>nul && set PY=python
if not defined PY goto no_python
goto have_python

:no_python
echo.
echo Python is not installed on this computer (the "python" Windows finds is only a Microsoft Store shortcut).
echo 1. Download Python 3.12 from https://www.python.org/downloads/windows/
echo 2. Run the installer and TICK "Add python.exe to PATH" on the first screen, then "Install Now".
echo 3. Close this window and double-click this file again.
echo.
pause
exit /b 1

:have_python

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
