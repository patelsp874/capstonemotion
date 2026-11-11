@echo off
cd /d "%~dp0"
set PYTHON=
for %%v in (3.13 3.12 3.14) do (
  if not defined PYTHON (
    py -%%v -c "" >nul 2>nul && set PYTHON=py -%%v
  )
)
if not defined PYTHON (
  py -3 -c "" >nul 2>nul && set PYTHON=py -3
)
if not defined PYTHON (
  python -c "" >nul 2>nul && set PYTHON=python
)
if not defined PYTHON (
  echo Python was not found. Install Python 3.13 from https://www.python.org/downloads/ and start again.
  pause
  exit /b 1
)
%PYTHON% app\launch.py %*
if errorlevel 1 pause
