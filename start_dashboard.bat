@echo off
:: Start the ytauto dashboard (web UI, Telegram bot, schedulers) in this window.
:: Put a shortcut to this file in shell:startup to start it automatically at login.
cd /d "%~dp0"
title ytauto dashboard
python dashboard.py
