@echo off
title Personal Finance Tracker
setlocal
rem Double-click launcher for Windows. Starts the watcher, dashboard, and
rem phone API in this window; closing the window or pressing Ctrl+C stops
rem all three services. Equivalent to start-local.ps1 in this folder.

cd /d "%~dp0.."
set "PYTHON=.venv-local\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo Local environment not found. Run scripts\setup-local.ps1 first.
  echo.
  pause
  exit /b 1
)

"%PYTHON%" "scripts\start_local.py" %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo.
  echo Finance stack stopped with exit code %EXIT_CODE%.
  pause
)
exit /b %EXIT_CODE%
