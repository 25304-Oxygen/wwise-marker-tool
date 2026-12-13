@echo off
setlocal enabledelayedexpansion

echo ============================================
echo   Wwise Marker Tool - Install to Wwise
echo ============================================
echo.

set "WWISE_DIR=%APPDATA%\Audiokinetic\Wwise"
set "TARGET_DIR=%WWISE_DIR%\Add-ons\Commands"
set "SRC_DIR=%~dp0"

:: Check Wwise user folder
if not exist "%WWISE_DIR%" (
    echo [ERROR] Wwise user folder not found.
    echo Make sure Wwise is installed and has been launched at least once.
    echo Expected: %WWISE_DIR%
    pause
    exit /b 1
)

:: Find Python 3 (must run BEFORE copying files, so a machine
:: without Python aborts cleanly instead of getting a broken run.bat)
echo Searching for Python 3...
set "PYTHON_EXE="

:: Try 1: python3 (must be 3.10+ - waapi-client 0.8.1 Requires-Python >=3.10)
python3 --version >nul 2>&1
if !ERRORLEVEL! EQU 0 (
    for /f "tokens=2" %%v in ('python3 --version 2^>^&1') do (
        set "PY_VER=%%v"
        :: split "X.Y[.Z]" into major + minor
        for /f "tokens=1,2 delims=." %%a in ("!PY_VER!") do (
            set "PY_MAJOR=%%a"
            set "PY_MINOR=%%b"
        )
        :: accept major>3 (future) OR major=3 AND minor>=10
        set "PY_MAJOR_OK="
        if !PY_MAJOR! GTR 3 set "PY_MAJOR_OK=1"
        if !PY_MAJOR! EQU 3 if !PY_MINOR! GEQ 10 set "PY_MAJOR_OK=1"
        if defined PY_MAJOR_OK (
            for /f "delims=" %%p in ('where python3 2^>nul') do (
                if not defined PYTHON_EXE (
                    set "PYTHON_EXE=%%p"
                    echo [OK] Found python3 3.10+: %%p
                )
            )
        ) else (
            echo [SKIP] python3 found but version !PY_VER! is below 3.10
        )
    )
)

:: Try 2: python fallback (same 3.10+ check)
if not defined PYTHON_EXE (
    python --version >nul 2>&1
    if !ERRORLEVEL! EQU 0 (
        for /f "tokens=2" %%v in ('python --version 2^>^&1') do (
            set "PY_VER=%%v"
            for /f "tokens=1,2 delims=." %%a in ("!PY_VER!") do (
                set "PY_MAJOR=%%a"
                set "PY_MINOR=%%b"
            )
            set "PY_MAJOR_OK="
            if !PY_MAJOR! GTR 3 set "PY_MAJOR_OK=1"
            if !PY_MAJOR! EQU 3 if !PY_MINOR! GEQ 10 set "PY_MAJOR_OK=1"
            if defined PY_MAJOR_OK (
                for /f "delims=" %%p in ('where python 2^>nul') do (
                    if not defined PYTHON_EXE (
                        set "PYTHON_EXE=%%p"
                        echo [OK] Found python 3.10+: %%p
                    )
                )
            ) else (
                echo [SKIP] python found but version !PY_VER! is below 3.10
            )
        )
    )
)

:: No Python 3 found - abort. This is the SOURCE version; without
:: system Python its generated run.bat would be a dead "python3" call.
:: Machines without Python must use the bundled EXE version instead.
if not defined PYTHON_EXE (
    echo.
    echo [ERROR] Python 3.10+ not found on this machine.
    echo.
    echo This is the SOURCE version and needs Python 3.10 or newer.
    echo waapi-client 0.8.1 requires 3.10 or newer to run.
    echo If this machine has NO Python, use the EXE version instead:
    echo   execute\install_to_wwise.bat
    echo   marker_tool.exe bundles its own Python - nothing to install.
    echo.
    echo Nothing was installed. The menu will NOT appear in Wwise.
    echo.
    pause
    exit /b 1
) else (
    echo.
    :: Create target folder (only now that Python is confirmed)
    if not exist "%TARGET_DIR%" (
        echo Creating Add-ons\Commands folder...
        mkdir "%TARGET_DIR%"
        echo [OK] Created: %TARGET_DIR%
        echo.
    )

    :: Old versions shipped template.json; built-in templates are used now.
    if exist "%TARGET_DIR%\template.json" (
        del /Q "%TARGET_DIR%\template.json"
        echo [OK] Removed stale template.json
    )

    :: Copy fixed files (SRC_DIR defined at top level - %SRC_DIR% inside
    :: a block would expand empty, as cmd parses the whole block at once)
    copy /Y "%SRC_DIR%add_filename_marker.py"    "%TARGET_DIR%\add_filename_marker.py"    >nul
    copy /Y "%SRC_DIR%wwise_marker_tool.cmd.json" "%TARGET_DIR%\wwise_marker_tool.cmd.json" >nul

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
echo   Menu: Extensions -^> Marker Tool (filename/object name)
echo   Right-click ^(on audio^): Marker Tools -^> Marker Tool (filename/object name)
echo.
pause
exit /b 0
