@echo off
setlocal EnableExtensions DisableDelayedExpansion
title PDS Diary - Local
pushd "%~dp0" || goto failed
if not exist "github\app.py" (
  echo Extract the entire ZIP file before starting PDS Diary.
  goto failed
)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -E -s -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
  if not errorlevel 1 goto ready
)
py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 goto pylauncher
for %%P in ("%USERPROFILE%\anaconda3\python.exe" "%USERPROFILE%\miniconda3\python.exe" "%ProgramData%\anaconda3\python.exe" "%LocalAppData%\anaconda3\python.exe" "%LocalAppData%\Programs\Python\Python312\python.exe" "%LocalAppData%\Programs\Python\Python311\python.exe") do (
  if exist "%%~P" (
    "%%~P" -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
    if not errorlevel 1 (
      set "FOUND=%%~P"
      goto bypath
    )
  )
)
python -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if errorlevel 1 goto missing
python -E -s start_local.py
goto result
:ready
".venv\Scripts\python.exe" -E -s start_local.py
goto result
:pylauncher
py -3 -E -s start_local.py
goto result
:bypath
"%FOUND%" -E -s start_local.py
:result
if errorlevel 1 goto failed
popd
exit /b 0
:missing
echo Python 3.10+ required. See https://www.python.org/downloads/windows/
echo With Anaconda, open Anaconda Prompt here and run python start_local.py
:failed
echo See START_HERE.txt for help.
pause
exit /b 1
