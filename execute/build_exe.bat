@echo off
setlocal enabledelayedexpansion

echo ============================================
echo   Build marker_tool.exe
echo ============================================
echo.

:: Find Python 3
set "PYTHON_EXE="
python3 --version >nul 2>&1
if !ERRORLEVEL! EQU 0 (
    for /f "delims=" %%p in ('where python3 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%p"
    )
)
if not defined PYTHON_EXE (
    python --version >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        for /f "tokens=2" %%v in ('python --version 2^>^&1') do (
            if "%%v:~0,2%"=="3." (
                for /f "delims=" %%p in ('where python 2^>nul') do (
                    if not defined PYTHON_EXE set "PYTHON_EXE=%%p"
                )
            )
        )
    )
)

if not defined PYTHON_EXE (
    echo [ERROR] Python 3 not found.
    pause
    exit /b 1
)
echo [OK] Python: %PYTHON_EXE%

:: Install PyInstaller if needed
"%PYTHON_EXE%" -c "import PyInstaller" >nul 2>&1
if !ERRORLEVEL! NEQ 0 (
    echo Installing PyInstaller...
    "%PYTHON_EXE%" -m pip install pyinstaller -q
    if !ERRORLEVEL! NEQ 0 (
        echo [ERROR] Failed to install PyInstaller.
        pause
        exit /b 1
    )
)
echo [OK] PyInstaller ready.

:: Build
echo.
echo Building marker_tool.exe ...
cd /d "%~dp0.."

set "DIST=%~dp0."
set "BUILD=%~dp0build"
set "SCRIPT=%~dp0..\add_filename_marker.py"
echo Source: %SCRIPT%
echo Output: %DIST%

"%PYTHON_EXE%" -m PyInstaller --onefile --noconsole --name marker_tool --distpath "%DIST%" --workpath "%BUILD%" --specpath "%BUILD%" "%SCRIPT%"

if exist "%~dp0marker_tool.exe" (
    echo.
    echo ============================================
    echo   BUILD SUCCESS
    echo   %~dp0marker_tool.exe
    echo ============================================
    :: Clean up
    if exist "%~dp0build" rmdir /s /q "%~dp0build"
) else (
    echo.
    echo ============================================
    echo   BUILD FAILED
    echo   Check PyInstaller output above for errors.
    echo ============================================
)

echo.
echo Files ready for distribution:
echo   marker_tool.exe
echo   wwise_marker_tool.cmd.json
echo   install_to_wwise.bat
echo   run_standalone.bat
echo.
pause
