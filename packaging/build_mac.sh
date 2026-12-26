#!/bin/bash
# Builds FantasyOverlay.app on a Mac.
# Usage (in Terminal, from this folder):   bash build_mac.sh
# Needs Python 3 from https://www.python.org/downloads/ (includes Tk).
set -e
cd "$(dirname "$0")"
cp ../fantasy_overlay_setup_test.pyw FantasyOverlay.py
python3 -m pip install --upgrade pillow resvg-py certifi pyinstaller
python3 -m PyInstaller --noconfirm --windowed --name FantasyOverlay \
    --icon icon.png --collect-all resvg_py --collect-data certifi \
    --distpath ../dist --workpath build-mac --specpath . FantasyOverlay.py
echo
echo "Done: ../dist/FantasyOverlay.app"
echo "First launch: right-click the app > Open (it isn't from a registered developer)."
