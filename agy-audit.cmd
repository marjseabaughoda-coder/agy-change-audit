@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "SCRIPT=%~dp0src\cli.py"

if defined AGY_AUDIT_PYTHON (
  if exist "%AGY_AUDIT_PYTHON%" (
    "%AGY_AUDIT_PYTHON%" -X utf8 "%SCRIPT%" %*
    exit /b %ERRORLEVEL%
  )
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python -X utf8 "%SCRIPT%" %*
  exit /b %ERRORLEVEL%
)

if exist "%USERPROFILE%\miniconda3\python.exe" (
  "%USERPROFILE%\miniconda3\python.exe" -X utf8 "%SCRIPT%" %*
  exit /b %ERRORLEVEL%
)

if exist "%USERPROFILE%\anaconda3\python.exe" (
  "%USERPROFILE%\anaconda3\python.exe" -X utf8 "%SCRIPT%" %*
  exit /b %ERRORLEVEL%
)

py -3 -X utf8 "%SCRIPT%" %*
exit /b %ERRORLEVEL%
