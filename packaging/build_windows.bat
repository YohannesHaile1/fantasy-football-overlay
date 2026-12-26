@echo off
rem Builds dist\FantasyOverlay.exe on Windows.  Usage: double-click, or run from this folder.
cd /d "%~dp0"
copy /y ..\fantasy_overlay_setup_test.pyw FantasyOverlay.pyw >nul
python -m pip install --upgrade pillow resvg-py certifi pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name FantasyOverlay --icon icon.ico ^
    --collect-all resvg_py --collect-data certifi ^
    --distpath ..\dist --workpath build --specpath . FantasyOverlay.pyw
echo.
echo Done: ..\dist\FantasyOverlay.exe
