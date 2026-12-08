@echo off
setlocal
set "PYTHONUTF8=1"
set "YOLO_AUTOINSTALL=false"
set "PY=%LOCALAPPDATA%\DragonTrainer\%1\Scripts\python.exe"
if /i "%~1"=="cpu" (set "INDEX=cpu") else if /i "%~1"=="cuda" (set "INDEX=cu128") else (
  echo Usage: Train.cmd cpu^|cuda --output "new output folder" "camera dataset folder" [...]
  exit /b 2
)
if not exist "%PY%" (
  py -3.12 -m venv "%LOCALAPPDATA%\DragonTrainer\%1"
  if errorlevel 1 exit /b 1
)
"%PY%" -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/%INDEX%
if errorlevel 1 exit /b 1
"%PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 exit /b 1
if "%~2"=="--listen" (
  if exist "%LOCALAPPDATA%\DragonTrainer\runner.json" (
    "%PY%" -u "%~dp0runner.py"
  ) else (
    "%PY%" -u "%~dp0runner.py" --setup --device %~1
  )
  exit /b
)
"%PY%" -u "%~dp0trainer.py" --device %*
exit /b %errorlevel%
