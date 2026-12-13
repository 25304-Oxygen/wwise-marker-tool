@echo off
echo ============================================
echo   Wwise Marker Tool - Install
echo ============================================
echo.

set "WWISE_DIR=%APPDATA%\Audiokinetic\Wwise"
set "TARGET_DIR=%WWISE_DIR%\Add-ons\Commands"

if not exist "%WWISE_DIR%" (
    echo [ERROR] Wwise user folder not found: %WWISE_DIR%
    echo.
    echo Make sure Wwise 2023.1 is installed and has been
    echo launched at least once to create the user folder.
    echo.
    pause
    exit /b 1
)

if not exist "%TARGET_DIR%" (
    echo Creating Add-ons\Commands folder...
    mkdir "%TARGET_DIR%"
)

set "SRC_DIR=%~dp0"

:: Clean up stale SOURCE-version files (run.bat / .py) that a previous
:: source install may have left. EXE version runs marker_tool.exe directly
:: (bundled Python) - leftover run.bat calling system python3 would break
:: this machine. cmd.json is overwritten by the exe version below.
echo Cleaning up stale source-version files...
if exist "%TARGET_DIR%\run.bat" (
    del /Q "%TARGET_DIR%\run.bat"
    echo [OK] Removed stale run.bat
)
if exist "%TARGET_DIR%\add_filename_marker.py" (
    del /Q "%TARGET_DIR%\add_filename_marker.py"
    echo [OK] Removed stale add_filename_marker.py
)
if exist "%TARGET_DIR%\template.json" (
    del /Q "%TARGET_DIR%\template.json"
    echo [OK] Removed stale template.json
)

echo Copying files...
copy /Y "%SRC_DIR%marker_tool.exe"              "%TARGET_DIR%\marker_tool.exe"              >nul
copy /Y "%SRC_DIR%wwise_marker_tool.cmd.json"   "%TARGET_DIR%\wwise_marker_tool.cmd.json"   >nul

echo.
echo ============================================
echo   INSTALL COMPLETE
echo ============================================
echo.
echo Installed to: %TARGET_DIR%
echo.
echo   marker_tool.exe
echo   wwise_marker_tool.cmd.json
echo.
echo This is the EXE version - marker_tool.exe bundles its own Python,
echo so the target machine needs NO Python environment at all.
echo.
echo RESTART Wwise, then access the tool at:
echo   Menu:     Extensions -^> Marker Tool (filename/object name)
echo   Right-click (on audio): Marker Tools -^> Marker Tool (filename/object name)
echo.
pause
exit /b 0
