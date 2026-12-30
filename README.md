# Fantasy Overlay

A small always-on-top desktop window that shows your ESPN fantasy football matchup live:
scores, projections, win probability, and every player's stats as the games happen.

It uses ESPN's free public (unofficial) data, so there's no API key, account or paid service to set up.
It runs on Windows and macOS.

## What it shows

- **Your matchup:** live scores, projections and win probability. Click the win bars to see how your odds have moved during the week.
- **Full lineup:** every starter next to their opponent, with box-score stats and a highlight on players in a live game.
- **Lineup warnings:** before kickoff, starters on bye, OUT, IR or doubtful are flagged, along with bench players who project higher.
- **Touchdown alerts:** a pop-up when a player in your matchup scores, with an optional sound.
- **Player cards:** click a player to see a color-coded game log, bio, depth chart and news. Drag the card's header out of the window to get a full-season view.
- **League standings:** the playoff bracket and standings table, from the trophy button.
- **Score ticker:** live NFL scores, the down and distance, and the ball spot. Click it to open the game on ESPN.
- **League history:** past seasons and head-to-head records. This needs the optional ESPN sign-in below.

It refreshes every 10 seconds while games are live and once a minute otherwise.

## Getting started

### Run it with Python

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/). It includes Tk, the window library the app uses.
2. Install the packages it needs:

   ```bash
   python -m pip install pillow resvg-py certifi
   ```

3. Run it:

   ```bash
   python fantasy_overlay_setup_test.pyw
   ```

   On Windows you can also double-click the file.

### Or build a standalone app

These build a single app file that runs without Python installed:

- **Windows:** run `packaging\build_windows.bat`. It creates `dist\FantasyOverlay.exe`.
- **macOS:** in Terminal, from the `packaging` folder, run `bash build_mac.sh`. It creates `dist/FantasyOverlay.app`. The first time, right-click the app and choose **Open**, because it isn't from a registered developer.

See `packaging/HOW_TO_RUN_ON_MAC.txt` for more on running it on a Mac.

## First launch

The setup window asks for your **league ID**. That's the number after `leagueId=` in your ESPN league's web address, and you can paste the whole address. Then pick your team.

Your league must be **viewable to the public**. If it isn't, ask the commissioner to change this in ESPN's League Settings.

### Optional: ESPN sign-in

League history, past seasons and custom uploaded team logos need your ESPN sign-in. In the app, open **Settings → ESPN sign-in** and follow the steps there to paste two browser cookies (`espn_s2` and `SWID`).

These cookies work like a password for your ESPN account:

- They are saved only on your computer, in the app's settings file.
- They are sent only to ESPN.
- Never share them or commit them to a repository.

## Using it

- Drag the top row to move the window, and drag a corner to resize it.
- Scroll over the matchup, or drag it left and right, to switch matchups.
- **_** switches between the full lineup and just the live players.
- The **trophy** button opens the standings, and the **gear** button opens Settings.
- Settings include opacity, always on top, touchdown alerts and Start with Windows.

## Your data

Your league, team, settings and sign-in are stored on your computer only.

When you run the built app, they're saved in your user settings folder:

| System  | Settings folder                                 |
| ------- | ----------------------------------------------- |
| Windows | `%APPDATA%\FantasyOverlay\`                     |
| macOS   | `~/Library/Application Support/FantasyOverlay/` |

When you run the script with Python, they're saved in `overlay_state_test.json` next to the script.
Git ignores that file (`.gitignore`), so it isn't committed by accident.

The app has no league built in, and nothing personal is part of the code.

## Tests

```bash
python -m unittest discover tests
```

The tests cover the lineup warnings, best-lineup math, refresh timing and display colors.
They need no network or window.

## Disclaimer

This is an unofficial fan project, not affiliated with or endorsed by ESPN.
It relies on ESPN's undocumented public endpoints, which can change at any time.
