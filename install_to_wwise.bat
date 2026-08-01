@echo off
setlocal enabledelayedexpansion

echo ============================================
echo   Wwise Marker Tool - Install to Wwise
echo ============================================
echo.

set "WWISE_DIR=%APPDATA%\Audiokinetic\Wwise"
set "TARGET_DIR=%WWISE_DIR%\Add-ons\Commands"

:: Check Wwise user folder
if not exist "%WWISE_DIR%" (
    echo [ERROR] Wwise user folder not found.
    echo Make sure Wwise is installed and has been launched at least once.
    echo Expected: %WWISE_DIR%
    pause
    exit /b 1
)

:: Create target folder
if not exist "%TARGET_DIR%" (
    echo Creating Add-ons\Commands folder...
    mkdir "%TARGET_DIR%"
    echo [OK] Created: %TARGET_DIR%
    echo.
)

:: Copy fixed files
set "SRC_DIR=%~dp0"

copy /Y "%SRC_DIR%add_filename_marker.py"    "%TARGET_DIR%\add_filename_marker.py"    >nul
copy /Y "%SRC_DIR%wwise_marker_tool.cmd.json" "%TARGET_DIR%\wwise_marker_tool.cmd.json" >nul

:: Find Python 3
echo Searching for Python 3...
set "PYTHON_EXE="

:: Try 1: python3
python3 --version >nul 2>&1
if !ERRORLEVEL! EQU 0 (
    for /f "delims=" %%p in ('where python3 2^>nul') do (
        if not defined PYTHON_EXE (
            set "PYTHON_EXE=%%p"
            echo [OK] Found python3: %%p
        )
    )
)

:: Try 2: python (must be 3.x, not 2.7)
if not defined PYTHON_EXE (
    python --version >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        for /f "tokens=2" %%v in ('python --version 2^>^&1') do (
            set "PY_VER=%%v"
            if "!PY_VER:~0,2!"=="3." (
                for /f "delims=" %%p in ('where python 2^>nul') do (
                    if not defined PYTHON_EXE (
                        set "PYTHON_EXE=%%p"
                        echo [OK] Found python 3.x: %%p
                    )
                )
            )
        )
    )
)

:: No Python 3 found
if not defined PYTHON_EXE (
    echo.
    echo [WARNING] Python 3 not found.
    echo.
    echo This tool requires Python 3 to communicate with Wwise via WAAPI.
    echo Install Python 3 from: https://www.python.org/downloads/
    echo Then re-run this installer.
    echo.
    echo Files have been copied. The menu will appear in Wwise
    echo but will not work until Python 3 is available.
    echo.
    set "PYTHON_EXE=python3"
) else (
    echo.
    :: Install waapi-client for the found Python
    echo Checking waapi-client...
    "%PYTHON_EXE%" -c "import waapi" >nul 2>&1
    if !ERRORLEVEL! NEQ 0 (
        echo Installing waapi-client...
        "%PYTHON_EXE%" -m pip install waapi-client -q
        "%PYTHON_EXE%" -c "import waapi" >nul 2>&1
        if !ERRORLEVEL! NEQ 0 (
            echo [WARNING] waapi-client install failed.
            echo The tool may not work. Try running:
            echo   "%PYTHON_EXE%" -m pip install waapi-client
        ) else (
            echo [OK] waapi-client installed.
        )
    ) else (
        echo [OK] waapi-client already available.
    )
    echo.
)

:: Generate run.bat with concrete Python path
> "%TARGET_DIR%\run.bat" echo @echo off
>> "%TARGET_DIR%\run.bat" echo "%PYTHON_EXE%" "%%~dp0add_filename_marker.py"

echo [OK] Installed successfully!
echo.
echo Files copied to: %TARGET_DIR%
echo.
echo   add_filename_marker.py
echo   wwise_marker_tool.cmd.json
echo   run.bat
echo.
echo RESTART Wwise, then find the tool at:
echo   Menu: Extensions -^> Add Filename Marker at 0s
echo   Right-click ^(on audio^): Marker Tools -^> Add Filename Marker at 0s
echo.
pause
exit /b 0
