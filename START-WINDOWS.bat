@echo off
rem One-click start for Windows: double-click this file.
rem It checks Python, FFmpeg and the packages, then opens the dashboard in your browser.
rem To only see what is ready:  START-WINDOWS.bat --check
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 launch.py %*
goto finished

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python launch.py %*
goto finished

:no_python
echo.
echo Python was not found on this computer.
echo Install it from https://www.python.org/downloads/windows/
echo - tick "Add python.exe to PATH" in the installer - then double-click this file again.
echo.
start "" https://www.python.org/downloads/windows/
pause
exit /b 1

:finished
if errorlevel 1 (
    echo.
    echo ytauto could not start. Read the lines above.
    pause
)
