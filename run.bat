@echo off
setlocal

:: Try python3 first, fall back to python
python3 --version >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    set "PYTHON=python3"
) else (
    python --version >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        set "PYTHON=python"
    ) else (
        echo [ERROR] Python not found. Please install Python 3.
        exit /b 1
    )
)

%PYTHON% "%~dp0add_filename_marker.py"
