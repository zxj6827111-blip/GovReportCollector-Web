@echo off
setlocal

cd /d "%~dp0"

echo ========================================================
echo       Building GovReportCollector.exe
echo ========================================================
echo.

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

python -m pip install -r requirements.txt
if errorlevel 1 goto :failed

if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

python -m PyInstaller --noconfirm GovReportCollector.spec
if errorlevel 1 goto :failed

echo.
echo ========================================================
echo Build complete.
echo Output: dist\GovReportCollector\GovReportCollector.exe
echo.
echo Notes:
echo - rules are bundled into the package.
echo - config.json is bundled as the default config for internal use.
echo - After first save, the app writes config.json next to the exe.
echo - Only send this package to trusted coworkers if it contains API keys.
echo - If browser rendering fails on another PC, install Chrome or run:
echo   python -m playwright install chromium
echo ========================================================
pause
exit /b 0

:failed
echo.
echo [ERROR] Build failed. Please check the messages above.
pause
exit /b 1
