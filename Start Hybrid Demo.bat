@echo off
cd /d "%~dp0"
set PYTHON=
where py >nul 2>nul
if not errorlevel 1 set PYTHON=py -3
if not defined PYTHON (
  where python >nul 2>nul
  if not errorlevel 1 set PYTHON=python
)
if not defined PYTHON (
  echo Python was not found. Install it from https://www.python.org/downloads/ and start again.
  pause
  exit /b 1
)
%PYTHON% app\launch.py %*
if errorlevel 1 pause
