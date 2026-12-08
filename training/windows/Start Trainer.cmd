@echo off
setlocal
set "PROFILE=%LOCALAPPDATA%\DragonTrainer\runner.json"
if exist "%PROFILE%" (
  choice /C SE /M "Start trainer (S) or edit trainer settings (E)"
  if errorlevel 2 (
    py -3.12 "%~dp0runner.py" --edit-settings
    if errorlevel 1 (
      pause
      exit /b 1
    )
  )
  for /f "delims=" %%D in ('py -3.12 "%~dp0runner.py" --show-device') do set "DEVICE=%%D"
) else (
  choice /C CN /M "Train with CPU (C) or a supported NVIDIA GPU (N)"
  if errorlevel 2 (set "DEVICE=cuda") else (set "DEVICE=cpu")
)
if not defined DEVICE (
  echo Unable to read the trainer profile. Check Python 3.12 and the trainer configuration.
  pause
  exit /b 1
)
call "%~dp0Train.cmd" %DEVICE% --listen
pause
