@echo off
:: ──────────────────────────────────────────────────────────────────────────────
:: run_meditation.bat  — daily runner for the MEDITATION channel
:: Renders one new long-form meditation video and schedules it on YouTube.
:: Output is appended to log_meditation.txt in this folder.
::
:: Register once (runs every day at 10:00 local time):
::   schtasks /Create /TN "ytauto meditation" /TR "\"%~f0\"" /SC DAILY /ST 10:00
:: ──────────────────────────────────────────────────────────────────────────────

cd /d "%~dp0"

echo. >> log_meditation.txt
echo ============================================================ >> log_meditation.txt
echo [%date% %time%]  meditation run starting >> log_meditation.txt

python meditation_channel.py >> log_meditation.txt 2>&1

if %errorlevel% equ 0 (
    echo [%date% %time%]  Run SUCCEEDED >> log_meditation.txt
) else (
    echo [%date% %time%]  Run FAILED  ^(exit code %errorlevel%^) >> log_meditation.txt
)
