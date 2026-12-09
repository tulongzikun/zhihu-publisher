@echo off
setlocal
set "PROJECT_DIR=%~dp0"
set "PYTHON_EXE=%PROJECT_DIR%.venv\Scripts\python.exe"

if not exist "%PYTHON_EXE%" (
    echo Virtual environment not found. Run: py -3 -m venv .venv 1>&2
    exit /b 1
)

set "PYTHONPATH=%PROJECT_DIR%;%PYTHONPATH%"
"%PYTHON_EXE%" -m zhihu_publisher %*
exit /b %ERRORLEVEL%
