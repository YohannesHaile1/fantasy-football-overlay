"""
ESPN Fantasy Football live overlay (widget style).

Double-click this file (or the desktop shortcut) to run it.
Drag the top row to move it; drag the matchup left/right to switch matchups.
The gear (top right) opens settings; _ shows just live players; ✕ closes.
Uses ESPN's free public (unofficial) endpoints - no API key needed.
Needs:  pip install pillow resvg-py
"""

# ---------------------------------------------------------------- settings --
LEAGUE_ID = None                 # chosen in the setup window
SEASON = 2026
MY_TEAM_NAME = None              # chosen in the setup window
REFRESH_SECONDS = 10             # minimum 5
BEAT_PROJ = 0.15                 # points turn green once 15% above the pregame projection
START_OPACITY = 1.0              # 0.3 (very see-through) .. 1.0 (solid)
PLAYOFF_DEFAULTS = {"teams": 4, "start": 16, "champ": 17}
PLAYOFFS = dict(PLAYOFF_DEFAULTS)  # set from the setup screen (saved per user)
CACHE_ON = True                  # right-click > Cache data (saved per user)
# -----------------------------------------------------------------------------

import ctypes
import gzip
import io
import json
import math
import os
import ssl
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
import urllib.error
import urllib.request
import zlib

from PIL import Image, ImageDraw, ImageTk

try:
    import resvg_py
except ImportError:          # SVG logos fall back to initials
    resvg_py = None

REFRESH_SECONDS = max(5, REFRESH_SECONDS)
IDLE_REFRESH_SECONDS = 60        # when no game is live or about to start
SOON_MINUTES = 20                # "about to start": kickoff within this many minutes


def play_alert_sound(root):
    try:
        if IS_WIN:
            import winsound
            winsound.MessageBeep(0x40)                 # the Windows "asterisk" chime
        else:
            root.bell()
    except Exception:
        pass


def _startup_link():
    """Path of the shortcut in the Windows Startup folder (None elsewhere)."""
    if not IS_WIN:
        return None
    appdata = os.environ.get("APPDATA")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup",
                        "Fantasy Overlay.lnk") if appdata else None


def startup_enabled():
    link = _startup_link()
    return bool(link and os.path.exists(link))


def set_startup(on):
    """Add / remove a Startup-folder shortcut so the overlay opens when Windows starts.
    Returns True on success."""
    link = _startup_link()
    if not link:
        return False
    try:
        if not on:
            if os.path.exists(link):
                os.remove(link)
            return True
        if getattr(sys, "frozen", False):              # the built .exe
            target, args = sys.executable, ""
        else:                                          # running the script: use pythonw
            exe = sys.executable
            pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
            target, args = (pyw if os.path.exists(pyw) else exe), f'"{os.path.abspath(__file__)}"'
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:FO_LINK);"
              "$s.TargetPath=$env:FO_TARGET;$s.Arguments=$env:FO_ARGS;"
              "$s.WorkingDirectory=$env:FO_DIR;$s.Save()")
        env = dict(os.environ, FO_LINK=link, FO_TARGET=target, FO_ARGS=args,
                   FO_DIR=os.path.dirname(os.path.abspath(target if not args else __file__)))
        import subprocess
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                       check=True, capture_output=True, creationflags=0x08000000)  # no console
        return os.path.exists(link)
    except Exception:
        return False


def refresh_delay(now=None, scores=None):
    """Seconds until the next refresh: fast while a game is live or kicks off soon
    (or before the first scoreboard arrives), slow otherwise."""
    from datetime import datetime, timezone
    scores = NFL_SCORES if scores is None else scores
    if not scores:
        return REFRESH_SECONDS
    now = now or datetime.now(timezone.utc)
    for g in scores:
        if g["state"] == "in":
            return REFRESH_SECONDS
        if g["state"] == "pre":
            try:
                t = datetime.fromisoformat(g["date"].replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue
            if (t - now).total_seconds() <= SOON_MINUTES * 60:
                return REFRESH_SECONDS
    return IDLE_REFRESH_SECONDS

LEAGUE_URL = ("https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/"
              f"{SEASON}/segments/0/leagues/{LEAGUE_ID}")
NFL_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
HEADSHOT_URL = ("https://a.espncdn.com/combiner/i?img=/i/headshots/nfl/players/full/"
                "{pid}.png&w=96&h=70")
NFL_LOGO_URL = "https://a.espncdn.com/combiner/i?img=/i/teamlogos/nfl/500/{abbr}.png&w=80&h=80"

POSITIONS = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "D/ST"}
BENCH_SLOTS = {20, 21}  # bench, IR
SLOT_LABELS = {20: "BN", 21: "IR", 0: "QB", 2: "RB", 3: "RB/WR", 4: "WR", 5: "WR/TE", 6: "TE", 23: "FLEX",
               7: "OP", 16: "D/ST", 17: "K"}
SLOT_ORDER = [0, 2, 3, 4, 5, 6, 23, 7, 16, 17]

# colours (iOS dark widget look)
KEY = "#000001"       # transparent window key (corners)
PANEL = "#0f131a"     # same dark tone as the player card
BORDER = "#2a3340"
PILL = "#2a3340"
TRACK = "#2a3340"
WHITE = "#ffffff"
GREY = "#a3adbd"     # secondary text: readable on the dark panels
GREEN = "#30d158"
RED = "#ff453a"
GOLD = "#ffd60a"
LIVE_BG, LIVE_BAR = "#2b2719", "#f5b94f"   # full lineup: a player whose game is on
LOW_WIN = 0.20        # win-probability bar turns red below this
RANK_COLORS = {1: "#ffd60a", 2: "#e8ebf0", 3: "#d4884a"}   # gold, silver, bronze

W = 460               # window width
PAD = 22
SS = 3                # supersampling for smooth shapes

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
FONT = "Segoe UI" if IS_WIN else "Helvetica Neue" if IS_MAC else "DejaVu Sans"
# scoreboard numbers and titles: Bahnschrift (Windows' DIN-style face) where it exists
DISPLAY_FONT = "Bahnschrift" if IS_WIN else FONT
DISPLAY_KEYS = {"title", "score", "pts", "pct", "abbr"}


# ------------------------------------------------------------------ data ----
try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    SSL_CTX = None


# custom team logos members upload live here and need the ESPN sign-in to download
LOGIN_IMAGE_HOST = "https://mystique-api.fantasy.espn.com/"


def http_get(url):
    headers = {"User-Agent": "Mozilla/5.0"}
    if url.startswith(LOGIN_IMAGE_HOST):
        cookie = espn_cookie()
        if cookie:
            headers["Cookie"] = cookie
    return fetch_bytes(urllib.request.Request(url, headers=headers), 10)


def fetch_bytes(req, timeout):
    """Download a request's body, asking for it compressed (ESPN's JSON shrinks ~85%)
    and unpacking it here. HTTP errors are raised as usual."""
    req.add_header("Accept-Encoding", "gzip, deflate")
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        data = resp.read()
        enc = (resp.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip":
        return gzip.decompress(data)
    if enc == "deflate":
        try:
            return zlib.decompress(data)
        except zlib.error:                     # raw deflate without the zlib header
            return zlib.decompress(data, -zlib.MAX_WBITS)
    return data


def get_json(url):
    return json.loads(http_get(url).decode("utf-8"))


NFL_TEAMS = {1: "ATL", 2: "BUF", 3: "CHI", 4: "CIN", 5: "CLE", 6: "DAL", 7: "DEN", 8: "DET",
             9: "GB", 10: "TEN", 11: "IND", 12: "KC", 13: "LV", 14: "LAR", 15: "MIA", 16: "MIN",
             17: "NE", 18: "NO", 19: "NYG", 20: "NYJ", 21: "PHI", 22: "ARI", 23: "PIT", 24: "LAC",
             25: "SF", 26: "SEA", 27: "TB", 28: "WSH", 29: "CAR", 30: "JAX", 33: "BAL", 34: "HOU"}


def game_time(iso):
    """'2026-12-25T18:00Z' -> 'Fri 1:00 PM' in local time."""
    from datetime import datetime
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ""
    hour = t.hour % 12 or 12
    mins = f":{t.minute:02d}" if t.minute else ""
    return f"{t.strftime('%a')} {hour}{mins}{'AM' if t.hour < 12 else 'PM'}"


NFL_SCORES = []        # this week's games with scores, for the footer ticker


def team_text_color(team):
    """A team's color that reads on the dark panel: its primary color, or its alternate
    color when the primary is very dark (and the alternate isn't just white), lightened
    toward white until it is readable."""
    def rgb(key):
        h = (team.get(key) or "").lstrip("#")
        try:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) if len(h) == 6 else None
        except ValueError:
            return None

    def lum(c):
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    c, alt = rgb("color"), rgb("alternateColor")
    if c is None or (lum(c) < 70 and alt and lum(alt) >= 70 and min(alt) < 225):
        c = alt
    if c is None:
        return "#ffffff"
    import colorsys
    h, sat, v = colorsys.rgb_to_hsv(*(x / 255 for x in c))
    # brighten keeping the hue (so dark red stays red, not pink), then only if a dark
    # hue like navy is still hard to read, ease it toward white
    while v < 1 and lum(c) < 120:
        v = min(1.0, v + 0.05)
        c = tuple(round(x * 255) for x in colorsys.hsv_to_rgb(h, sat, v))
    while lum(c) < 105:
        c = tuple(round(x + (255 - x) * 0.12) for x in c)
    return "#%02x%02x%02x" % c


def nfl_games(week):
    """{proTeamId: game info} for this NFL week: state pre/in/post, opponent, kickoff,
    and the fraction of the game still to play (1 before kickoff, 0 when final).
    Also refreshes NFL_SCORES (every game with its score and clock)."""
    games = {}
    scores = []
    url = f"{NFL_SCOREBOARD_URL}?seasontype=2&week={week}"
    try:
        events = get_json(url).get("events", [])
    except Exception:
        events = get_json(NFL_SCOREBOARD_URL).get("events", [])
    for event in events:
        for comp in event.get("competitions", []):
            status = comp.get("status", {})
            state = status.get("type", {}).get("state", "pre")
            if state == "in":
                period = status.get("period", 1)
                clock = float(status.get("clock", 0) or 0)
                left = 0.0 if period > 4 else ((4 - period) * 900 + clock) / 3600
            else:
                left = 1.0 if state == "pre" else 0.0
            teams = comp.get("competitors", [])
            away = next((c for c in teams if c.get("homeAway") == "away"), None)
            home = next((c for c in teams if c.get("homeAway") == "home"), None)
            if away and home:
                stype = status.get("type", {})
                if state == "in":
                    per = status.get("period", 1)
                    if stype.get("name") == "STATUS_HALFTIME":
                        when = "Half"
                    elif stype.get("name") == "STATUS_END_PERIOD":
                        when = f"End Q{per}" if per <= 4 else "End OT"
                    else:
                        when = f"{'Q' + str(per) if per <= 4 else 'OT'} {status.get('displayClock', '')}".strip()
                elif state == "post":
                    when = "Final/OT" if status.get("period", 4) > 4 else "Final"
                else:
                    when = game_time(event.get("date", ""))
                # down & distance, colored for the team with the ball (live plays only)
                sit = comp.get("situation") or {}
                down, down_c, spot = "", WHITE, ""
                if state == "in" and stype.get("name") not in ("STATUS_HALFTIME", "STATUS_END_PERIOD"):
                    down = sit.get("shortDownDistanceText") or ""
                    spot = sit.get("possessionText") or ""      # where the ball is, e.g. "BUF 45"
                    has = str(sit.get("possession") or "")
                    side = away if has == str(away["team"].get("id")) else \
                        home if has == str(home["team"].get("id")) else None
                    if side:
                        down_c = team_text_color(side["team"])
                link = next((l_.get("href") for l_ in event.get("links", [])      # ESPN game page
                             if "desktop" in (l_.get("rel") or []) and "event" in (l_.get("rel") or [])), "")
                scores.append({"down": down, "dc": down_c, "spot": spot,
                               "rz": bool(sit.get("isRedZone")) and bool(down), "link": link,
                               "ids": {int(away["team"]["id"]), int(home["team"]["id"])},
                               "away": away["team"].get("abbreviation", ""),
                               "home": home["team"].get("abbreviation", ""),
                               "ac": team_text_color(away["team"]), "hc": team_text_color(home["team"]),
                               "as": away.get("score", ""), "hs": home.get("score", ""),
                               "state": state, "when": when, "date": event.get("date", "")})
            for c in teams:
                other = next((o for o in teams if o is not c), {})
                games[int(c["team"]["id"])] = {
                    "abbr": c["team"].get("abbreviation", ""),
                    "state": state,
                    "left": max(0.0, min(1.0, left)),
                    "opp": ("" if c.get("homeAway") == "home" else "@")
                           + other.get("team", {}).get("abbreviation", ""),
                    "when": game_time(event.get("date", "")),
                    "clock": status.get("type", {}).get("shortDetail", ""),
                }
    NFL_SCORES[:] = scores
    return games


def points_color(p):
    """Player points: never red; green once they're more than BEAT_PROJ above the
    pregame projection, white otherwise."""
    pre = p.get("pregame") or 0
    return GREEN if pre > 0 and p.get("points", 0) > pre * (1 + BEAT_PROJ) else WHITE


def player_stat(entry, scoring_period, source):
    """source 0 = actual points, 1 = pregame projection."""
    for s in entry["playerPoolEntry"]["player"].get("stats", []):
        if s.get("statSourceId") == source and s.get("scoringPeriodId") == scoring_period:
            return s.get("appliedTotal", 0.0)
    return None


def actual_stats(entry, scoring_period):
    for s in entry["playerPoolEntry"]["player"].get("stats", []):
        if s.get("statSourceId") == 0 and s.get("scoringPeriodId") == scoring_period:
            return s.get("stats", {}) or {}
    return {}


def stat_line(st, pos):
    """Compact box-score line from ESPN stat ids, e.g. '7/15, 66 YD, 1 TD'."""
    g = lambda k: int(round(st.get(str(k), 0) or 0))

    def join(parts):
        return ", ".join(p for p in parts if p)

    def td(n):
        return f"{n} TD" if n else ""

    passing = rushing = receiving = ""
    if g(0):
        passing = join([f"{g(1)}/{g(0)}", f"{g(3)} YD", td(g(4)), f"{g(20)} INT" if g(20) else ""])
    if g(23):
        rushing = join([f"{g(23)} CAR", f"{g(24)} YD", td(g(25))])
    if g(53) or g(58):
        receiving = join([f"{g(53)} REC", f"{g(42)} YD", td(g(43))])

    if pos == "K":
        return join([f"{g(83)}/{g(84)} FG", f"{g(86)}/{g(87)} XP"])
    if pos == "D/ST":
        return join([f"{g(99)} SACK", f"{g(95)} INT" if g(95) else "",
                     f"{g(96)} FR" if g(96) else "", f"{g(120)} PA"])
    order = {"QB": (passing, rushing, receiving), "RB": (rushing, receiving, passing)}
    parts = order.get(pos, (receiving, rushing, passing))
    if g(72):
        parts += (f"{g(72)} FUM",)
    line = "  ·  ".join(p for p in parts if p)
    return line or "No stats yet"


BAD_STATUS = {"OUT": "OUT", "INJURY_RESERVE": "IR", "SUSPENSION": "SUSPENDED"}
SWAP_MARGIN = 1.0      # a bench player must project this much higher to be suggested


def lineup_issues(starters, bench):
    """{starter id: (note, color)} for starters that can still be changed (game not started):
    a bye / OUT / IR / suspended / doubtful warning, and a bench player who can fill
    that slot and projects higher (or anyone healthy, when the starter is out)."""
    notes, bad = {}, {}
    for p in starters:
        if p["state"] not in ("pre", "bye"):
            continue
        inj = (p.get("injury") or "").upper()
        if p["state"] == "bye":
            notes[p["id"]], bad[p["id"]] = ("BYE WEEK", RED), True
        elif inj in BAD_STATUS:
            notes[p["id"]], bad[p["id"]] = (BAD_STATUS[inj], RED), True
        elif inj == "DOUBTFUL":
            notes[p["id"]], bad[p["id"]] = ("DOUBTFUL", GOLD), False
    cands = [b for b in bench if b["slot"] == 20 and b["state"] == "pre"
             and (b.get("injury") or "").upper() not in BAD_STATUS and b["pregame"] > 0]
    options = []                      # (gain, starter, bench player)
    for p in starters:
        if p["state"] not in ("pre", "bye"):
            continue
        for b in cands:
            if p["slot"] not in b.get("elig", []):
                continue
            gain = b["pregame"] - (0 if bad.get(p["id"]) else p["pregame"])
            if gain > (0 if bad.get(p["id"]) else SWAP_MARGIN):
                options.append((gain, p, b))
    used_s, used_b = set(), set()
    for gain, p, b in sorted(options, key=lambda o: -o[0]):
        if p["id"] in used_s or b["id"] in used_b:
            continue
        used_s.add(p["id"]); used_b.add(b["id"])
        first = notes.get(p["id"], ("", None))[0]
        note = f"{first} · " if first else ""
        notes[p["id"]] = (f"{note}↑ {b['short']} {b['pregame']:.1f}", RED if bad.get(p["id"]) else GOLD)
    return notes


def best_lineup(starters, bench):
    """Highest score possible from this roster's actual points, filling the same lineup
    slots with eligible players (bench included, IR excluded)."""
    slots = [p["slot"] for p in starters]
    pool = starters + [b for b in bench if b["slot"] == 20]
    # most restrictive slots first keeps the search small
    slots.sort(key=lambda sl: sum(1 for q in pool if sl in q.get("elig", []) or q["slot"] == sl))
    memo = {}

    def go(i, used):
        if i == len(slots):
            return 0.0
        key = (i, used)
        if key in memo:
            return memo[key]
        best = go(i + 1, used)                     # leave the slot empty
        for j, q in enumerate(pool):
            if not used >> j & 1 and (slots[i] in q.get("elig", []) or q["slot"] == slots[i]):
                best = max(best, q["points"] + go(i + 1, used | 1 << j))
        memo[key] = best
        return best

    return round(go(0, 0), 2)


TD_STATS = ("4", "25", "43", "101", "102")   # pass, rush, receiving, kick/punt return TDs


def touchdowns(st):
    """Touchdowns in an ESPN stat dict (used to spot new scores between refreshes)."""
    return sum(int(round(st.get(k, 0) or 0)) for k in TD_STATS)


def ordinal(n):
    if not n:
        return ""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def wl_record(w, l, t=0):
    """Win-loss record; the tie count is only shown when there is one."""
    return f"{w}-{l}-{t}" if t else f"{w}-{l}"


def fetch_league():
    base = get_json(LEAGUE_URL + "?view=mStatus&view=mTeam&view=mSettings&view=mStandings")
    scoring_period = base["scoringPeriodId"]
    matchup_period = base["status"]["currentMatchupPeriod"]
    teams = {t["id"]: t for t in base["teams"]}

    def team_name(t):
        return clean_name(t.get("name") or f'{t.get("location", "")} {t.get("nickname", "")}')

    my_id = next((tid for tid, t in teams.items()
                  if team_name(t).lower() == MY_TEAM_NAME.strip().lower()), None)
    if my_id is None:
        raise RuntimeError(f'Team "{MY_TEAM_NAME}" not found in league')

    data = get_json(LEAGUE_URL + "?view=mMatchupScore&view=mScoreboard"
                    f"&scoringPeriodId={scoring_period}")
    games = nfl_games(scoring_period)

    def side(t, mine):
        info = teams.get(t["teamId"], {})
        rec = info.get("record", {}).get("overall", {})
        starters, bench = [], []
        for e in t.get("rosterForCurrentScoringPeriod", {}).get("entries", []):
            slot = e.get("lineupSlotId")
            p = e["playerPoolEntry"]["player"]
            pos = POSITIONS.get(p.get("defaultPositionId"), "")
            g = games.get(p.get("proTeamId"))
            state = g["state"] if g else "bye"
            pts = player_stat(e, scoring_period, 0)
            if pts is None:
                pts = e["playerPoolEntry"].get("appliedStatTotal", 0.0) if state != "pre" else 0.0
            pregame = player_stat(e, scoring_period, 1) or 0.0
            left = g["left"] if g else 0.0
            if pos == "D/ST":
                short = f'{NFL_TEAMS.get(p.get("proTeamId"), "")} D/ST'
            elif not p.get("lastName"):
                short = p.get("fullName", "?")
            else:
                short = f'{p.get("firstName", "")[:1]}. {p["lastName"]}'
            (bench if slot in BENCH_SLOTS else starters).append({
                "id": p["id"],
                "name": p.get("fullName", "?"),
                "short": short,
                "pos": pos,
                "slot": slot,
                "team": g["abbr"] if g else NFL_TEAMS.get(p.get("proTeamId"), ""),
                "state": state,
                "game": f'{g["opp"]} {g["when"]}' if g else "BYE",
                "opp": g["opp"] if g else "BYE",
                "last": p.get("lastName") or p.get("fullName", "?"),
                "points": pts,
                "line": stat_line(actual_stats(e, scoring_period), pos),
                # same formula ESPN uses for live team projections
                "proj": pts + pregame * left,
                "pregame": pregame,
                "injury": p.get("injuryStatus") or e.get("injuryStatus") or "",
                "pro_id": p.get("proTeamId"),
                "mine": mine,
                "elig": [s_ for s_ in (p.get("eligibleSlots") or []) if s_ not in BENCH_SLOTS],
                "tds": touchdowns(actual_stats(e, scoring_period)),
            })
        players = sorted((p for p in starters if p["state"] == "in"), key=lambda p: -p["points"])
        return {
            "id": t["teamId"],
            "is_me": t["teamId"] == my_id,
            "abbrev": info.get("abbrev", "?"),
            "name": team_name(info),
            "logo": info.get("logo"),
            "seed": info.get("playoffSeed") or info.get("currentProjectedRank") or 0,
            "rank": ordinal(info.get("playoffSeed") or info.get("currentProjectedRank")),
            "record": wl_record(rec.get("wins", 0), rec.get("losses", 0), rec.get("ties", 0)),
            "score": t.get("totalPointsLive", t.get("totalPoints", 0.0)),
            "proj": t.get("totalProjectedPointsLive", t.get("totalProjectedPoints", 0.0)),
            "proj_start": t.get("totalProjectedPoints", 0.0),
            "win": t.get("winProbability"),
            "players": players,
            "starters": starters,
            "bench": bench,                 # bench (20) and IR (21): shown by scrolling the lineup
            "issues": lineup_issues(starters, bench),
            "best": best_lineup(starters, bench),
        }

    sched = base.get("settings", {}).get("scheduleSettings", {})
    regular_weeks = sched.get("matchupPeriodCount", 99)
    playoff_teams = sched.get("playoffTeamCount", 0) or 0
    total_rounds = max(1, math.ceil(math.log2(playoff_teams))) if playoff_teams > 1 else 1
    playoff_round = matchup_period - regular_weeks          # 1 = first playoff week

    def round_info(tier):
        """(title, subtitle, is_winners_bracket) for a playoff matchup, or None.
        Round names follow the playoff weeks chosen on the setup screen."""
        if not tier or tier == "NONE" or matchup_period < PLAYOFFS["start"]:
            return None
        left_rounds = PLAYOFFS["champ"] - matchup_period + 1
        playoff_round = matchup_period - PLAYOFFS["start"] + 1
        if tier == "WINNERS_BRACKET":
            if left_rounds <= 1:
                return "CHAMPIONSHIP", "For the title", True
            if left_rounds == 2:
                return "SEMIFINALS", "Win and you're in the final", True
            if left_rounds == 3:
                return "QUARTERFINALS", "Playoffs", True
            return f"PLAYOFFS · ROUND {playoff_round}", "Playoffs", True
        if tier == "WINNERS_CONSOLATION_LADDER":
            return ("3RD PLACE GAME" if left_rounds <= 1 else "CONSOLATION"), "Playoffs", False
        return "CONSOLATION", "Playing for pride", False

    matchups = []
    for m in data["schedule"]:
        if m.get("matchupPeriodId") != matchup_period or "away" not in m:
            continue
        home, away = m["home"], m["away"]
        mine = my_id in (home["teamId"], away["teamId"])
        # my matchup: my team on the left (and my players listed first)
        left, right = (away, home) if away["teamId"] == my_id else (home, away)
        entry = {"left": side(left, True), "right": side(right, False), "mine": mine,
                 "round": round_info(m.get("playoffTierType"))}
        matchups.insert(0, entry) if mine else matchups.append(entry)
    if not matchups:
        raise RuntimeError("No matchups this week")

    # standings (right side of the standings window)
    clinch = {"TOP_SEED": "*", "PLAYOFFS": "x", "DIVISION": "y", "ELIMINATED": "e"}
    standings = []
    for tid, t in teams.items():
        rec = t.get("record", {}).get("overall", {})
        streak = rec.get("streakLength", 0)
        stype = {"WIN": "W", "LOSS": "L", "TIE": "T"}.get(rec.get("streakType"), "")
        standings.append({
            "id": tid, "name": team_name(t), "logo": t.get("logo"), "is_me": tid == my_id,
            "seed": t.get("playoffSeed") or t.get("currentProjectedRank") or 99,
            "clinch": clinch.get(t.get("playoffClinchType") or "", ""),
            "record": wl_record(rec.get("wins", 0), rec.get("losses", 0), rec.get("ties", 0)),
            "pct": rec.get("percentage", 0.0), "pf": rec.get("pointsFor", 0.0),
            "pa": rec.get("pointsAgainst", 0.0),
            "streak": f"{stype}{streak}" if stype and streak else "-",
            "playoff_pct": (t.get("currentSimulationResults") or {}).get("playoffPct"),
        })
    standings.sort(key=lambda r: r["seed"])

    # every playoff-week game (scores + winner) for the bracket
    games = []
    for m in data["schedule"]:
        if "away" not in m or m.get("playoffTierType") != "WINNERS_BRACKET":
            continue
        h, a = m["home"], m["away"]
        games.append({"week": m["matchupPeriodId"], "home": h["teamId"], "away": a["teamId"],
                      "hp": h.get("totalPointsLive", h.get("totalPoints", 0.0)),
                      "ap": a.get("totalPointsLive", a.get("totalPoints", 0.0)),
                      "winner": m.get("winner", "UNDECIDED")})

    return {
        "league": base.get("settings", {}).get("name", "League"),
        "week": scoring_period,
        "period": matchup_period,
        "matchups": matchups,
        "standings": standings,
        "games": games,
    }


# ---------------------------------------------------------------- images ----
def clean_name(name):
    """Drop characters Tk can't draw (emoji skin tones and other non-BMP symbols)."""
    return "".join(ch for ch in name if ord(ch) <= 0xFFFF and ch not in "\ufe0f\u200d").strip()


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def load_any_image(raw, size):
    """Decode PNG/JPG/SVG bytes into an RGBA image that fits in size x size."""
    head = raw[:300].lstrip().lower()
    if head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head:
        if resvg_py is None:
            raise ValueError("no svg support")
        png = resvg_py.svg_to_bytes(svg_string=raw.decode("utf-8"), width=size * 2, height=size * 2)
        img = Image.open(io.BytesIO(bytes(png)))
    else:
        img = Image.open(io.BytesIO(raw))
    img = img.convert("RGBA")
    img.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(img, ((size - img.width) // 2, (size - img.height) // 2), img)
    return canvas


_BOLD_FONT = None


def _bold_font_file():
    global _BOLD_FONT
    if _BOLD_FONT is None:
        cands = ["C:/Windows/Fonts/bahnschrift.ttf", "C:/Windows/Fonts/segoeuib.ttf",
                 "/System/Library/Fonts/HelveticaNeue.ttc",
                 "/System/Library/Fonts/Helvetica.ttc",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        _BOLD_FONT = next((c for c in cands if os.path.exists(c)), "")
    return _BOLD_FONT


# metallic gradients: bright upper half, a sharp darker "horizon", brightening again below
METALS = {
    "silver": [(0.0, (255, 255, 255)), (0.46, (228, 233, 240)), (0.50, (132, 142, 158)),
               (0.78, (176, 185, 199)), (1.0, (240, 244, 250))],
    "gold":   [(0.0, (255, 250, 214)), (0.46, (255, 216, 74)), (0.50, (168, 118, 10)),
               (0.78, (222, 168, 34)), (1.0, (255, 232, 140))],
    "bronze": [(0.0, (255, 228, 200)), (0.46, (232, 160, 104)), (0.50, (128, 72, 34)),
               (0.78, (184, 114, 62)), (1.0, (240, 192, 150))],
}
RANK_METAL = {1: "gold", 2: "silver", 3: "bronze"}


def metal_text_image(text, px, metal="silver"):
    """Bold text filled with a polished-metal gradient (gold / silver / bronze)."""
    path = _bold_font_file()
    if not path or px < 6:
        return None
    from PIL import ImageFont
    ss = 3
    try:
        idx = 1 if path.endswith(".ttc") else 0        # bold face in Helvetica collections
        font = ImageFont.truetype(path, px * ss, index=idx)
    except Exception:
        return None
    try:                                               # variable fonts (Bahnschrift): bold
        font.set_variation_by_name("Bold")
    except Exception:
        pass
    asc, desc = font.getmetrics()
    w, h = int(font.getlength(text)) + 2 * ss, asc + desc
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((ss, 0), text, font=font, fill=255)
    # vertical gradient: bright top, cool grey middle band, light bottom
    stops = METALS.get(metal, METALS["silver"])
    box = mask.getbbox() or (0, 0, w, h)                 # where the letters actually are
    top_ink, bot_ink = box[1], max(box[1] + 1, box[3])
    grad = Image.new("RGB", (1, h))
    for y in range(h):
        t = min(1.0, max(0.0, (y - top_ink) / (bot_ink - top_ink)))
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                u = (t - t0) / (t1 - t0) if t1 > t0 else 0
                grad.putpixel((0, y), tuple(round(a + (b - a) * u) for a, b in zip(c0, c1)))
                break
    img = grad.resize((w, h)).convert("RGBA")
    img.putalpha(mask)
    return img.resize((max(1, w // ss), max(1, h // ss)), Image.LANCZOS)


def gear_icon(size, color="#a3adbd"):
    """Settings cog drawn with Pillow (supersampled for smooth edges)."""
    ss = 4
    n = size * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    g = ImageDraw.Draw(img)
    c = n / 2
    rgb = hex_rgb(color)
    r_out, r_in, r_hole = n * 0.46, n * 0.34, n * 0.15
    for i in range(8):                                   # teeth
        a = i * math.pi / 4
        w = n * 0.09
        dx, dy = math.cos(a), math.sin(a)
        px, py = -dy * w, dx * w
        x1, y1 = c + dx * r_in * 0.8, c + dy * r_in * 0.8
        x2, y2 = c + dx * r_out, c + dy * r_out
        g.polygon([(x1 + px, y1 + py), (x2 + px, y2 + py), (x2 - px, y2 - py), (x1 - px, y1 - py)],
                  fill=rgb)
    g.ellipse((c - r_in, c - r_in, c + r_in, c + r_in), fill=rgb)
    g.ellipse((c - r_hole, c - r_hole, c + r_hole, c + r_hole), fill=(0, 0, 0, 0))
    return img.resize((size, size), Image.LANCZOS)


def circle_crop(img, size, bg=PILL):
    """Crop to a circle with a grey disc behind (for headshots)."""
    big = size * SS
    w, h = img.size
    side_len = min(w, h)
    img = img.crop(((w - side_len) // 2, 0, (w - side_len) // 2 + side_len, side_len))
    img = img.convert("RGBA").resize((big, big), Image.LANCZOS)
    disc = Image.new("RGBA", (big, big), hex_rgb(bg) + (255,))
    disc.alpha_composite(img)
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.paste(disc, (0, 0), mask)
    return out.resize((size, size), Image.LANCZOS)


def shiny_trophy_icon(size, metal="gold"):
    """Trophy cup in polished metal: the METALS gradient (bright top, dark horizon band,
    light bottom) plus a white sheen streak down the left of the bowl."""
    n = size * SS
    s = n
    mask = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(mask)
    w = max(1, int(s * 0.07))
    d.arc((0.04 * s, 0.12 * s, 0.40 * s, 0.50 * s), 90, 270, fill=255, width=w)     # handles
    d.arc((0.60 * s, 0.12 * s, 0.96 * s, 0.50 * s), 270, 90, fill=255, width=w)
    d.pieslice((0.18 * s, -0.30 * s, 0.82 * s, 0.62 * s), 0, 180, fill=255)          # bowl
    d.rectangle((0.18 * s, 0.06 * s, 0.82 * s, 0.16 * s), fill=255)
    d.rectangle((0.45 * s, 0.60 * s, 0.55 * s, 0.78 * s), fill=255)                 # stem
    d.rounded_rectangle((0.26 * s, 0.78 * s, 0.74 * s, 0.94 * s), radius=0.04 * s, fill=255)
    stops = METALS.get(metal, METALS["gold"])
    top, bot = 0.06 * s, 0.94 * s
    grad = Image.new("RGB", (1, n))
    for y in range(n):
        t = min(1.0, max(0.0, (y - top) / (bot - top)))
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                u = (t - t0) / (t1 - t0) if t1 > t0 else 0
                grad.putpixel((0, y), tuple(round(a + (b - a) * u) for a, b in zip(c0, c1)))
                break
    img = grad.resize((n, n)).convert("RGBA")
    # sheen: a soft white streak on the left of the bowl, kept inside the cup
    sheen = Image.new("L", (n, n), 0)
    ImageDraw.Draw(sheen).ellipse((0.27 * s, 0.10 * s, 0.37 * s, 0.50 * s), fill=170)
    from PIL import ImageFilter, ImageChops
    sheen = ImageChops.multiply(sheen.filter(ImageFilter.GaussianBlur(n * 0.02)), mask)
    img = Image.composite(Image.new("RGBA", (n, n), (255, 255, 255, 255)), img, sheen)
    img.putalpha(mask)
    return img.resize((size, size), Image.LANCZOS)


def trophy_icon(size, color="#ffd60a", shade="#c99a06"):
    """Small trophy cup, drawn locally."""
    big = size * SS
    s = big
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c, dk = hex_rgb(color), hex_rgb(shade)
    w = max(1, int(s * 0.07))
    d.arc((0.04 * s, 0.12 * s, 0.40 * s, 0.50 * s), 90, 270, fill=dk, width=w)     # handles
    d.arc((0.60 * s, 0.12 * s, 0.96 * s, 0.50 * s), 270, 90, fill=dk, width=w)
    d.pieslice((0.18 * s, -0.30 * s, 0.82 * s, 0.62 * s), 0, 180, fill=c)          # bowl
    d.rectangle((0.18 * s, 0.06 * s, 0.82 * s, 0.16 * s), fill=c)
    d.rectangle((0.45 * s, 0.60 * s, 0.55 * s, 0.78 * s), fill=dk)                 # stem
    d.rounded_rectangle((0.26 * s, 0.78 * s, 0.74 * s, 0.94 * s), radius=0.04 * s, fill=c)
    return img.resize((size, size), Image.LANCZOS)


def league_icon(size):
    """Small green-edged shield with a football, drawn locally."""
    big = size * SS
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = big
    shield = [(0.08 * s, 0.05 * s), (0.92 * s, 0.05 * s), (0.92 * s, 0.5 * s),
              (0.5 * s, 0.97 * s), (0.08 * s, 0.5 * s)]
    d.polygon(shield, fill=hex_rgb("#34c759"))
    inner = [(0.17 * s, 0.13 * s), (0.83 * s, 0.13 * s), (0.83 * s, 0.47 * s),
             (0.5 * s, 0.86 * s), (0.17 * s, 0.47 * s)]
    d.polygon(inner, fill=hex_rgb("#1d3f8f"))
    d.ellipse((0.27 * s, 0.3 * s, 0.73 * s, 0.6 * s), fill=(255, 255, 255))
    d.line((0.36 * s, 0.45 * s, 0.64 * s, 0.45 * s), fill=hex_rgb("#1d3f8f"), width=max(1, s // 30))
    return img.resize((size, size), Image.LANCZOS)


# -------------------------------------------------------------------- UI ----
if getattr(sys, "frozen", False):
    # packaged app: keep settings in the user's app-data folder (the app unpacks to a temp dir)
    if IS_WIN:
        _base = os.environ.get("APPDATA", os.path.expanduser("~"))
    elif IS_MAC:
        _base = os.path.expanduser("~/Library/Application Support")
    else:
        _base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    _state_dir = os.path.join(_base, "FantasyOverlay")
    os.makedirs(_state_dir, exist_ok=True)
    STATE_FILE = os.path.join(_state_dir, "overlay_state.json")
else:
    STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay_state_test.json")
CORNER = 16                       # px from a corner that counts as a resize handle
MOVE_ZONE_BOTTOM = 64     # base units: the title row (round / league bubble) moves the app
SWIPE_ZONE_BOTTOM = 190   # base units: team rows + win bars swipe between matchups
SWIPE_STEP = 70           # base units of horizontal drag per matchup
MIN_SCALE, MAX_SCALE = 0.6, 2.5

FONT_SIZES = {"team": 11, "title": 16, "pill": 12, "abbr": 15, "sub": 11, "score": 23, "pct": 14,
              "label": 10, "name": 12, "small": 10, "pts": 17, "foot": 10, "slot": 9, "opp": 9,
              "tiny": 8}


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(**values):
    state = load_state()
    state.update(values)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass


class Overlay:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Fantasy Overlay")
        self.root.overrideredirect(True)
        state = load_state()
        self.on_top_var = tk.BooleanVar(value=bool(state.get("on_top", True)))
        self.root.attributes("-topmost", self.on_top_var.get())
        try:                       # taskbar / Alt-Tab icon (used when not always on top)
            self._app_icon = ImageTk.PhotoImage(league_icon(64), master=self.root)
            self.root.iconphoto(True, self._app_icon)
        except Exception:
            pass
        self.root.attributes("-alpha", state.get("opacity", START_OPACITY))
        self.root.configure(bg=PANEL)

        self.scale = min(MAX_SCALE, max(MIN_SCALE, float(state.get("scale", 1.0))))
        x = state.get("x", self.root.winfo_screenwidth() - int(W * self.scale) - 30)
        y = state.get("y", 40)
        self.root.geometry(f"+{x}+{y}")

        self.cv = tk.Canvas(self.root, width=int(W * self.scale), height=200, bg=PANEL,
                            highlightthickness=0)
        self.cv.pack(side="left", anchor="n")
        # side panel: player card / standings live here while the full matchup is shown
        self.side = tk.Frame(self.root, bg=CARD_BG)
        self.side_div = tk.Frame(self.side, bg=BORDER, width=1)               # divider
        self.side_div.pack(side="left", fill="y")
        self.side_strip = tk.Frame(self.side, bg=PANEL, height=0)                # (no top bar)
        bar = self.side_bar = tk.Frame(self.side, bg=PANEL, height=PANEL_BAR_H)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        self.side_title = tk.Label(bar, text="", font=(FONT, 11, "bold"), fg=WHITE, bg=PANEL)
        self.side_title.pack(side="left", padx=14)
        close = tk.Label(bar, text="✕", font=(FONT, 13), fg=GREY, bg=PANEL, cursor="hand2", padx=12)
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._panel_x())
        close.bind("<Enter>", lambda e: close.configure(fg=WHITE))
        close.bind("<Leave>", lambda e: close.configure(fg=GREY))
        self.side_line = tk.Frame(self.side, bg=BORDER, height=1)
        self.side_line.pack(fill="x")
        self.side_body = tk.Frame(self.side, bg=CARD_BG)
        self.side_body.pack(fill="both", expand=True)
        self.panel = None            # (kind, view) of the open side panel
        self.panel_side = "right"    # panel opens left of the matchup if there's no room on the right
        self._lineup_x = None        # matchup's screen x while a panel is open on the left
        self._max_restore = None     # (scale, x, y) while fitted to the screen

        self.fonts = {k: tkfont.Font(family=DISPLAY_FONT if k in DISPLAY_KEYS else FONT, size=v, weight="bold")
                      for k, v in FONT_SIZES.items()}
        self._apply_font_scale()

        self.raw = {}         # url -> downloaded bytes (or None if failed)
        # photos/logos saved from earlier runs: draw instantly, no waiting on downloads
        with _card_lock:
            for key, (_t, val) in _card_cache.items():
                if key[0] == "img" and val:
                    self.raw[key[1]] = val
        self.fetching = set()
        self.photos = {}      # (key, px) -> ImageTk.PhotoImage or None
        self.masters = {}     # url -> large decoded PIL image
        self._widths = {}     # text width cache
        self.keep = []
        self.last = None
        self.index = 0        # which matchup is shown (0 = mine)
        self.hits = []        # clickable arrow boxes (base units)
        self.player_hits = [] # clickable player rows (base units) -> player card
        self.cards = {}       # player id -> open PlayerCard
        self.error = None
        self.updated = None
        self.busy = False
        self._foot_pos = None
        self.mode = None      # None | "move" | "resize"
        self._home_y = None   # where the user put it, if we nudged it up to fit
        self._pending = False

        # settings (shown on the Settings page, opened from the gear)
        self.standings = None
        self.settings_win = None     # Settings as its own window (minimized view)
        self.full_var = tk.BooleanVar(value=bool(state.get("full", True)))   # full matchup by default
        self.hide_times_var = tk.BooleanVar(value=bool(state.get("hide_times", False)))
        self.alerts_var = tk.BooleanVar(value=bool(state.get("td_alerts", True)))
        self.sound_var = tk.BooleanVar(value=bool(state.get("td_sound", False)))
        self.startup_var = tk.BooleanVar(value=startup_enabled())
        self._td_seen, self._td_week, self._toasts = {}, None, []
        self.cache_var = tk.BooleanVar(value=CACHE_ON)
        self.opacity = float(state.get("opacity", START_OPACITY))

        self.cv.bind("<Motion>", self._hover)
        self.cv.bind("<Leave>", lambda e: self.mode is None and self.cv.configure(cursor=""))
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        # settings open from the gear icon (top right); right-click does nothing
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind_all("<Button-4>", lambda e: e.widget is self.cv and self.scroll_lineup(-1))
        self.root.bind_all("<Button-5>", lambda e: e.widget is self.cv and self.scroll_lineup(1))

        self.render()
        self.refresh()
        self.root.after(REFRESH_SECONDS * 1000, self._tick)
        self.root.after(1000, self._clock)
        self.root.after(500, self._stay_on_top)

    def _set_opacity(self, v, save=True):
        self.opacity = v
        self.root.attributes("-alpha", v)
        if save:
            save_state(opacity=v)

    def _toggle_on_top(self):
        """Always on top (default) or a normal window that other apps can cover;
        a normal window also gets a taskbar button so it can be brought back."""
        on = bool(self.on_top_var.get())
        save_state(on_top=on)
        self._apply_window_style()
        for w in self._extra_windows():
            try:
                w.attributes("-topmost", on)
            except tk.TclError:
                pass

    def _extra_windows(self):
        wins = [c.win for c in self.cards.values() if not c.embedded]
        if self.standings is not None and not self.standings.embedded:
            wins.append(self.standings.win)
        if self.settings_win is not None:
            wins.append(self.settings_win.win)
        return [w for w in wins if w.winfo_exists()]

    def _apply_window_style(self, first=False):
        on = bool(self.on_top_var.get())
        self.root.attributes("-topmost", on)
        if not IS_WIN:
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = -20, 0x80, 0x40000
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            want = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW if on else \
                (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
            if want != style:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, want)
                # re-show so the taskbar picks up the change
                self.root.withdraw()
                self.root.after(30, self.root.deiconify)
            insert_after = ctypes.c_void_p(-1 if on else -2)      # TOPMOST / NOTOPMOST
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x2, 0x10, 0x20
            user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        except Exception:
            pass
        self._styled = True

    def refresh_settings_page(self):
        for page in (self.panel and self.panel[0] == "settings" and self.panel[1], self.settings_win):
            if page and page.win.winfo_exists():
                page.refresh_league()

    def open_history(self, team_id):
        """A league member's history (click their name or logo)."""
        if self.full_var.get():
            self.open_panel("history", lambda host: HistoryPage(self, team_id, host=host))
            return
        if getattr(self, "history_win", None) is not None and self.history_win.win.winfo_exists():
            self.history_win.win.destroy()
        self.history_win = HistoryPage(self, team_id)

    def toggle_settings(self):
        """Gear: the Settings page (side panel in the full view, own window when minimized)."""
        if self.full_var.get():
            if self.panel and self.panel[0] == "settings":
                self._panel_x()
                return
            self.open_panel("settings", lambda host: SettingsPage(self, host=host))
            return
        if self.settings_win is not None and self.settings_win.win.winfo_exists():
            self.settings_win.win.destroy()
            self.settings_win = None
            return
        self.settings_win = SettingsPage(self)

    def _toggle_cache(self):
        """Cache on: data/photos are kept on disk and prefetched. Off: everything is fetched
        fresh and nothing is saved (the saved cache file is deleted)."""
        global CACHE_ON
        CACHE_ON = bool(self.cache_var.get())
        save_state(cache=CACHE_ON)
        if CACHE_ON:
            self._prefetched = 0
            for url, raw in self.raw.items():          # photos already on screen
                if raw:
                    cache_put(("img", url), raw)
            threading.Thread(target=save_card_cache, daemon=True).start()
            if self.last:
                self._prefetch_images(self.last)
                self._prefetch(self.last)
        else:
            with _card_lock:
                _card_cache.clear()
            try:
                os.remove(card_cache_file())
            except OSError:
                pass

    def toggle_standings(self):
        if self.full_var.get():               # one-window app: standings is a side panel
            if self.panel and self.panel[0] == "standings":
                self.close_panel()
                return
            self.open_panel("standings", self._sized_standings)
            self.standings = self.panel[1]
            self._trim_standings(self.standings)
            self.root.after_idle(self.after_layout)
            save_state(standings_open=True)
            self.render()
            return
        if self.standings and self.standings.win.winfo_exists():
            self.standings.win.destroy()
            self.standings = None
            save_state(standings_open=False)
            self.render()
            return
        self.standings = StandingsWindow(self)
        save_state(standings_open=True)
        self.render()

    def _toggle_alerts(self):
        save_state(td_alerts=self.alerts_var.get())

    def _toggle_sound(self):
        save_state(td_sound=self.sound_var.get())
        if self.sound_var.get():
            play_alert_sound(self.root)              # let them hear it

    def _toggle_startup(self):
        if not set_startup(self.startup_var.get()):
            self.startup_var.set(startup_enabled())  # couldn't change it: show the real state

    # ------------------------------------------------------ touchdown alerts --
    def _check_touchdowns(self, data):
        """Pop up an alert when a starter in my matchup has more touchdowns than at the
        last refresh (green: my player, red: my opponent's)."""
        m = next((m for m in data.get("matchups", []) if m["left"].get("is_me")), None)
        if not m:
            return
        if self._td_week != data.get("week"):
            self._td_seen, self._td_week = {}, data.get("week")
        first = not self._td_seen
        for t in (m["left"], m["right"]):
            for p in t["starters"]:
                prev = self._td_seen.get(p["id"])
                self._td_seen[p["id"]] = (p.get("tds", 0), p["points"])
                if first or prev is None or p.get("tds", 0) <= prev[0]:
                    continue
                if self.alerts_var.get():
                    self._toast(p, t.get("is_me"), p["points"] - prev[1])

    def _toast(self, p, mine, gained):
        """Small card next to the overlay for a few seconds; click to dismiss."""
        color = GREEN if mine else RED
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=BORDER)
        body = tk.Frame(win, bg=PANEL)
        body.pack(padx=1, pady=1)
        tk.Frame(body, bg=color, width=5).pack(side="left", fill="y")
        box = tk.Frame(body, bg=PANEL, padx=12, pady=8)
        box.pack(side="left")
        tk.Label(box, text="TOUCHDOWN" + ("" if mine else " · OPPONENT"), font=(FONT, 9, "bold"),
                 fg=color, bg=PANEL, anchor="w").pack(fill="x")
        tk.Label(box, text=f"{p['name']}  ({p['team']})", font=(FONT, 13, "bold"), fg=WHITE, bg=PANEL,
                 anchor="w").pack(fill="x")
        gain = f"+{gained:.1f} pts  ·  " if gained > 0.05 else ""
        tk.Label(box, text=f"{gain}{p['line']}", font=(FONT, 10), fg=GREY, bg=PANEL, anchor="w",
                 width=34).pack(fill="x")
        win.update_idletasks()
        self._toasts = [t for t in self._toasts if t.winfo_exists()]
        stack = sum(t.winfo_height() + 6 for t in self._toasts)
        x = self.cv.winfo_rootx() + (self.cv.winfo_width() - win.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() - win.winfo_reqheight() - 8 - stack
        left, top, right, bottom = self._work_area()
        if y < top:                                    # no room above: show it below
            y = self.root.winfo_rooty() + self.root.winfo_height() + 8 + stack
        win.geometry(f"+{max(left, x)}+{y}")
        self._toasts.append(win)
        for w in (win, body, box, *box.winfo_children()):
            w.bind("<Button-1>", lambda e: win.destroy())
        win.after(8000, lambda: win.winfo_exists() and win.destroy())
        if self.sound_var.get():
            play_alert_sound(self.root)

    def _record_win(self, data):
        """Keep a sample of my win probability every couple of minutes (or when it moves),
        for the win-probability graph."""
        m = next((m for m in data.get("matchups", []) if m["left"].get("is_me")), None)
        if not m or m["left"].get("win") is None:
            return
        win = round(m["left"]["win"], 4)
        h = load_state().get("winhist") or {}
        if h.get("league") != LEAGUE_ID or h.get("week") != data.get("week"):
            h = {"league": LEAGUE_ID, "week": data.get("week"), "pts": []}
        pts = h["pts"]
        now = round(time.time())
        if pts and now - pts[-1][0] < 120 and abs(pts[-1][1] - win) < 0.005:
            return
        pts.append([now, win, round(m["left"]["score"], 2), round(m["right"]["score"], 2)])
        h["pts"] = pts[-3000:]
        save_state(winhist=h)
        if self.panel and self.panel[0] == "winprob":
            self.panel[1].render()

    def open_winprob(self):
        if not self.full_var.get():
            self.full_var.set(True)
            self._toggle_full()
        if self.panel and self.panel[0] == "winprob":
            self.close_panel()
            return
        self.open_panel("winprob", lambda host: WinProbPage(self, host=host))

    def _toggle_hide_times(self):
        save_state(hide_times=self.hide_times_var.get())
        self.render()

    # ----------------------------------------------------- always on top --
    def _stay_on_top(self):
        """Re-assert topmost every second so full-screen videos (browser, media
        players) can't bury the overlay. Doesn't steal focus. Exclusive-fullscreen
        games still can't be drawn over."""
        if not IS_WIN:
            return                  # macOS/Linux: plain always-on-top (-topmost) only
        if not getattr(self, "_styled", False):
            self._apply_window_style(first=True)
        login = getattr(self, "_login_win", None)
        if getattr(self, "setup_open", False) or not self.on_top_var.get() or \
                (login is not None and login.winfo_exists()):
            self.root.after(1000, self._stay_on_top)      # normal window: no nudging
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            HWND_TOPMOST = ctypes.c_void_p(-1)
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        except Exception:
            pass
        self.root.after(1000, self._stay_on_top)

    # ------------------------------------------------------ scale helpers --
    def _apply_font_scale(self):
        for k, f in self.fonts.items():
            f.configure(size=max(6, round(FONT_SIZES[k] * self.scale)))

    def measure(self, font, text):
        """Text width in base (unscaled) units."""
        size = self.fonts[font].cget("size")
        key = (font, size, text)
        if key not in self._widths:
            if len(self._widths) > 5000:
                self._widths.clear()
            self._widths[key] = self.fonts[font].measure(text)
        return self._widths[key] / self.scale

    def _stat_layout(self, line, room, proj):
        """How to show a player's box-score line between the name edge and the points
        column (room wide), next to the projection. Returns (top, rows, proj_dy, proj_font):
        top = y offset of the name and points, rows = [(dy, text, font)].
        One line if it fits (shrinking the projection, then the text, if needed);
        otherwise two lines: the main stat group on top with the full width, the rest
        below beside a small projection."""
        def compact(t):
            return t.replace(", ", " ")

        def fits(t, font, width):
            return self.measure(font, t) <= width

        one = room - 6
        for text, font, pfont in ((line, "opp", "small"), (line, "opp", "tiny"),
                                  (compact(line), "opp", "tiny"), (compact(line), "tiny", "tiny")):
            if fits(text, font, one - self.measure(pfont, proj)):
                return -10, [(11, text, font)], 11, pfont

        # two lines: split between stat groups, or inside the first group if it's too long
        words = [w for g in line.split("  ·  ") for w in (g.split(", ") + ["·"])][:-1]
        w2 = one - self.measure("tiny", proj)

        best = None
        # break between stat groups if possible (rushing / receiving), else inside one
        cuts = [c for c in range(len(words) - 1, 0, -1) if words[c] == "·"] + \
               [c for c in range(len(words) - 1, 0, -1) if "·" not in (words[c], words[c - 1])]
        for cut in cuts:
            a, b = words[:cut], words[cut:]
            if a[-1] == "·":
                a = a[:-1]
            if b and b[0] == "·":
                b = b[1:]
            l1 = ", ".join(a).replace(", ·, ", "  ·  ")
            l2 = ", ".join(b).replace(", ·, ", "  ·  ")
            for f in ("opp", "tiny"):
                for t1, t2 in ((l1, l2), (compact(l1), compact(l2))):
                    if fits(t1, f, one) and fits(t2, f, w2):
                        best = (t1, t2, f)
                        break
                if best:
                    break
            if best:
                break
        if best is None:                      # still too long: trim the second line
            g = line.split("  ·  ")
            t1 = self.fit("tiny", compact(g[0]), one)
            t2 = self.fit("tiny", compact("  ·  ".join(g[1:])), w2) if len(g) > 1 else ""
            best = (t1, t2, "tiny")
        t1, t2, f = best
        return -12, [(3, t1, f), (15, t2, f)], 15, "tiny"

    def fit(self, font, text, width):
        """Trim text with an ellipsis so it fits in width (base units)."""
        if self.measure(font, text) <= width:
            return text
        while text and self.measure(font, text + "…") > width:
            text = text[:-1]
        return text.rstrip(" ,·") + "…"

    def _set_scale(self, scale, final=False):
        self.scale = min(MAX_SCALE, max(MIN_SCALE, scale))
        self._apply_font_scale()
        if final:      # drop images at old sizes *before* drawing, so nothing on screen is freed
            self.photos = {k: v for k, v in self.photos.items() if k[-1] in self._sizes()}
        self.render()
        if final:
            self._save_state()

    def _sizes(self):
        return {round(n * self.scale) for n in (24, 40, 48, 54)}

    def _save_state(self):
        if self._max_restore:          # fitted to the screen: keep the normal size/position
            return
        x = self.cv.winfo_rootx() if self.panel and self.panel_side == "left" else self.root.winfo_x()
        save_state(x=x, y=self.root.winfo_y(), scale=round(self.scale, 3))

    # ----------------------------------------------------- move / resize --
    def _corner_at(self, x, y):
        w, h = self.cv.winfo_width(), self.cv.winfo_height()
        left, right = x <= CORNER, x >= w - CORNER
        top, bottom = y <= CORNER, y >= h - CORNER
        if (left or right) and (top or bottom):
            return ("n" if top else "s") + ("w" if left else "e")
        return None

    def _zone(self, y):
        """Which band of the overlay a point is in: 'move' (title row: drag to move the app),
        'swipe' (matchup + win bars: drag left/right to change matchup) or None."""
        by = y / self.scale
        if by < MOVE_ZONE_BOTTOM:
            return "move"
        if self.last and by < SWIPE_ZONE_BOTTOM:
            return "swipe"
        return None

    def _hover(self, e):
        if self.mode:
            return
        c = self._corner_at(e.x, e.y)
        if IS_WIN:
            cursors = {"nw": "size_nw_se", "se": "size_nw_se", "ne": "size_ne_sw", "sw": "size_ne_sw"}
        else:
            cursors = {"nw": "top_left_corner", "se": "bottom_right_corner",
                       "ne": "top_right_corner", "sw": "bottom_left_corner"}
        zone_cursor = {"move": "fleur", "swipe": "sb_h_double_arrow"}.get(self._zone(e.y), "")
        bx, by = e.x / self.scale, e.y / self.scale
        if any(x1 <= bx <= x2 and y1 <= by <= y2 for x1, y1, x2, y2, _ in self.hits):
            zone_cursor = "hand2"
        self.cv.configure(cursor=cursors.get(c, zone_cursor))

    def _press(self, e):
        self.corner = self._corner_at(e.x, e.y)
        # corners resize; the title row moves the app; the matchup band swipes between
        # matchups; anywhere else a press is just a click (players, arrows)
        self.mode = "resize" if self.corner else (self._zone(e.y) or "click")
        self.start = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y(),
                      self.cv.winfo_width(), self.cv.winfo_height(), self.scale)
        self._swipe_x = e.x_root

    def _motion(self, e):
        sx, sy, wx, wy, ww, wh, sscale = self.start
        if self.mode == "move":
            self.root.geometry(f"+{wx + e.x_root - sx}+{wy + e.y_root - sy}")
            return
        if self.mode == "swipe":
            # every SWIPE_STEP px of horizontal drag flips one matchup (drag left = next)
            step_px = SWIPE_STEP * self.scale
            moved = e.x_root - self._swipe_x
            if abs(moved) >= step_px:
                self.step(1 if moved < 0 else -1)
                self._swipe_x = e.x_root
            return
        if self.mode != "resize":
            return
        dx = e.x_root - sx
        dy = e.y_root - sy
        # use whichever drag direction is larger, signed toward "bigger"
        gx = dx if "e" in self.corner else -dx
        gy = dy if "s" in self.corner else -dy
        grow = gx if abs(gx * wh) >= abs(gy * ww) else gy * ww / wh
        self._target = sscale * (ww + grow) / ww
        if not self._pending:
            self._pending = True
            self.root.after(10, self._do_resize)

    def _do_resize(self):
        self._pending = False
        if self.mode != "resize":
            return
        sx, sy, wx, wy, ww, wh, _ = self.start
        self._set_scale(self._target)
        self.root.update_idletasks()
        nw, nh = self.cv.winfo_reqwidth(), self.cv.winfo_reqheight()
        # keep the opposite corner pinned
        nx = wx + ww - nw if "w" in self.corner else wx
        ny = wy + wh - nh if "n" in self.corner else wy
        self.root.geometry(f"+{nx}+{ny}")

    def _toggle_full(self):
        full = self.full_var.get()
        save_state(full=full)
        settings_open = (self.panel and self.panel[0] == "settings") or \
            (self.settings_win is not None and self.settings_win.win.winfo_exists())
        if self.settings_win is not None and self.settings_win.win.winfo_exists():
            self.settings_win.win.destroy()
        self.settings_win = None
        if not full:
            if self._max_restore:
                self.toggle_fit_screen()
            self.close_panel()
            if settings_open:
                self.settings_win = SettingsPage(self)
        elif settings_open:
            self.open_panel("settings", lambda host: SettingsPage(self, host=host))
        else:                       # bring an open card / standings window into the app
            card = next((c for c in self.cards.values() if c.win.winfo_exists() and not c.detached), None)
            st_open = self.standings is not None and self.standings.win.winfo_exists() \
                and not self.standings.embedded
            if st_open:
                self.standings.win.destroy()
                self.standings = None
            if card:
                p = card.p
                card.win.destroy()
                self.cards.clear()
                self.open_player(p)
            elif st_open:
                self.toggle_standings()
        self.render()

    def _render_lineup(self, me, opp, y, texts, imgs):
        """Full lineup: every starter side by side by slot (like ESPN's matchup page)."""
        mid = W // 2
        issues = me.get("issues", {}) if me.get("is_me") else {}
        self.shapes.append(("line", (PAD, y, W - PAD, y), BORDER))
        y += 8
        rows = []
        slots = SLOT_ORDER + sorted({p["slot"] for p in me["starters"] + opp["starters"]}
                                    - set(SLOT_ORDER))
        for slot in slots:
            L = [p for p in me["starters"] if p["slot"] == slot]
            R = [p for p in opp["starters"] if p["slot"] == slot]
            for i in range(max(len(L), len(R))):
                rows.append((slot, L[i] if i < len(L) else None, R[i] if i < len(R) else None))
        if not rows:
            texts.append((PAD, y + 12, "No lineup yet", "name", GREY, "w"))
            return y + 28
        rh, sh = 50, 30                           # player row / section separator heights
        view_h = rh * len(rows)                   # window height = the starters, always
        rows = [("row",) + r for r in rows]
        for slot, label in ((20, "BENCH"), (21, "INJURED RESERVE")):   # bench, then IR
            L = [p for p in me.get("bench", []) if p["slot"] == slot]
            R = [p for p in opp.get("bench", []) if p["slot"] == slot]
            if L or R:
                rows.append(("sep", label))
            for i in range(max(len(L), len(R))):
                rows.append(("row", slot, L[i] if i < len(L) else None, R[i] if i < len(R) else None))
        heights = [rh if r[0] == "row" else sh for r in rows]
        # furthest scroll: the last rows exactly fill the view
        last, acc = len(rows), 0
        while last > 0 and acc + heights[last - 1] <= view_h:
            last -= 1
            acc += heights[last]
        self.lineup_max = last
        self.lineup_off = min(max(0, getattr(self, "lineup_off", 0)), self.lineup_max)
        shown, acc = [], 0
        for r, h_ in zip(rows[self.lineup_off:], heights[self.lineup_off:]):
            if acc + h_ > view_h:
                break
            shown.append(r)
            acc += h_
        top = y
        if self.lineup_max:                       # slim scroll indicator on the right edge
            track = (W - 6, top + 2, W - 3, top + view_h - 2)
            self.shapes.append(("pill", track, "#19202b"))
            span, total = track[3] - track[1], sum(heights)
            th = max(24, span * view_h / total)
            ty = track[1] + (span - th) * sum(heights[:self.lineup_off]) / max(1, total - view_h)
            ty = min(ty, track[3] - th)
            self.shapes.append(("pill", (W - 6, ty, W - 3, ty + th), "#4f5b6e"))
        cw = 22                                   # half-width of the slot column
        photo_sz = 34                             # layout slot for the photo (text positions)
        pic = 40                                  # actual photo size; extra spills into the margin
        name_w = mid - cw - 4 - 33 - PAD - photo_sz - 6
        for item in shown:
            if item[0] == "sep":                  # section header: BENCH / INJURED RESERVE
                self.shapes.append(("rect", (PAD - 10, y + 4, W - PAD + 10, y + sh - 4), "#19202b"))
                self.shapes.append(("rect", (PAD - 10, y + 4, PAD - 7, y + sh - 4),
                                    RED if item[1] != "BENCH" else "#5d697c"))
                texts.append((PAD + 2, y + sh / 2, item[1], "label", WHITE, "w"))
                week_done = all(p["state"] in ("post", "bye") for p in me["starters"] + me.get("bench", []))
                if item[1] == "BENCH" and me.get("is_me") and me.get("best") and week_done:
                    started = sum(p["points"] for p in me["starters"])
                    extra = me["best"] - started
                    if extra > 0.05:               # points the best lineup would have added
                        texts.append((W - PAD, y + sh / 2, f"Best lineup {me['best']:.1f}  (+{extra:.1f})",
                                      "label", GOLD, "e"))
                y += sh
                continue
            _, slot, lp, rp = item
            self.shapes.append(("rect", (mid - cw, y, mid + cw, y + rh), "#141922"))
            cy = y + rh // 2
            texts.append((mid, cy, SLOT_LABELS.get(slot, "?"), "slot", GREY, "center"))
            for p, left in ((lp, True), (rp, False)):
                ix = PAD - (pic - photo_sz) if left else W - PAD + (pic - photo_sz)   # photo edge
                nx = PAD + photo_sz + 6 if left else W - PAD - photo_sz - 6
                px = mid - cw - 4 if left else mid + cw + 4
                na, pa = ("w", "e") if left else ("e", "w")
                if p is None:
                    if slot not in BENCH_SLOTS:     # empty bench spots are just left blank
                        texts.append((nx, cy, "Empty", "name", GREY, na))
                    continue
                rx1, rx2 = (PAD - 8, mid - cw) if left else (mid + cw, W - PAD + 8)
                self.player_hits.append((rx1, cy - rh / 2, rx2, cy + rh / 2, p))
                if p["state"] == "in":     # playing now: highlighted box + accent bar (like ESPN)
                    bx1, bx2 = (1, mid - cw) if left else (mid + cw, W - 1)
                    self.shapes.append(("rect", (bx1, cy - rh / 2 + 1, bx2, cy + rh / 2 - 1), LIVE_BG))
                    ax1 = bx1 if left else bx2 - 4
                    self.shapes.append(("rect", (ax1, cy - rh / 2 + 1, ax1 + 4, cy + rh / 2 - 1), LIVE_BAR))
                photo = self.player_photo(p, pic)
                if photo:
                    imgs.append((ix, cy, photo, "w" if left else "e"))
                else:
                    x0 = ix if left else ix - pic
                    self.shapes.append(("pill", (x0, cy - pic / 2, x0 + pic, cy + pic / 2), PILL))
                name = p["short"] if self.measure("name", p["short"]) <= name_w else p["last"]
                if p["state"] in ("pre", "bye"):
                    sub = p["opp"] if self.hide_times_var.get() else p["game"]
                else:
                    sub = p["line"]
                sub_col = GREY
                note = issues.get(p["id"]) if slot not in BENCH_SLOTS else None
                if note:                           # lineup warning / better bench option
                    sub, sub_col = note
                # live: on-pace projection; final: back to the pregame projection
                proj = f"{(p['pregame'] if p['state'] == 'post' else p['proj']):.1f}"
                if p["state"] in ("pre", "bye") or note:
                    head_dy, lines, proj_dy, proj_font = -10, [(11, self.fit("opp", sub, name_w), "opp")], 11, "small"
                else:                              # box score: use all the room it needs
                    head_dy, lines, proj_dy, proj_font = self._stat_layout(sub, abs(px - nx), proj)
                texts.append((nx, cy + head_dy, self.fit("name", name, name_w), "name", WHITE, na))
                for dy, text, font in lines:
                    texts.append((nx, cy + dy, text, font, sub_col, na))
                if p["state"] in ("pre", "bye"):
                    texts.append((px, cy + head_dy, "-", "pts", GREY, pa))
                else:
                    texts.append((px, cy + head_dy, f"{p['points']:.1f}", "pts", points_color(p), pa))
                texts.append((px, cy + proj_dy, proj, proj_font, GREY, pa))
            y += rh
            self.shapes.append(("line", (PAD, y, mid - cw, y), BORDER))
            self.shapes.append(("line", (mid + cw, y, W - PAD, y), BORDER))
        return top + view_h + 4

    def _open_setup(self):
        if getattr(self, "setup_open", False):
            return
        self.setup_open = True

        def done(league, team, playoffs=None):
            apply_choice(league, team, playoffs)
            for page in (self.panel and self.panel[0] == "settings" and self.panel[1], self.settings_win):
                if page:
                    page.refresh_league()
            self.index = 0
            self.last = None          # show "Loading..." until the new league arrives
            self.render()
            self.refresh()

        def closed():
            self.setup_open = False

        run_setup(parent=self.root, on_done=done, on_close=closed,
                  league=LEAGUE_ID, team=MY_TEAM_NAME)

    def _wheel(self, e):
        if e.widget is not self.cv:
            return                # scrolling inside a player card / panel
        if e.delta:
            self.scroll_lineup(-1 if e.delta > 0 else 1)

    def scroll_lineup(self, rows):
        """Wheel over the full lineup: scroll down to bench and IR players (one row a notch).
        The window keeps its size; matchups are switched by swiping the matchup band."""
        if not self.full_var.get() or not getattr(self, "lineup_max", 0):
            return
        off = min(self.lineup_max, max(0, getattr(self, "lineup_off", 0) + rows))
        if off != self.lineup_off:
            self.lineup_off = off
            self.render()

    # ---------------------------------------------------------- side panel --
    def open_panel(self, kind, make):
        self.close_panel(render=False)
        if kind == "card":
            self.side_bar.pack_forget()
            self.side_line.pack_forget()
        elif not self.side_bar.winfo_ismapped():
            self.side_bar.pack(fill="x", before=self.side_body)
            self.side_line.pack(fill="x", before=self.side_body)
        lineup_x = self.cv.winfo_rootx()
        view = make(self.side_body)
        view.win.pack(fill="both", expand=True)
        self.panel = (kind, view)
        if kind == "standings":
            self.panel_title("League Standings")
        elif kind == "settings":
            self.panel_title("Settings")
        # right of the matchup if it fits on this monitor, otherwise on its left
        self.root.update_idletasks()
        left, top, right, bottom = self._work_area()
        pw = self.side.winfo_reqwidth()
        cw = self.cv.winfo_width()
        side = "right"
        if self._max_restore is None and lineup_x + cw + pw > right and lineup_x - pw >= left:
            side = "left"
        self.panel_side = side
        if side == "left":
            self.side_div.pack_configure(side="right")
            self.side.pack(side="left", fill="y", anchor="n", before=self.cv)
            self._lineup_x = lineup_x
            self.root.geometry(f"+{lineup_x - pw}+{self.root.winfo_y()}")
        else:
            self.side_div.pack_configure(side="left")
            self.side.pack(side="left", fill="y", anchor="n", after=self.cv)
            self._lineup_x = None
        self.render()
        self.root.after_idle(self.after_layout)
        self.root.after(150, self.after_layout)      # cards finish sizing a moment later

    def close_panel(self, render=True):
        if not self.panel:
            return
        kind, view = self.panel
        self.panel = None
        if kind == "standings":
            self.standings = None
        try:
            view.win.destroy()
        except tk.TclError:
            pass
        self.side.pack_forget()
        if self.panel_side == "left" and self._lineup_x is not None:
            self.root.geometry(f"+{self._lineup_x}+{self.root.winfo_y()}")   # matchup stays put
        self.panel_side, self._lineup_x = "right", None
        if render:
            self.render()
            self.root.after_idle(self.after_layout)

    def card_height(self):
        """Height for a player card beside the matchup: the matchup's height minus the panel bar."""
        self.root.update_idletasks()
        return max(480, self.cv.winfo_reqheight())

    def _standings_layout(self, st):
        """Bracket above the table, at the largest size (up to the matchup's own) that
        fits the matchup's height, so opening the standings never makes the window taller."""
        self.root.update_idletasks()
        lh = self.cv.winfo_reqheight()
        left, top, right, bottom = self._work_area()
        room = (right - left) - self.cv.winfo_reqwidth() - 1
        k = self.scale
        while k > 0.3:
            pw, ph = st.size_for(k, True)
            if ph <= lh and pw <= room:
                break
            k -= 0.01
        return round(k, 2), True

    def _sized_standings(self, host):
        st = StandingsWindow(self, host=host)
        st.set_layout(*self._standings_layout(st))
        return st

    def _trim_standings(self, st):
        """The estimate can be a few px off: step down until the panel really fits."""
        self.root.update_idletasks()
        lh = self.cv.winfo_reqheight()
        while st.k > 0.3 and self.side.winfo_reqheight() > lh:
            st.set_layout(round(st.k - 0.01, 2), True)
            self.root.update_idletasks()

    def _fit_standings(self):
        if self.panel and self.panel[0] == "standings" and not self._max_restore:
            st = self.panel[1]
            layout = self._standings_layout(st)
            if layout != (st.k, st.stack):
                st.set_layout(*layout)
            self._trim_standings(st)
            self.root.after_idle(self.after_layout)

    def _follow_height(self):
        if self.panel and self.panel[0] == "card":
            try:
                self.panel[1].set_height(self.card_height())
            except tk.TclError:
                pass

    def panel_title(self, text):
        self.side_title.configure(text=text)

    def after_layout(self):
        """The window changed size (panel opened/closed): refit to the screen if maximized,
        otherwise keep it fully on screen."""
        if self._max_restore:
            self._apply_fit_screen()
            return
        self.root.update_idletasks()
        left, top, right, bottom = self._work_area()
        cx, cy = self.root.winfo_x(), self.root.winfo_y()
        x, y = cx, cy
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        if self.panel and self.panel_side == "left" and self._lineup_x is not None:
            x = self._lineup_x - self.side.winfo_reqwidth()
        nx = max(left, min(x, right - w))
        ny = max(top, min(y, bottom - h))
        if (nx, ny) != (cx, cy):
            self.root.geometry(f"+{nx}+{ny}")

    def toggle_fit_screen(self):
        """□ button: the full app, fitted to the screen, with the league standings beside
        the matchup. Pressed again: back to the normal size, standings closed."""
        if self._max_restore:
            scale, x, y = self._max_restore
            self._max_restore = None
            if self.panel and self.panel[0] == "standings":
                self.close_panel(render=False)
            self._home_y = None
            self.root.geometry(f"+{x}+{y}")
            self._set_scale(scale, final=True)
            self.root.update_idletasks()
            self.root.geometry(f"+{x}+{y}")
            save_state(x=x, y=y, scale=round(scale, 3))
            return
        self._max_restore = (self.scale, self.root.winfo_x(), self.root.winfo_y())
        if not (self.panel and self.panel[0] == "standings"):
            self.open_panel("standings", lambda host: StandingsWindow(self, host=host))
            self.standings = self.panel[1]
        self._apply_fit_screen()
        self.render()

    def _panel_x(self):
        """✕ on the side panel. Fitted to the screen: a card goes back to the standings,
        closing the standings restores the normal size."""
        kind = self.panel and self.panel[0]
        if self._max_restore and kind == "standings":
            self.toggle_fit_screen()
        elif self._max_restore and kind in ("card", "settings", "history"):
            self.open_panel("standings", lambda host: StandingsWindow(self, host=host))
            self.standings = self.panel[1]
        else:
            self.close_panel()

    def _apply_fit_screen(self):
        left, top, right, bottom = self._work_area()
        self.root.update_idletasks()
        aw, ah = round((right - left) * FIT_SIZE), round((bottom - top) * FIT_SIZE)
        base_h = max(1, self.cv.winfo_reqheight() / self.scale)
        s = min(ah / base_h, MAX_SCALE)               # matchup as tall as the screen
        if self.panel and self.panel[0] == "standings":
            st = self.panel[1]
            # standings at the same size: bracket beside the table if it fits, else above it
            best = None
            for stack in (False, True):
                k = s
                while k > MIN_SCALE:
                    pw, ph = st.size_for(k, stack)
                    if W * k + pw + 1 <= aw and ph <= ah:
                        break
                    k -= 0.02
                if best is None or k > best[0] + 0.05:
                    best = (k, stack)
            k, stack = best
            s = min(s, k)
            st.set_layout(round(s, 2), stack)
        else:
            panel_w = self.side.winfo_reqwidth() if self.panel else 0
            s = min(s, (aw - panel_w) / W)
        self._set_scale(s, final=True)
        # grow from where the window is (top-left corner stays put); only shift it
        # as much as needed to keep the whole thing on screen
        self.root.update_idletasks()
        x = min(self.root.winfo_x(), right - self.root.winfo_reqwidth())
        y = min(self.root.winfo_y(), bottom - self.root.winfo_reqheight())
        self.root.geometry(f"+{max(left, x)}+{max(top, y)}")

    def detach_card(self, p, off, tab="Game Logs"):
        """The card's header was dragged away from the app: close the panel and open the
        player in a window of its own, following the mouse until the button is let go."""
        if not (self.panel and self.panel[0] == "card"):
            return
        self.close_panel()
        px, py = self.root.winfo_pointerxy()
        for c in list(self.cards.values()):
            if c.win.winfo_exists():
                c.win.destroy()
        self.cards.clear()
        card = PlayerCard(self, p, detached=(px - off[0], py - off[1]))
        self.cards[p["id"]] = card
        if tab != "Game Logs" and tab in card.pages and card.mode == "std":
            card.show_tab(tab)

        def follow():
            if not card.win.winfo_exists():
                return
            mx, my = self.root.winfo_pointerxy()
            x, y = mx - off[0], my - off[1]
            if left_button_down():
                card.win.geometry(f"+{x}+{y}")
                self.root.after(15, follow)
            else:                                  # dropped: fit the monitor it landed on
                card.place_detached(x, y)
        follow()

    def open_player(self, p):
        """Open a player card: inside the main window when the full matchup is shown,
        as its own window when minimized (or when a card was pulled out of the app).
        An open card is reused for the new player."""
        pulled_out = any(c.detached and c.win.winfo_exists() for c in self.cards.values())
        if self.full_var.get() and not pulled_out:
            if self.panel and self.panel[0] == "card":
                card = self.panel[1]
                if card.p["id"] != p["id"]:
                    card.set_player(p)
                return
            self.open_panel("card", lambda host: PlayerCard(self, p, host=host))
            return
        for pid, card in list(self.cards.items()):
            if card.win.winfo_exists():
                if pid != p["id"]:                    # same window, new player
                    self.cards.clear()
                    card.set_player(p)
                    self.cards[p["id"]] = card
                card.win.lift()
                return
        self.cards.clear()
        self.cards[p["id"]] = PlayerCard(self, p)

    def step(self, delta):
        """Show the next/previous matchup (wraps around)."""
        if not self.last or self.mode == "resize" or getattr(self, "setup_open", False):
            return
        n = len(self.last["matchups"])
        self.index = (self.index + delta) % n
        self.lineup_off = 0          # new matchup starts at its starters
        self.render()

    def _release(self, e):
        moved = abs(e.x_root - self.start[0]) >= 4 or abs(e.y_root - self.start[1]) >= 4
        if self.mode in ("move", "swipe", "click") and not moved:
            bx, by = e.x / self.scale, e.y / self.scale
            for x1, y1, x2, y2, delta in self.hits:
                if x1 <= bx <= x2 and y1 <= by <= y2:
                    if isinstance(delta, tuple) and delta[0] == "history":
                        self.mode = None
                        self.open_history(delta[1])
                        return
                    if delta == "standings":
                        self.toggle_standings()
                    elif delta == "close":
                        self.mode = None
                        self.root.destroy()
                        return
                    elif delta == "winprob":
                        self.mode = None
                        self.open_winprob()
                        return
                    elif delta == "ticker":
                        g = self._ticker_game()
                        if g and g.get("link"):
                            import webbrowser
                            webbrowser.open(g["link"])
                        self.mode = None
                        return
                    elif delta == "settings":
                        self.mode = None
                        self.toggle_settings()
                        return
                    elif delta == "minimize":           # _ : live players only / ▢ : full app
                        self.full_var.set(not self.full_var.get())
                        self._toggle_full()
                    elif delta == "trophy":             # standings beside the matchup
                        if not self.full_var.get():
                            self.full_var.set(True)
                            self._toggle_full()
                        if self._max_restore:
                            self.toggle_fit_screen()
                        else:
                            self.toggle_standings()
                    else:
                        self.step(delta)
                    break
            else:
                for x1, y1, x2, y2, player in self.player_hits:
                    if x1 <= bx <= x2 and y1 <= by <= y2:
                        self.open_player(player)
                        break
        if self.mode == "resize":
            if self._pending:
                self._do_resize()
            self.mode = None          # final redraw in full quality
            self._set_scale(self.scale, final=True)
        elif self.mode == "move" and moved:
            self._home_y = None       # user placed it: that's the new home
            if self.panel and self.panel_side == "left":
                self._lineup_x = self.cv.winfo_rootx()
            self._save_state()
        self.mode = None
        self._hover(e)

    # ----------------------------------------------------------- timers --
    def _tick(self):
        self.refresh()
        self.root.after(refresh_delay() * 1000, self._tick)

    def _clock(self):
        if self._foot_pos:
            self._draw_foot()
        self.root.after(1000, self._clock)

    TICKER_SECONDS = 4

    def _ticker_games(self):
        """Footer ticker: only the live games while any are on; otherwise every game of the
        week (upcoming kickoffs first, then finals)."""
        mine = self._matchup_teams()
        # games with a player from the matchup on screen come first
        live = sorted((g for g in NFL_SCORES if g["state"] == "in"),
                      key=lambda g: (not (g.get("ids", set()) & mine), g["date"]))
        if live:
            return live
        rank = {"pre": 0, "post": 1}
        return sorted(NFL_SCORES, key=lambda g: (rank.get(g["state"], 2), g["date"]))

    def _matchup_teams(self):
        """NFL team ids of every starter in the matchup on screen."""
        d = self.last
        if not d or not d.get("matchups"):
            return set()
        m = d["matchups"][self.index % len(d["matchups"])]
        return {p.get("pro_id") for t in (m["left"], m["right"]) for p in t["starters"]}

    def _ticker_game(self):
        games = self._ticker_games()
        return games[(int(time.time()) // self.TICKER_SECONDS) % len(games)] if games else None

    def _foot_text(self):
        """Footer, bottom left: a rotating NFL scoreboard (score + time left);
        a connection problem takes its place until ESPN answers again."""
        if self.error and self.updated:
            return "Connection issue, retrying..."
        games = self._ticker_games()
        if not games:
            return ""
        g = games[(int(time.time()) // self.TICKER_SECONDS) % len(games)]
        if g["state"] == "pre":
            return f"{g['away']} @ {g['home']}   {g['when']}"
        return f"{g['away']} {g['as']}  {g['home']} {g['hs']}   {g['when']}"

    def _foot_parts(self):
        """The footer as (text, color) pieces: team abbreviations in team colors."""
        self._foot_optional = []          # sizes of the trailing groups that can be dropped
        if self.error and self.updated:
            return [("Connection issue, retrying...", GREY)]
        games = self._ticker_games()
        if not games:
            return []
        g = games[(int(time.time()) // self.TICKER_SECONDS) % len(games)]
        rest = WHITE if g["state"] == "in" else GREY
        away = [(("logo", g["away"]), None), (g["away"], g.get("ac", WHITE))]
        home = [(("logo", g["home"]), None), (g["home"], g.get("hc", WHITE))]
        if g["state"] == "pre":
            return away + [(" @ ", rest)] + home + [(f"   {g['when']}", rest)]
        parts = away + [(f" {g['as']}  ", rest)] + home + [(f" {g['hs']}   {g['when']}", rest)]
        if g.get("down"):                       # e.g. "2nd & 7": the down in the color of the
            down, _, dist = g["down"].partition(" & ")   # team with the ball, the numbers white
            group = [(f"   {down} & " if dist else f"   {down}", g.get("dc", WHITE))]
            if dist:
                group.append((dist, WHITE))
            parts += group
            self._foot_optional.append(len(group))
            if g.get("spot"):                   # ball spot: "KC 14", side red inside the red zone
                side, _, yard = g["spot"].rpartition(" ")
                group = [(f"  {side} " if side else "  ", RED if g.get("rz") else WHITE), (yard, WHITE)]
                parts += group
                self._foot_optional.append(len(group))
        return parts

    def _draw_foot(self):
        if not self._foot_pos:
            return
        x, y, font = self._foot_pos
        self.cv.delete("foot")
        f = tkfont.Font(font=font) if not isinstance(font, tkfont.Font) else font
        parts = self._foot_parts()
        logo_w = round(3 * self.scale) + round(16 * self.scale)

        def width(ps):
            return sum(logo_w if isinstance(t, tuple) else f.measure(t) for t, _ in ps)

        room = (W - PAD - 8 - 32 - 18) * self.scale - x      # stop short of the trophy
        optional = list(getattr(self, "_foot_optional", []))   # trailing down / ball spot
        while optional and width(parts) > room:
            parts = parts[:-optional.pop()]                 # drop the spot, then the down
        for text, color in parts:
            if isinstance(text, tuple):              # team logo right before the abbreviation
                size = 16
                photo = self.image(NFL_LOGO_URL.format(abbr=text[1].lower()), size,
                                   lambda raw, px: load_any_image(raw, px))
                gap = round(3 * self.scale)
                if photo:
                    self.cv.create_image(x, y, image=photo, anchor="w", tags="foot")
                x += gap + round(size * self.scale)
                continue
            self.cv.create_text(x, y, text=text, font=font, fill=color, anchor="w", tags="foot")
            x += f.measure(text)

    def _foot_color(self):
        if self.error and self.updated:
            return GREY
        games = self._ticker_games()
        if games and games[(int(time.time()) // self.TICKER_SECONDS) % len(games)]["state"] == "in":
            return WHITE                    # live games stand out
        return GREY

    # ---------------------------------------------------------- network --
    def refresh(self):
        if self.busy:
            return
        self.busy = True

        def work():
            try:
                data, err = fetch_league(), None
            except Exception as ex:
                data, err = None, str(ex)
            self.root.after(0, self._on_data, data, err)

        threading.Thread(target=work, daemon=True).start()

    def _on_data(self, data, err):
        self.busy = False
        if data:
            self.last, self.error, self.updated = data, None, time.time()
            self._check_touchdowns(data)
            self._record_win(data)
            self._prefetch_images(data)
            self._prefetch(data)
            if self.standings and self.standings.win.winfo_exists():
                self.standings.render()
            for page in (self.panel and self.panel[0] == "settings" and self.panel[1], self.settings_win):
                if page and page.win.winfo_exists():
                    page.refresh_league()
        else:
            self.error = err
        if self.mode != "resize":
            self.render()

    def _prefetch(self, data):
        """Quietly load player cards for everyone in this week's matchups (yours first)."""
        if not CACHE_ON or getattr(self, "_prefetching", False) or (
                getattr(self, "_prefetch_league", None) == LEAGUE_ID
                and time.time() - getattr(self, "_prefetched", 0) < 600):
            return
        self._prefetch_league = LEAGUE_ID
        self._prefetching, self._prefetched = True, time.time()
        seen, players = set(), []
        for m in data.get("matchups", []):
            for side in (m["left"], m["right"]):
                for p in side.get("starters", []) + side.get("players", []):
                    if p.get("id") is not None and p["id"] not in seen:
                        seen.add(p["id"])
                        players.append(p)

        def run():
            try:
                prefetch_players(players)
            finally:
                self._prefetching = False
        threading.Thread(target=run, daemon=True).start()

    def image(self, url, base_size, make):
        """PhotoImage for url at the current scale; downloads once in the background.
        Each image is decoded once into a large 'master'; sizes are cut from that
        (fast bilinear while dragging a resize, high-quality otherwise)."""
        px = max(8, round(base_size * self.scale))
        fast = self.mode == "resize"
        key = (url, px)
        if not fast and key in self.photos:
            return self.photos[key]
        if url in self.raw:
            if url not in self.masters:
                raw = self.raw[url]
                try:
                    self.masters[url] = make(raw, round(base_size * MAX_SCALE)) if raw else None
                except Exception:
                    self.masters[url] = None
            master = self.masters[url]
            if master is None:
                return None
            if fast:
                photo = ImageTk.PhotoImage(master.resize((px, px), Image.BILINEAR))
                self.keep.append(photo)
                return photo
            self.photos[key] = ImageTk.PhotoImage(master.resize((px, px), Image.LANCZOS))
            return self.photos[key]
        if url and url not in self.fetching:
            self.fetching.add(url)

            def work():
                try:
                    raw = http_get(url)
                except Exception:
                    raw = None
                self.root.after(0, self._on_raw, url, raw)

            threading.Thread(target=work, daemon=True).start()
        return None

    def _on_raw(self, url, raw):
        self.fetching.discard(url)
        self.raw[url] = raw
        if raw:
            cache_put(("img", url), raw)
        if self.mode != "resize":
            self.render()

    def team_logo(self, t):
        return self.image(t.get("logo"), 54, load_any_image)

    def retry_login_images(self):
        """After signing in: forget custom logos that failed without the sign-in, so
        the next draw downloads them again."""
        for url in [u for u, raw in self.raw.items() if raw is None and u.startswith(LOGIN_IMAGE_HOST)]:
            self.raw.pop(url, None)
            self.masters.pop(url, None)
            for key in [k for k in self.photos if k[0] == url]:
                self.photos.pop(key, None)
        if self.last:
            self._prefetch_images(self.last)
        self.render()

    @staticmethod
    def photo_url(p):
        if p["pos"] == "D/ST" or p["id"] < 0:
            return NFL_LOGO_URL.format(abbr=p["team"].lower())
        return HEADSHOT_URL.format(pid=p["id"])

    def _prefetch_images(self, data):
        """Download every team logo and player photo in the league at once (in parallel),
        so flipping through matchups never waits on images. Saved to disk for next time."""
        urls = set()
        for m in data.get("matchups", []):
            for side in (m["left"], m["right"]):
                if side.get("logo"):
                    urls.add(side["logo"])
                for p in side.get("starters", []) + side.get("players", []):
                    urls.add(self.photo_url(p))
        todo = [u for u in urls if u and u not in self.raw and u not in self.fetching]
        if not todo or not CACHE_ON:
            return
        self.fetching.update(todo)

        def get(u):
            try:
                return u, http_get(u)
            except Exception:
                return u, None

        def run():
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(8) as ex:
                got = list(ex.map(get, todo))
            for u, raw in got:
                if raw:
                    cache_put(("img", u), raw)
            self.root.after(0, self._on_raw_many, got)
            save_card_cache()
        threading.Thread(target=run, daemon=True).start()

    def _on_raw_many(self, got):
        for u, raw in got:
            self.fetching.discard(u)
            self.raw[u] = raw
        if self.standings and self.standings.win.winfo_exists():
            self.standings.render()
        if self.mode != "resize":
            self.render()

    def player_photo(self, p, size=40):
        url = self.photo_url(p)
        return self.image(url, size, lambda raw, px: circle_crop(Image.open(io.BytesIO(raw)), px))

    def trophy(self, gold=True):
        key = ("trophy", gold, round(26 * self.scale))
        if key not in self.photos:
            # winners bracket: polished gold; consolation: chrome silver
            self.photos[key] = ImageTk.PhotoImage(shiny_trophy_icon(key[2], "gold" if gold else "silver"))
        return self.photos[key]

    def metal_text(self, text, font, metal="silver"):
        """Text with a polished-metal gradient (top 3 places). None if no font file is found."""
        f = self.fonts[font]
        px = round(abs(f.cget("size")) * self.root.winfo_fpixels("1i") / 72)
        key = ("metal", text, font, metal, px)
        if key not in self.photos:
            img = metal_text_image(text, px, metal)
            if img is None:
                return None
            self.photos[key] = ImageTk.PhotoImage(img)
        return self.photos[key]

    def foot_trophy(self):
        """Footer trophy: gold while the standings are open, grey otherwise."""
        on = bool(self.panel and self.panel[0] == "standings") or bool(
            self.standings is not None and not getattr(self.standings, "embedded", True)
            and self.standings.win.winfo_exists())
        key = ("ftrophy", on, round(20 * self.scale))
        if key not in self.photos:
            self.photos[key] = ImageTk.PhotoImage(
                shiny_trophy_icon(key[2], "gold") if on else trophy_icon(key[2], "#a3adbd", "#6b778a"))
        return self.photos[key]

    def gear_icon(self):
        key = ("gear", round(20 * self.scale))
        if key not in self.photos:
            self.photos[key] = ImageTk.PhotoImage(gear_icon(key[1]))
        return self.photos[key]

    def league_icon(self):
        key = ("icon", round(24 * self.scale))
        if key not in self.photos:
            self.photos[key] = ImageTk.PhotoImage(league_icon(key[1]))
        return self.photos[key]

    # ---------------------------------------------------------- drawing --
    def background(self, w, h):
        """Square panel, week pill and win bars, rendered smooth with Pillow
        (supersampled; drawn directly at 1x while dragging a resize for speed)."""
        k = self.scale
        SS = 1 if self.mode == "resize" else globals()["SS"]
        img = Image.new("RGB", (w * SS, h * SS), hex_rgb(PANEL))
        g = ImageDraw.Draw(img)
        g.rectangle((0, 0, w * SS - 1, h * SS - 1), outline=hex_rgb(BORDER), width=SS)
        for kind, box, color in self.shapes:
            box = tuple(v * k * SS for v in box)
            if kind == "pill":
                g.rounded_rectangle(box, radius=(box[3] - box[1]) / 2, fill=hex_rgb(color))
            elif kind == "rect":
                g.rectangle(box, fill=hex_rgb(color))
            elif kind == "line":
                g.rectangle((box[0], box[1], box[2], box[1] + max(SS, k * SS)), fill=hex_rgb(color))
            elif kind == "frame":
                g.rectangle(box, outline=hex_rgb(color), width=max(SS, round(2 * k * SS)))
        if SS == 1:
            return ImageTk.PhotoImage(img)
        return ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))

    def render(self):
        """Lay out in base units (width W), then scale everything by self.scale."""
        cv = self.cv
        cv.delete("all")
        self.keep = []
        self.shapes = []
        self.player_hits = []
        self.hits = []
        F = self.fonts
        d = self.last
        texts = []   # (x, y, text, font, color, anchor)
        imgs = []    # (x, y, photo, anchor)

        if d is None:
            msg = f"Error: {self.error}" if self.error else "Loading ESPN data..."
            h = 70
            texts.append((PAD, h // 2, msg, "sub", GREY, "w"))
        else:
            n = len(d["matchups"])
            self.index %= n
            match = d["matchups"][self.index]
            me, opp = match["left"], match["right"]
            mid = W // 2

            # header: playoff round (trophy, gold for the winners bracket) or league + week
            rnd = match.get("round")
            if rnd:
                title, sub, winners = rnd
                accent = GOLD if winners else GREY
                imgs.append((PAD, 36, self.trophy(winners), "w"))
                shine = self.metal_text(title, "title", "gold" if winners else "silver")
                if shine:                       # polished-metal title, like the top-3 names
                    imgs.append((PAD + 34, 36, shine, "w"))
                else:
                    texts.append((PAD + 34, 36, title, "title", accent, "w"))
                pill = d["league"]       # league name in the bubble during the playoffs
            else:
                imgs.append((PAD, 36, self.league_icon(), "w"))
                texts.append((PAD + 32, 36, d["league"], "title", WHITE, "w"))
                pill = f"Week {d['week']}"
            # window buttons, top right:  _ (or ▢)  ✕
            #   _ = minimize to just the players in live games, ▢ = back to the full matchup
            full = self.full_var.get()
            texts.append((W - PAD, 36, "✕", "title", GREY, "e"))
            # window buttons:  _ (only live players; ▢ there brings the full app back)   ✕
            # (the standings / fit-screen view opens with the trophy in the footer)
            if full:
                self.shapes.append(("pill", (W - PAD - 57, 35, W - PAD - 41, 38), GREY))
            else:
                self.shapes.append(("frame", (W - PAD - 56, 29, W - PAD - 42, 43), GREY))
            self.hits += [(W - PAD - 24, 18, W - PAD + 8, 54, "close"),
                          (W - PAD - 66, 18, W - PAD - 32, 54, "minimize")]


            # team rows
            ty1, ty2, tc = 100, 126, 112
            for t, left in ((me, True), (opp, False)):
                logo = self.team_logo(t)
                lx = PAD if left else W - PAD
                anchor = "w" if left else "e"
                if logo:
                    imgs.append((lx, tc, logo, anchor))
                else:
                    self.shapes.append(("pill", (lx - (0 if left else 54), tc - 27,
                                                 lx + (54 if left else 0), tc + 27), PILL))
                    texts.append((lx + (27 if left else -27), tc, t["abbrev"][:3],
                                  "sub", WHITE, "center"))
                ax = PAD + 66 if left else W - PAD - 66
                # team name above the logo
                tname = self.fit("team", t["name"], 190)
                texts.append((lx, tc - 40, tname, "team", GREEN if t.get("is_me") else WHITE, anchor))
                # clicking the name or logo opens that member's league history
                nw = self.measure("team", tname)
                nx1, nx2 = (lx, lx + nw) if left else (lx - nw, lx)
                gx1, gx2 = (lx, lx + 54) if left else (lx - 54, lx)
                self.hits += [(nx1 - 4, tc - 52, nx2 + 4, tc - 28, ("history", t["id"])),
                              (gx1, tc - 27, gx2, tc + 27, ("history", t["id"]))]
                metal = RANK_METAL.get(t["seed"])
                shiny = self.metal_text(t["rank"], "abbr", metal) if metal else None
                if shiny:
                    imgs.append((ax, ty1, shiny, anchor))
                else:
                    texts.append((ax, ty1, t["rank"], "abbr", RANK_COLORS.get(t["seed"], WHITE), anchor))
                texts.append((ax, ty2, t["record"], "sub", GREY, anchor))

                sx = mid - 14 if left else mid + 14
                s_anchor = "e" if left else "w"
                texts.append((sx, ty1 - 2, f"{t['score']:.1f}", "score", WHITE, s_anchor))
                diff = t["proj"] - t["proj_start"]
                arrow, acol = ("▲", GREEN) if diff > 0.05 else ("▼", RED) if diff < -0.05 else ("", GREY)
                proj = f"{t['proj']:.1f}"
                if arrow:
                    aw = self.measure("sub", arrow) + 5
                    texts.append((sx, ty2, arrow, "sub", acol, s_anchor))
                    texts.append((sx - aw if left else sx + aw, ty2, proj, "sub", GREY, s_anchor))
                else:
                    texts.append((sx, ty2, proj, "sub", GREY, s_anchor))

            # win probability bars
            by = 166
            win = me["win"] if me["win"] is not None else 0.5
            owin = opp["win"] if opp["win"] is not None else 1 - win
            texts.append((PAD, by, f"{win * 100:.0f}%", "pct", WHITE, "w"))
            texts.append((W - PAD, by, f"{owin * 100:.0f}%", "pct", WHITE, "e"))
            l1, l2 = PAD + 58, mid - 6
            r1, r2 = mid + 6, W - PAD - 58
            bh = 4
            self.shapes.append(("pill", (l1, by - bh, l2, by + bh), TRACK))
            self.shapes.append(("pill", (r1, by - bh, r2, by + bh), TRACK))
            if win > 0:
                self.shapes.append(("pill", (l1, by - bh, max(l1 + 2 * bh, l1 + (l2 - l1) * win),
                                             by + bh), RED if win < LOW_WIN else GREEN))
            if owin > 0:
                self.shapes.append(("pill", (min(r2 - 2 * bh, r2 - (r2 - r1) * owin), by - bh,
                                             r2, by + bh), RED if owin < LOW_WIN else GREEN))

            if me.get("is_me"):                 # click the odds: how they moved this week
                self.hits.append((PAD - 6, by - 14, W - PAD + 6, by + 14, "winprob"))

            # full lineup (right-click > Full lineup) or just players in live games
            y = 196
            if self.full_var.get():
                y = self._render_lineup(me, opp, y, texts, imgs)
            else:
                self.shapes.append(("line", (PAD, y, W - PAD, y), BORDER))
                texts.append((PAD, y + 18, "PLAYING NOW", "label", GREY, "w"))
                y += 34
                players = me["players"] + opp["players"]
                if not players:
                    texts.append((PAD, y + 12, "No players active right now", "name", GREY, "w"))
                    y += 28
                for p in players:
                    cy = y + 25
                    self.player_hits.append((PAD - 8, cy - 26, W - PAD + 8, cy + 26, p))
                    photo = self.player_photo(p, 48)
                    if photo:
                        imgs.append((PAD - 4, cy, photo, "w"))
                    else:
                        self.shapes.append(("pill", (PAD - 4, cy - 24, PAD + 44, cy + 24), PILL))
                    texts.append((PAD + 52, cy - 10, p["name"], "name", WHITE, "w"))
                    texts.append((PAD + 52, cy + 11, self.fit("small", p["line"], W - PAD - 90 - PAD - 52),
                                  "small", GREY, "w"))
                    pcol = points_color(p)
                    texts.append((W - PAD, cy - 9, f"{p['points']:.1f}", "pts", pcol, "e"))
                    texts.append((W - PAD, cy + 12, f"proj {p['proj']:.1f}", "small", GREY, "e"))
                    y += 52

            # footer
            h = y + 40
            fy = h - 24
            texts.append((PAD, fy, "__FOOT__", "foot", GREY, "w"))
            # the game tracker opens the shown game on ESPN
            self.hits.append((PAD - 6, fy - 12, W - PAD - 60, fy + 12, "ticker"))

            # (matchups are switched by dragging the matchup band or the mouse wheel)
            gx = W - PAD - 8                        # settings gear, bottom right
            imgs.append((gx, fy, self.gear_icon(), "center"))
            self.hits.append((gx - 14, fy - 14, gx + 14, fy + 14, "settings"))
            tx = gx - 32                            # trophy: standings (fit to screen)
            imgs.append((tx, fy, self.foot_trophy(), "center"))
            self.hits.append((tx - 14, fy - 14, tx + 14, fy + 14, "trophy"))

        k = self.scale
        pw_, ph_ = round(W * k), round(h * k)
        bg = self.background(pw_, ph_)
        self.keep.append(bg)
        cv.configure(width=pw_, height=ph_)
        cv.create_image(0, 0, image=bg, anchor="nw")
        for x, y, photo, anchor in imgs:
            cv.create_image(x * k, y * k, image=photo, anchor=anchor)
        self._foot_pos = None
        for x, y, text, font, color, anchor in texts:
            if text == "__FOOT__":
                self._foot_pos = (x * k, y * k, F[font])
                self._draw_foot()
            else:
                cv.create_text(x * k, y * k, text=text, font=F[font], fill=color, anchor=anchor)
        if self.mode is None:
            self.root.after_idle(self._fit_on_screen)
        if self.mode != "resize" and self.panel and self.panel[0] == "card":
            self.root.after_idle(self._follow_height)
        if self.mode != "resize" and self.panel and self.panel[0] == "standings" \
                and not self._max_restore:
            self.root.after_idle(self._fit_standings)

    def _work_area(self):
        """(left, top, right, bottom) of the usable area of the monitor the overlay is on."""
        if not IS_WIN:
            return work_area_at(self.root, 0, 0)
        try:
            # the monitor under the matchup itself, so a panel can't drag the "screen"
            # over to the next monitor
            lx = self._lineup_x if (self.panel and self.panel_side == "left"
                                    and self._lineup_x is not None) else self.cv.winfo_rootx()
            return work_area_at(self.root, lx + self.cv.winfo_width() // 2, self.cv.winfo_rooty() + 30)
        except Exception:
            return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _fit_on_screen(self):
        """Keep the whole overlay visible after its height changes (e.g. Full lineup):
        shrink it if it's taller than the screen, nudge it up if it runs off the
        bottom, and move it back to where it was once it fits there again."""
        if self.mode is not None or self._max_restore:
            return
        self.root.update_idletasks()
        left, top, right, bottom = self._work_area()
        h = self.cv.winfo_reqheight()
        avail = bottom - top
        if h > avail and self.scale > MIN_SCALE:
            self._set_scale(self.scale * avail / h * 0.98, final=True)   # re-renders, re-fits
            return
        h = max(h, self.root.winfo_reqheight())       # an open side panel can be taller
        w = self.root.winfo_reqwidth()
        x = max(left, min(self.root.winfo_x(), right - w))
        home = self._home_y if self._home_y is not None else self.root.winfo_y()
        if home + h <= bottom:
            y, self._home_y = home, None
        else:
            y, self._home_y = max(top, bottom - h), home
        if y != self.root.winfo_y():
            self.root.geometry(f"+{x}+{y}")

    def run(self):
        self.root.mainloop()


# ------------------------------------------------------- player card ----
GAMELOG_URL = ("https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/"
               "{pid}/gamelog{q}")
ATHLETE_URL = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/{pid}"
BIO_URL = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/{pid}/bio"
DEPTH_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team}/depthcharts"
NEWS_URL = "https://site.api.espn.com/apis/fantasy/v2/games/ffl/news/players?playerId={pid}&limit=25"
BIG_HEADSHOT_URL = ("https://a.espncdn.com/combiner/i?img=/i/headshots/nfl/players/full/"
                    "{pid}.png&w=350&h=254")
FANTASY_BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/"

# (ESPN gamelog stat name, header, group)
STAT_DEFS = [
    ("completions", "CMP", "Passing"), ("passingAttempts", "ATT", "Passing"),
    ("passingYards", "YDS", "Passing"), ("passingTouchdowns", "TD", "Passing"),
    ("interceptions", "INT", "Passing"),
    ("rushingAttempts", "ATT", "Rushing"), ("rushingYards", "YDS", "Rushing"),
    ("yardsPerRushAttempt", "Y/A", "Rushing"), ("rushingTouchdowns", "TD", "Rushing"),
    ("receivingTargets", "TGT", "Receiving"), ("receptions", "REC", "Receiving"),
    ("receivingYards", "YDS", "Receiving"), ("yardsPerReception", "Y/R", "Receiving"),
    ("receivingTouchdowns", "TD", "Receiving"),
]
POS_GROUPS = {"QB": ["Passing", "Rushing"], "RB": ["Rushing", "Receiving"],
              "WR": ["Receiving", "Rushing"], "TE": ["Receiving", "Rushing"]}
POS_SLOT = {"QB": 0, "RB": 2, "WR": 4, "TE": 6, "K": 17, "D/ST": 16}
POS_ID = {"QB": 1, "RB": 2, "WR": 3, "TE": 4, "K": 5, "D/ST": 16}
STARTER_LINE = {"QB": 12, "RB": 24, "WR": 30, "TE": 12, "K": 12, "D/ST": 12}
INJURY_LABELS = {"ACTIVE": ("Active", GREEN), "NORMAL": ("Active", GREEN),
                 "QUESTIONABLE": ("Questionable", "#ffd60a"), "DOUBTFUL": ("Doubtful", "#ff9f0a"),
                 "OUT": ("Out", RED), "INJURY_RESERVE": ("Injured Reserve", RED),
                 "SUSPENSION": ("Suspended", RED), "DAY_TO_DAY": ("Day-to-day", "#ffd60a")}

# cell colours (FantasyPros-style)
C_GOOD, C_BAD, C_MID, C_EMPTY = "#14532d", "#8b3434", "#364150", "#232b37"
CARD_BG, HEAD_BG = "#0f131a", "#19202b"
EMPTY_EDGE = "#2a3340"   # outline of an empty game-log bubble (fill = card background)

_cache = {}     # shared across cards: positional ratings, weekly ranks
_cache_t = {}   # when each _cache entry was fetched


def _cache_ok(key, season=SEASON):
    return key in _cache and (int(season) != SEASON or time.time() - _cache_t.get(key, 0) < 1800)


def fantasy_get(season, path, view, flt=None):
    """GET a fantasy API view; this season from the league, older seasons from ESPN defaults."""
    if int(season) == SEASON:
        url = f"{LEAGUE_URL}?view={view}"
    else:
        url = FANTASY_BASE.format(season=season) + f"leaguedefaults/3?view={view}"
    headers = {"User-Agent": "Mozilla/5.0"}
    if flt:
        headers["x-fantasy-filter"] = json.dumps(flt)
    req = urllib.request.Request(url, headers=headers)
    return json.loads(fetch_bytes(req, 15).decode("utf-8"))


def defense_ranks():
    """{positionId: {proTeamId: rank}} this season; 1 = allows the fewest points (toughest)."""
    if not _cache_ok("def"):
        _cache_t["def"] = time.time()
        try:
            d = fantasy_get(SEASON, "", "mPositionalRatings")
            pr = d["positionAgainstOpponent"]["positionalRatings"]
            _cache["def"] = {int(pos): {int(t): v.get("rank") for t, v in r["ratingsByOpponent"].items()}
                             for pos, r in pr.items()}
        except Exception:
            _cache["def"] = {}
    return _cache["def"]


def weekly_ranks(pos, season):
    """{week: {playerId: finish rank}} for a position (top 200 players by season points)."""
    key = ("wk", pos, str(season))
    if not _cache_ok(key, season):
        _cache_t[key] = time.time()
        out = {}
        try:
            flt = {"players": {"filterSlotIds": {"value": [POS_SLOT[pos]]}, "limit": 200,
                               "sortAppliedStatTotal": {"sortAsc": False, "sortPriority": 1,
                                                        "value": f"00{season}"},
                               "filterStatsForTopScoringPeriodIds": {"value": 18,
                                                                    "additionalValue": [f"00{season}"]}}}
            d = fantasy_get(season, "", "kona_player_info", flt)
            per_week = {}
            for e in d.get("players", []):
                p = e["player"]
                for st in p.get("stats", []):
                    if (st.get("seasonId") == int(season) and st.get("statSourceId") == 0
                            and st.get("statSplitTypeId") == 1 and st.get("scoringPeriodId")):
                        per_week.setdefault(st["scoringPeriodId"], []).append(
                            (st.get("appliedTotal", 0.0), p["id"]))
            for wk, lst in per_week.items():
                lst.sort(reverse=True)
                out[wk] = {pid: i + 1 for i, (_, pid) in enumerate(lst)}
        except Exception:
            pass
        _cache[key] = out
    return _cache[key]


def player_meta(pid, season):
    """Season positional rank and % rostered (fantasy) + age (ESPN athlete)."""
    meta = {}
    try:
        d = fantasy_get(season, "", "kona_playercard", {"players": {"filterIds": {"value": [pid]}}})
        e = d["players"][0]
        meta["pos_rank"] = (e.get("ratings") or {}).get("0", {}).get("positionalRanking")
        meta["rostered"] = (e["player"].get("ownership") or {}).get("percentOwned")
    except Exception:
        pass
    if pid > 0:
        try:
            a = get_json(ATHLETE_URL.format(pid=pid)).get("athlete", {})
            meta["age"] = a.get("age")
        except Exception:
            pass
    return meta


def fetch_gamelog(pid, season, pos):
    """ESPN NFL game log -> {seasons, cols: [(name, header, group)], rows: {week: {...}}} or None."""
    try:
        d = get_json(GAMELOG_URL.format(pid=pid, q=f"?season={season}"))
    except Exception:
        return None
    names, labels = d.get("names", []), d.get("labels", [])
    groups = POS_GROUPS.get(pos)
    if groups:
        cols = [c for g in groups for c in STAT_DEFS if c[2] == g and c[0] in names]
    else:      # kickers etc.: ESPN's own columns
        cols = [(n, labels[i] if i < len(labels) else n, "Kicking") for i, n in enumerate(names)][:8]
    idx = {c[0]: names.index(c[0]) for c in cols}
    seasons = [o.get("value") for f in d.get("filters", []) if f.get("name") == "season"
               for o in f.get("options", []) if o.get("value")]
    events = d.get("events", {})
    rows = {}
    for st in d.get("seasonTypes", []):
        if "Regular" not in st.get("displayName", ""):
            continue
        for cat in st.get("categories", []):
            for ev in cat.get("events", []):
                info = events.get(ev.get("eventId"), {})
                stats = ev.get("stats", [])
                if info.get("week"):
                    rows[info["week"]] = {n: (stats[i] if i < len(stats) else "") for n, i in idx.items()}
    return {"seasons": seasons, "cols": cols, "rows": rows}


def fetch_fantasy_weeks(pid, season):
    """{week: fantasy points}: this season with the league's scoring, earlier seasons
    with ESPN's standard PPR scoring (the league didn't exist on ESPN back then)."""
    flt = {"players": {"filterIds": {"value": [pid]},
                       "filterStatsForTopScoringPeriodIds": {"value": 18,
                                                            "additionalValue": [f"00{season}"]}}}
    try:
        player = fantasy_get(season, "", "kona_playercard", flt)["players"][0]["player"]
    except Exception:
        return {}
    return {st["scoringPeriodId"]: st.get("appliedTotal", 0.0) for st in player.get("stats", [])
            if st.get("seasonId") == int(season) and st.get("statSourceId") == 0
            and st.get("statSplitTypeId") == 1 and st.get("scoringPeriodId")}


def fetch_week_projections(pid, season, weeks):
    """{week: ESPN's projected fantasy points for that week} (used to grade QB games).
    ESPN only returns a week's projection when asked for that week, so one request each."""
    from concurrent.futures import ThreadPoolExecutor
    flt = {"players": {"filterIds": {"value": [pid]}}}

    def one(wk):
        if int(season) == SEASON:
            url = f"{LEAGUE_URL}?view=kona_player_info&scoringPeriodId={wk}"
        else:
            url = FANTASY_BASE.format(season=season) + \
                f"leaguedefaults/3?view=kona_player_info&scoringPeriodId={wk}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "x-fantasy-filter": json.dumps(flt)})
        try:
            pl = json.loads(fetch_bytes(req, 15).decode("utf-8"))["players"][0]["player"]
        except Exception:
            return wk, None
        for st in pl.get("stats", []):
            if (st.get("statSourceId") == 1 and st.get("statSplitTypeId") == 1
                    and st.get("scoringPeriodId") == wk):
                return wk, st.get("appliedTotal")
        return wk, None
    weeks = sorted(weeks)
    if not weeks:
        return {}
    with ThreadPoolExecutor(min(8, len(weeks))) as ex:
        return {wk: v for wk, v in ex.map(one, weeks) if v is not None}



# ------------------------------------------------------ league history ----
def espn_cookie():
    """ESPN sign-in cookies (Settings > ESPN sign-in), sent only to ESPN's fantasy API."""
    st = load_state()
    s2, swid = (st.get("espn_s2") or "").strip(), (st.get("swid") or "").strip()
    if not (s2 and swid):
        return ""
    if not swid.startswith("{"):
        swid = "{" + swid.strip("{}") + "}"
    return f"espn_s2={s2}; SWID={swid}"


class NeedsLogin(Exception):
    pass


def fetch_season_teams(season):
    """One season of this league: teams with owners, final rank, seed and record."""
    key = ("hist", LEAGUE_ID, int(season))
    hit = cache_get(key)
    if hit and (int(season) != SEASON or time.time() - hit[0] < 600):
        return hit[1]
    views = "view=mTeam&view=mSettings&view=mStandings&view=mStatus"
    base = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl"
    if int(season) == SEASON:
        url = f"{base}/seasons/{season}/segments/0/leagues/{LEAGUE_ID}?{views}"
    else:                   # past seasons live under leagueHistory (and need the sign-in)
        url = f"{base}/leagueHistory/{LEAGUE_ID}?seasonId={season}&{views}"
    headers = {"User-Agent": "Mozilla/5.0"}
    cookie = espn_cookie()
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    try:
        d = json.loads(fetch_bytes(req, 15).decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise NeedsLogin(season)
        raise
    if isinstance(d, list):                    # leagueHistory answers with a list
        if not d:
            raise NeedsLogin(season)
        d = d[0]
    teams = []
    for t in d.get("teams", []):
        rec = t.get("record", {}).get("overall", {})
        teams.append({"id": t.get("id"), "owners": t.get("owners") or [], "name": clean_name(t.get("name") or f'{t.get("location", "")} {t.get("nickname", "")}'),
                      "logo": t.get("logo"),
                      "final": t.get("rankCalculatedFinal") or t.get("rankFinal") or 0,
                      "seed": t.get("playoffSeed") or 0,
                      "w": rec.get("wins", 0), "l": rec.get("losses", 0), "t": rec.get("ties", 0),
                      "pf": rec.get("pointsFor", 0.0)})
    out = {"season": int(season), "teams": teams, "size": len(teams),
           "po": d.get("settings", {}).get("scheduleSettings", {}).get("playoffTeamCount") or 0,
           "prev": d.get("status", {}).get("previousSeasons") or []}
    cache_put(key, out)
    return out


def league_history(team_id):
    """A league member's history across every season of this league (matched by owner)."""
    from concurrent.futures import ThreadPoolExecutor
    cur = fetch_season_teams(SEASON)
    me = next((t for t in cur["teams"] if t["id"] == team_id), None)
    if not me:
        return None
    owners = set(me["owners"])
    seasons, needs_login, failed = [(cur, me)], False, []

    def one(yr):
        try:
            return yr, fetch_season_teams(yr), None
        except NeedsLogin:
            return yr, None, "login"
        except Exception:
            return yr, None, "error"
    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(one, sorted(cur["prev"])))

    def norm(n):
        return "".join(ch for ch in (n or "").lower() if ch.isalnum())
    # newest season first: a season counts if it's the same owner, or the same team spot
    # under the same team name (an owner who switched ESPN accounts); a season matched that
    # way adds its account, so older seasons under that account count too. Seasons someone
    # else played in this team spot are left out.
    for yr, d, err in sorted(results, key=lambda r: -r[0]):
        if err == "login":
            needs_login = True
        elif err:
            failed.append(yr)
        elif d:
            t = next((x for x in d["teams"] if owners & set(x["owners"])), None)
            if t is None:
                t = next((x for x in d["teams"] if x["id"] == team_id
                          and norm(x["name"]) == norm(me["name"])), None)
            if t:
                owners |= set(t["owners"])
                seasons.append((d, t))
    seasons.sort(key=lambda st: st[0]["season"])
    done = [(d, t) for d, t in seasons if t["final"]]          # finished seasons
    finals = [t["final"] for d, t in done]
    # like ESPN: all-time numbers count finished seasons (a brand-new member: this season)
    counted = done or seasons
    w = sum(t["w"] for d, t in counted)
    l = sum(t["l"] for d, t in counted)
    ti = sum(t["t"] for d, t in counted)
    return {
        "name": me["name"], "logo": me["logo"],
        "years": [(d["season"], t["final"], d["size"]) for d, t in done],
        "avg": round(sum(finals) / len(finals)) if finals else None,
        "champs": sum(1 for f in finals if f == 1),
        "playoffs": sum(1 for d, t in done if t["seed"] and d["po"] and t["seed"] <= d["po"]),
        "top3": sum(1 for f in finals if f <= 3),
        "record": wl_record(w, l, ti), "matchups": w + l + ti, "seasons": len(counted),
        "size": max([d["size"] for d, t in seasons] or [10]),
        "needs_login": needs_login, "failed": failed,
    }


def fetch_team_schedule(pro_id, season):
    """{week: {opp, opp_id, home, result}} for an NFL team's regular season."""
    out = {}
    try:
        d = get_json(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/"
                     f"{pro_id}/schedule?season={season}")
    except Exception:
        return out
    for e in d.get("events", []):
        wk = (e.get("week") or {}).get("number")
        comp = (e.get("competitions") or [{}])[0]
        teams = comp.get("competitors", [])
        me = next((c for c in teams if str(c.get("team", {}).get("id")) == str(pro_id)), None)
        other = next((c for c in teams if c is not me), None)
        if not wk or not me or not other:
            continue

        def score(c):
            sc = c.get("score")
            return (sc or {}).get("displayValue", "") if isinstance(sc, dict) else str(sc or "")

        res = ""
        if score(me) and score(other) and comp.get("status", {}).get("type", {}).get("completed", True):
            res = f'{"W" if me.get("winner") else "L" if other.get("winner") else "T"} {score(me)}-{score(other)}'
        out[wk] = {"opp": other.get("team", {}).get("abbreviation", ""),
                   "opp_id": int(other.get("team", {}).get("id", 0)),
                   "home": me.get("homeAway") == "home", "result": res}
    return out


def fetch_news(pid):
    """Player news/injury notes first (newest first), then articles mentioning him."""
    import html
    import re
    try:
        feed = get_json(NEWS_URL.format(pid=pid)).get("feed", [])
    except Exception:
        return []
    out = []
    for a in feed:
        body = a.get("story") or a.get("description") or ""
        body = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body))).strip()
        note = a.get("type") == "Rotowire"
        out.append({"headline": html.unescape(a.get("headline", "")), "body": body if note else "",
                    "when": a.get("published", ""), "note": note})
    return sorted(out, key=lambda n: not n["note"])


# ------------------------------------------------------------ card cache ----
# Card data is kept in memory and on disk, so a card opens instantly with what was loaded
# before and refreshes in the background only when it's stale. Players in the league's
# matchups are prefetched quietly after each league refresh.
_card_cache = {}                  # key -> (fetched_at, value)
_card_lock = threading.Lock()
CARD_FRESH = 15 * 60              # current-season data younger than this isn't re-fetched
NEWS_FRESH = 10 * 60


def card_cache_file():
    return os.path.join(os.path.dirname(os.path.abspath(STATE_FILE)), "card_cache.pkl")


def load_card_cache():
    import pickle
    with _card_lock:
        _card_cache.clear()
    if not CACHE_ON:
        return
    try:
        with open(card_cache_file(), "rb") as f:
            data = pickle.load(f)
        if data.get("v") == 1 and data.get("league") == LEAGUE_ID and data.get("season") == SEASON:
            with _card_lock:
                _card_cache.update(data["items"])
    except Exception:
        pass


def save_card_cache():
    import pickle
    if not CACHE_ON:
        return
    with _card_lock:
        items = dict(_card_cache)
    try:
        path = card_cache_file()
        with open(path + ".tmp", "wb") as f:
            pickle.dump({"v": 1, "league": LEAGUE_ID, "season": SEASON, "items": items}, f)
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def cache_get(key):
    if not CACHE_ON:
        return None                    # cache off: always fetch fresh
    with _card_lock:
        return _card_cache.get(key)


def cache_put(key, value):
    with _card_lock:
        _card_cache[key] = (time.time(), value)


def card_fresh(entry, p, season=SEASON):
    """Card data is fresh, and (for a QB) has the weekly projections used for grading."""
    if p.get("pos") == "QB" and entry and "proj" not in entry[1]:
        return False
    return is_fresh(entry, season)


def is_fresh(entry, season=SEASON, limit=CARD_FRESH):
    if not entry:
        return False
    if int(season) != SEASON:
        return True                                  # past seasons don't change
    return time.time() - entry[0] < limit


def fetch_card_data(p, season):
    """Everything the game-log tab needs, fetched in parallel, then cached."""
    from concurrent.futures import ThreadPoolExecutor
    pid, pos, pro = p["id"], p["pos"], p.get("pro_id")
    season = str(season)
    jobs = {
        "log": lambda: fetch_gamelog(pid, season, pos) if pid > 0 else None,
        "fp": lambda: fetch_fantasy_weeks(pid, season),
        "sched": lambda: fetch_team_schedule(pro, season) if pro else {},
        "ranks": lambda: weekly_ranks(pos, season) if pos in POS_SLOT else {},
        "defense": lambda: defense_ranks() if int(season) == SEASON else {},
        "meta": lambda: player_meta(pid, season),
    }
    empty = {"log": None, "fp": {}, "sched": {}, "ranks": {}, "defense": {}, "meta": {}}
    d = {}
    with ThreadPoolExecutor(len(jobs)) as ex:
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        for k, fu in futs.items():
            try:
                d[k] = fu.result()
            except Exception:
                d[k] = empty[k]
    # QBs are graded against each week's projection
    if pos == "QB":
        try:
            d["proj"] = fetch_week_projections(pid, season, list(d["fp"]))
        except Exception:
            d["proj"] = {}
    # keep only this player's slice of the shared tables (small cache)
    d["ranks"] = {wk: {pid: r[pid]} for wk, r in d["ranks"].items() if pid in r}
    d["defense"] = {k: v for k, v in d["defense"].items() if k == POS_ID.get(pos)}
    if d["fp"] or d["log"]:
        cache_put(("card", pid, season), d)
    return d


def fetch_photo(p):
    entry = cache_get(("photo", p["id"]))
    if entry:
        return entry[1]
    pid = p["id"]
    raw = (get_bytes_safe(BIG_HEADSHOT_URL.format(pid=pid)) if pid > 0 else
           get_bytes_safe(NFL_LOGO_URL.format(abbr=p["team"].lower()).replace("w=80&h=80", "w=160&h=160")))
    if raw:
        cache_put(("photo", pid), raw)
    return raw


def fetch_news_cached(pid):
    items = fetch_news(pid)
    cache_put(("news", pid), items)
    return items


def prefetch_players(players):
    """Warm the cache for these players (skips anything still fresh)."""
    for p in players:
        if not CACHE_ON:
            return
        try:
            if not card_fresh(cache_get(("card", p["id"], str(SEASON))), p):
                fetch_card_data(p, SEASON)
            fetch_photo(p)
            if not is_fresh(cache_get(("news", p["id"])), limit=NEWS_FRESH):
                fetch_news_cached(p["id"])
            if p["id"] > 0 and not is_fresh(cache_get(("bio2", p["id"])), limit=BIO_FRESH):
                fetch_bio_cached(p["id"])
            if p.get("pro_id") and not is_fresh(cache_get(("depth", p["pro_id"])), limit=DEPTH_FRESH):
                fetch_depth_cached(p["pro_id"])
        except Exception:
            pass
    save_card_cache()


def small_logo(url):
    """ESPN logo URL -> an 80px version through ESPN's image resizer."""
    if url.startswith("https://a.espncdn.com/") and "combiner" not in url:
        return "https://a.espncdn.com/combiner/i?img=/" + url[len("https://a.espncdn.com/"):] + "&w=80&h=80"
    return url


# ESPN's own trophy photos (the same table espn.com / the app use for Career Highlights)
AWARD_IMAGES = {
    "college-football-2": "Chuck-Bednarik-Award.png", "college-football-3": "Davey-OBrien-Award.png",
    "college-football-4": "Butkus-Award.png", "college-football-5": "Doak-Walker-Award.png",
    "college-football-6": "Fred-Biletnikoff-Award.png", "college-football-9": "Heisman-Memorial-Trophy.png",
    "college-football-10": "Jim-Thorpe-Award.png", "college-football-11": "John-Mackey-Award.png",
    "college-football-12": "Johnny-Unitas-Golden-Arm-Award.png", "college-football-13": "Lou-Groza-Award.png",
    "college-football-14": "Maxwell-Award.png", "college-football-15": "Bronko-Nagurski-Award.png",
    "college-football-17": "Outland-Trophy.png", "college-football-18": "Ray-Guy-Award.png",
    "college-football-19": "Lombardi-Award-2.png", "college-football-20": "Walter-Camp-Award.png",
    "college-football-25": "Ted-Hendricks-Award.png", "college-football-26": "Rimington-Trophy.png",
    "college-football-27": "Home-Depot-Award.png", "college-football-28": "Campbell-Trophy.png",
    "college-football-29": "Frank-Broyles-Award.png", "college-football-30": "Lott-Trophy.png",
    "college-football-31": "Paul-Hornung-Award.png", "college-football-32": "Disney-Spirit-Award.png",
    "college-football-158": "Wuerffel-Trophy.png",
}


def award_cartoon(name, size):
    """Cartoon trophy for awards ESPN has no photo of (the NFL ones): a silver
    Lombardi-style football trophy for Super Bowl awards, otherwise a cup whose
    metal and badge depend on the award."""
    S = 4
    n = size * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    g = ImageDraw.Draw(img)
    low = name.lower()

    def P(*v):
        return [round(c * n / 100) for c in v]

    outline = (20, 20, 22, 255)
    ow = max(2, round(n * 0.025))
    if "super bowl" in low:
        hi, mid, dk = (245, 247, 250, 255), (196, 202, 210, 255), (130, 137, 148, 255)
        # base
        g.rounded_rectangle(P(24, 84, 76, 96), radius=round(n * .03), fill=(78, 78, 84, 255), outline=outline, width=ow)
        # tapered stand
        g.polygon(P(38, 84, 62, 84, 54, 46, 46, 46), fill=mid, outline=outline)
        g.line(P(44, 82, 49, 48), fill=hi, width=ow)
        # football, tilted
        ball = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        b = ImageDraw.Draw(ball)
        b.ellipse(P(26, 20, 74, 46), fill=mid, outline=outline, width=ow)
        b.ellipse(P(34, 24, 56, 32), fill=hi)
        b.line(P(40, 33, 60, 33), fill=dk, width=ow)
        for x in (44, 48, 52, 56):
            b.line(P(x, 30, x, 36), fill=dk, width=max(1, ow // 2))
        ball = ball.rotate(28, resample=Image.BICUBIC, center=(n * .5, n * .36))
        img.alpha_composite(ball)
    else:
        metal = {"mvp": ((255, 230, 120, 255), (245, 190, 40, 255), (190, 130, 10, 255)),
                 "rookie": ((255, 214, 170, 255), (215, 140, 80, 255), (150, 85, 40, 255)),
                 "comeback": ((200, 240, 215, 255), (90, 190, 130, 255), (40, 120, 75, 255))}
        key = "mvp" if "most valuable" in low or "mvp" in low else \
              "rookie" if "rookie" in low else "comeback" if "comeback" in low else None
        hi, mid, dk = metal.get(key) or ((235, 240, 250, 255), (160, 185, 225, 255), (90, 110, 160, 255))
        # handles
        g.ellipse(P(10, 20, 34, 48), outline=outline, width=ow * 3)
        g.ellipse(P(10, 20, 34, 48), outline=mid, width=ow * 2)
        g.ellipse(P(66, 20, 90, 48), outline=outline, width=ow * 3)
        g.ellipse(P(66, 20, 90, 48), outline=mid, width=ow * 2)
        # cup bowl
        g.chord(P(22, -6, 78, 62), 0, 180, fill=mid, outline=outline, width=ow)
        g.rectangle(P(22, 14, 78, 28), fill=mid)
        g.line(P(22, 14, 22, 28), fill=outline, width=ow)
        g.line(P(78, 14, 78, 28), fill=outline, width=ow)
        g.rectangle(P(20, 12, 80, 17), fill=hi, outline=outline, width=ow)
        g.line(P(31, 20, 33, 48), fill=hi, width=ow * 2)
        # stem + base
        g.polygon(P(45, 61, 55, 61, 58, 74, 42, 74), fill=dk, outline=outline)
        g.rounded_rectangle(P(30, 74, 70, 82), radius=round(n * .02), fill=mid, outline=outline, width=ow)
        g.rounded_rectangle(P(24, 82, 76, 94), radius=round(n * .03), fill=(78, 78, 84, 255), outline=outline, width=ow)
        # badge: football for player-of-the-year awards, star otherwise
        if "player of the year" in low:
            g.ellipse(P(38, 28, 62, 42), fill=(140, 80, 40, 255), outline=outline, width=ow)
            g.line(P(44, 35, 56, 35), fill=(255, 255, 255, 255), width=max(1, ow // 2))
        else:
            import math
            cx, cy, r1, r2 = 50, 35, 10, 4.2
            pts = []
            for i in range(10):
                a = -math.pi / 2 + i * math.pi / 5
                r = r1 if i % 2 == 0 else r2
                pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
            g.polygon(P(*pts), fill=(255, 255, 255, 255), outline=outline)
    return img.resize((size, size), Image.LANCZOS)


def fetch_bio(pid):
    """Biography (ESPN athlete), career history (with team logos) and career highlights."""
    a = get_json(ATHLETE_URL.format(pid=pid)).get("athlete", {})
    try:
        b = get_json(BIO_URL.format(pid=pid))
    except Exception:
        b = {}
    dob = a.get("displayDOB") or ""
    try:                                   # ESPN gives day/month/year; show month/day/year
        d_, m_, y_ = dob.split("/")
        dob = f"{int(m_)}/{int(d_)}/{y_}"
    except ValueError:
        pass
    college = a.get("college") or {}
    hist = []
    for t in b.get("teamHistory", []):
        try:
            n = int(t.get("seasonCount") or 0)
        except (TypeError, ValueError):
            n = 0
        seasons = (t.get("seasons") or "").replace("CURRENT", "Current")
        if n:
            seasons += f" ({n} Season{'s' if n != 1 else ''})"
        logo = t.get("logo")
        hist.append({"name": t.get("displayName", ""), "seasons": seasons,
                     "logo": get_bytes_safe(small_logo(logo)) if logo else None})
    awards = []
    for w in b.get("awards", []):
        file = AWARD_IMAGES.get(f'{w.get("league", "")}-{w.get("id", "")}')
        awards.append({"name": w.get("name", ""), "seasons": ", ".join(w.get("seasons") or []),
                       "count": w.get("displayCount", ""),
                       # the real trophy photo where ESPN has one (college awards); NFL
                       # awards get a drawn trophy instead
                       "img": get_bytes_safe(f"https://a.espncdn.com/combiner/i?img=/i/player_header/"
                                             f"{file}&w=120&h=120") if file else None})
    if college.get("id"):                   # college goes at the bottom of the career history
        hist.append({"name": " ".join(v for v in (college.get("name"), college.get("mascot")) if v),
                     "seasons": "College",
                     "logo": get_bytes_safe(small_logo(
                         f"https://a.espncdn.com/i/teamlogos/ncaa/500/{college['id']}.png"))})
    ht, wt = a.get("displayHeight"), a.get("displayWeight")
    return {
        "team": (a.get("team") or {}).get("displayName", ""),
        "position": (a.get("position") or {}).get("displayName", ""),
        "htwt": ", ".join(v for v in (ht, wt) if v),
        "birth": f"{dob} ({a['age']})" if dob and a.get("age") else dob,
        "birthplace": a.get("displayBirthPlace", ""),
        "status": (a.get("status") or {}).get("name", ""),
        "experience": a.get("displayExperience", ""),
        "college": college.get("abbrev") or college.get("name") or "",
        "draft": a.get("displayDraft") or "Undrafted",
        "history": hist, "awards": awards,
    }


DEPTH_ORDER = {"offense": ["qb", "rb", "wr1", "wr2", "wr3", "te", "fb", "lt", "lg", "c", "rg", "rt"]}


def fetch_depth(team):
    """Team depth chart: [(title, [(pos, [(name, athlete_id, injury_tag), ...]), ...]), ...]."""
    d = get_json(DEPTH_URL.format(team=team))
    groups = {}
    for g in d.get("depthchart", []):
        keys = list(g.get("positions", {}))
        kind = ("special" if "special" in g.get("name", "").lower() else
                "offense" if "qb" in keys else "defense")
        order = DEPTH_ORDER.get(kind, [])
        orig = list(keys)
        keys.sort(key=lambda k: order.index(k) if k in order else len(order) + orig.index(k))
        rows = []
        for k in keys:
            pos = g["positions"][k]
            people = []
            for a in pos.get("athletes", [])[:3]:
                inj = (a.get("injuries") or [{}])[0]
                tag = (inj.get("type") or {}).get("abbreviation") or ""
                if not tag and inj.get("status"):
                    tag = {"Out": "O", "Injured Reserve": "IR", "Questionable": "Q",
                           "Doubtful": "D", "Suspension": "SSPD"}.get(inj["status"], inj["status"][:4])
                people.append((a.get("displayName", ""), int(a.get("id", 0) or 0), tag))
            rows.append(((pos.get("position") or {}).get("abbreviation", k.upper()), people))
        title = {"offense": "Offense", "defense": "Defense", "special": "Special Teams"}[kind]
        groups[kind] = (title if kind == "special" else f"{title} - {g.get('name', '')}", rows)
    return [groups[k] for k in ("offense", "defense", "special") if k in groups]


BIO_FRESH = 24 * 3600
DEPTH_FRESH = 20 * 60


def fetch_bio_cached(pid):
    out = fetch_bio(pid)
    cache_put(("bio2", pid), out)
    return out


def fetch_depth_cached(team):
    out = fetch_depth(team)
    cache_put(("depth", team), out)
    return out


def nice_date(iso):
    from datetime import datetime
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ""
    return f"{t.strftime('%b')} {t.day}, {t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def ordinal_s(n):
    return ordinal(n) if n else "-"


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def stars_for(rank):
    """Matchup stars: 5 = easiest defense (rank 32), 1 = toughest (rank 1)."""
    return 0 if not rank else max(1, min(5, round(1 + (rank - 1) * 4 / 31)))


def matchup_color(rank):
    if not rank:
        return GREY
    return GREEN if rank >= 23 else RED if rank <= 10 else WHITE


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def blank_week(wk, fp, rows, pos):
    """0.0 fantasy points and no recorded stats (no targets, rushes...): the player didn't
    really play, so the row is left empty and kept out of the averages."""
    if pos == "D/ST" or (fp.get(wk) or 0) != 0:
        return False
    return all(not num(v) for v in (rows.get(wk) or {}).values())


CARD_W, CARD_H = 618, 930          # player card size (fixed)
FIT_SIZE = 0.75                    # fit-screen view uses this share of the screen
PANEL_BAR_H = 32                   # title bar of a panel inside the main window
FULL_LOG_H = 34 + 22 + 18 * 39 + 10    # game log table with all 18 weeks, at full size (px)


def work_area_at(root, x, y):
    """(left, top, right, bottom) of the usable area of the monitor nearest (x, y)."""
    if not IS_WIN:
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        # leave room for the macOS menu bar and Dock
        return (0, 30, sw, sh - 80) if IS_MAC else (0, 0, sw, sh)
    try:
        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                        ("r", ctypes.c_long), ("b", ctypes.c_long)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)   # nearest monitor
        mi = MONITORINFO(); mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi))
        w = mi.rcWork
        return w.l, w.t, w.r, w.b
    except Exception:
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 48


def left_button_down():
    """Is the left mouse button held right now? (Windows; elsewhere: unknown -> False)"""
    if not IS_WIN:
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
    except Exception:
        return False
# fixed header layout: the same sizes for every player, only the content changes
HEAD_FONTS = {"pill": (9, "bold"), "inj": (11, "bold"), "name": (19, "bold"), "sub": (10, "bold"),
              "clabel": (9, "bold"), "cval": (15, "bold"), "star": (11, "normal"), "rank": (9, "bold")}
HEAD_H = 196                        # header box height (px)
TEAM_LOGO = 84                      # NFL logo above the Avg / Game box (px)
TEAM_LOGO_DX, TEAM_LOGO_DY = -12, -10   # nudge from centred-over-the-box (left, up)
PHOTO_W = 172                       # photo area width (px)
CHIP_H = 76                         # stat boxes height (px)
DEPTH_W = 500                       # D/ST cards: width of the depth chart beside the game log
WHEEL_UNITS = 4                     # depth chart / bio: 20px units per wheel notch (≈2 rows)


def wheel_steps(e):
    """Scroll amount for a mouse-wheel event (Windows: 120 per notch, Mac: small deltas)."""
    d = e.delta / 120 if abs(e.delta) >= 120 else (1 if e.delta > 0 else -1)
    return -int(round(d * WHEEL_UNITS)) or (-1 if e.delta > 0 else 1)


DST_GAP = 34                        # space between the D/ST game log and its depth chart


class PlayerCard:
    """Expanded player view (FantasyPros-style): header with key numbers, then tabs for a
    colour-coded game log (with season picker) and the latest news/injury notes."""

    def __init__(self, overlay, p, geom=None, host=None, detached=None):
        self.ov, self.p = overlay, p
        # detached = (x, y): pulled out of the app by its header; its own window, sized
        # so the whole season (all 18 weeks) shows without scrolling
        self.detached = detached is not None and host is None
        self._win_w = CARD_W
        self._drag0 = None
        self.cache = {}
        self._gen = 0                  # bumps on every player switch; stale replies are dropped
        self.week = (overlay.last or {}).get("week", 1)
        # host given: the card is a panel inside the main window (one-window app);
        # otherwise it's its own window (used when the overlay is minimized)
        self.embedded = host is not None
        w = CARD_W
        h = min(CARD_H, overlay.root.winfo_screenheight() - 90)
        if self.embedded:              # inside the app: exactly as tall as the matchup, no dead space
            h = overlay.card_height()
        if self.embedded:
            win = self.win = tk.Frame(host, bg=CARD_BG, width=w, height=h)
            win.pack_propagate(False)
        else:
            win = self.win = tk.Toplevel(overlay.root)
            win.withdraw()             # shown once everything is laid out: no visible resizing
            win.attributes("-topmost", overlay.on_top_var.get())
            win.resizable(False, False)
        win.configure(bg=CARD_BG)
        sx = overlay.root.winfo_x() - w - 12
        if sx < 0:
            sx = min(overlay.root.winfo_x() + overlay.root.winfo_width() + 12,
                     overlay.root.winfo_screenwidth() - w)
        geom = geom or load_state().get("card_geom")       # where the last card was
        self._fitted = True                                 # size is fixed: just scale the table
        try:
            pos = "+" + "+".join(geom.split("+")[1:3])
        except Exception:
            pos = ""
        if pos.count("+") != 2:
            pos = f"+{max(0, sx)}+{max(0, min(overlay.root.winfo_y(), overlay.root.winfo_screenheight() - h - 60))}"
        self._shown = None
        self._redraw_job = self._save_job = None
        if not self.embedded:
            win.geometry(f"{w}x{h}{pos}")
            win.bind("<Configure>", self._on_win_configure)
            win.bind("<Destroy>", lambda e: e.widget is win and overlay.cards.pop(self.p["id"], None))
            win.bind("<Escape>", lambda e: win.destroy())
        self._style()

        # ---- header card: fixed sizes (fonts, photo box, stat boxes)
        self._photo_raw = None
        self.hfont = {n: tkfont.Font(root=win, family=FONT, size=sz, weight=wt)
                      for n, (sz, wt) in HEAD_FONTS.items()}
        head = self.head = tk.Frame(win, bg=HEAD_BG, highlightthickness=1,
                                    highlightbackground="#364150", height=HEAD_H)
        head.pack(fill="x", padx=14, pady=(14, 8))
        head.pack_propagate(False)
        if self.embedded:              # close button in the header's top-right corner
            x_btn = tk.Label(head, text="✕", font=(FONT, 12), fg=GREY, bg=HEAD_BG, cursor="hand2",
                             padx=6, pady=0)
            x_btn.bind("<Button-1>", lambda e: overlay._panel_x())
            x_btn.bind("<Enter>", lambda e: x_btn.configure(fg=WHITE))
            x_btn.bind("<Leave>", lambda e: x_btn.configure(fg=GREY))
            self._x_btn = x_btn
        pbox = tk.Frame(head, bg=HEAD_BG, width=PHOTO_W)
        pbox.pack(side="left", fill="y", padx=(8, 0))
        pbox.pack_propagate(False)
        self.photo_lbl = tk.Label(pbox, bg=HEAD_BG, bd=0)
        self.photo_lbl.place(relx=0.5, rely=1.0, anchor="s")
        info = self.info = tk.Frame(head, bg=HEAD_BG, padx=12, pady=14)
        info.pack(side="left", fill="both", expand=True)
        self.info_w = CARD_W - 28 - 2 - 8 - PHOTO_W - 24          # usable text width
        top = tk.Frame(info, bg=HEAD_BG)
        top.pack(anchor="w")
        self.inj_lbl = tk.Label(top, text="", font=self.hfont["inj"], bg=HEAD_BG, bd=0, pady=0)
        self.inj_lbl.pack(side="left")
        name_row = tk.Frame(info, bg=HEAD_BG)
        name_row.pack(anchor="w", pady=(0, 0))
        self.name_lbl = tk.Label(name_row, text="", font=self.hfont["name"], fg=WHITE, bg=HEAD_BG,
                                 bd=0, pady=0)
        self.name_lbl.pack(side="left")
        # NFL team logo, centred just above the Avg / Game box (players only, not D/ST)
        self.team_logo_lbl = tk.Label(info, bg=HEAD_BG, bd=0)
        self._team_logo = None
        chip_w = (self.info_w - 2 - 3) / 4
        self._logo_xy = (round(12 + self.info_w - 1 - chip_w / 2) + TEAM_LOGO_DX,
                         HEAD_H - 2 - 14 - CHIP_H - 4 + TEAM_LOGO_DY)
        # text to the left of the logo stops short of it
        self._logo_reserve = round(self.info_w - (self._logo_xy[0] - 12 - TEAM_LOGO / 2) + 8)
        self.subline = tk.Label(info, text="", font=self.hfont["sub"], fg=WHITE, bg=HEAD_BG)
        self.subline.pack(anchor="w")
        self.chips = tk.Frame(info, bg="#1d2430", highlightthickness=1, highlightbackground="#445063",
                              height=CHIP_H)
        self.chips.pack(fill="x", side="bottom")
        self.chips.grid_propagate(False)
        self.chips.grid_rowconfigure(0, weight=1)
        for c in range(4):
            self.chips.grid_columnconfigure(c * 2, weight=1, uniform="chip")

        # ---- tabs
        tabs = self.tabs = tk.Frame(win, bg=HEAD_BG)
        tabs.pack(fill="x", padx=14)
        self.tab_btns = {}
        for name in ("Bio", "Game Logs", "Depth Chart", "Latest News"):
            b = tk.Label(tabs, text=name, font=(FONT, 11, "bold"), fg=GREY, bg=HEAD_BG,
                         padx=16, pady=8, cursor="hand2")
            b.pack(side="left")
            b.bind("<Button-1>", lambda e, n=name: self.show_tab(n))
            self.tab_btns[name] = b

        self.pages = {}
        # game logs page
        gl = tk.Frame(win, bg=CARD_BG)
        bar = self.bar = tk.Frame(gl, bg=CARD_BG)
        bar.pack(fill="x", padx=(18, 27), pady=(12, 6))
        self.gl_title = tk.Label(bar, text="Game Logs", font=(FONT, 16, "bold"), fg=WHITE, bg=CARD_BG)
        self.gl_title.pack(side="left")
        self.dc_title = tk.Label(bar, text="Depth Chart", font=(FONT, 16, "bold"), fg=WHITE, bg=CARD_BG)
        self.season_var = tk.StringVar(value=str(SEASON))
        self.season_box = ttk.Combobox(bar, textvariable=self.season_var, state="readonly",
                                       width=7, values=[str(SEASON)], font=(FONT, 11))
        self.season_box.pack(side="right")
        self.season_box.bind("<<ComboboxSelected>>", lambda e: self.load(self.season_var.get()))
        holder = tk.Frame(gl, bg=CARD_BG)
        holder.pack(fill="both", expand=True, padx=(18, 27), pady=(4, 12))
        self.grid = tk.Canvas(holder, bg=CARD_BG, highlightthickness=0)
        gsb = self.gsb = ttk.Scrollbar(holder, command=self.grid.yview, style="Card.Vertical.TScrollbar")
        self.grid.configure(yscrollcommand=gsb.set, yscrollincrement=20)
        self.grid.pack(side="left", fill="both", expand=True)   # fixed size (set below)
        g_ = self.grid
        g_.bind("<MouseWheel>", lambda e: g_.yview_scroll(wheel_steps(e), "units"))
        g_.bind("<Button-4>", lambda e: g_.yview_scroll(-WHEEL_UNITS, "units"))
        g_.bind("<Button-5>", lambda e: g_.yview_scroll(WHEEL_UNITS, "units"))
        # D/ST cards: the team's depth chart sits to the right of the (short) game log
        self.dst_depth_cv = tk.Canvas(holder, bg=CARD_BG, highlightthickness=0, width=DEPTH_W,
                                      yscrollincrement=20)
        dcv = self.dst_depth_cv
        dcv.bind("<MouseWheel>", lambda e: dcv.yview_scroll(wheel_steps(e), "units"))
        dcv.bind("<Button-4>", lambda e: dcv.yview_scroll(-WHEEL_UNITS, "units"))
        dcv.bind("<Button-5>", lambda e: dcv.yview_scroll(WHEEL_UNITS, "units"))
        self.mode = "std"
        self.pages["Game Logs"] = gl

        # news page
        nw = tk.Frame(win, bg=CARD_BG, padx=18, pady=12)
        tk.Label(nw, text="Latest News", font=(FONT, 16, "bold"), fg=WHITE, bg=CARD_BG).pack(anchor="w", pady=(0, 8))
        self.news = tk.Text(nw, bg=CARD_BG, fg=WHITE, relief="flat", wrap="word", font=(FONT, 11),
                            highlightthickness=0, padx=4, cursor="arrow")
        nsb = ttk.Scrollbar(nw, command=self.news.yview, style="Card.Vertical.TScrollbar")
        self.news.configure(yscrollcommand=nsb.set)
        nsb.pack(side="right", fill="y")
        self.news.pack(side="left", fill="both", expand=True)
        self.news.tag_configure("head", font=(FONT, 12, "bold"), foreground=WHITE, spacing1=12)
        self.news.tag_configure("when", font=(FONT, 9, "bold"), foreground=GREY, spacing3=4)
        self.news.tag_configure("body", font=(FONT, 11), foreground="#c7c7cc", spacing3=8)
        self.news.tag_configure("art", font=(FONT, 11, "bold"), foreground=GREY, spacing1=10)
        self.news.bind("<MouseWheel>", lambda e: self.news.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.pages["Latest News"] = nw

        # bio + depth chart pages: drawn on canvases, scroll with the mouse wheel
        for name in ("Bio", "Depth Chart"):
            pg = tk.Frame(win, bg=CARD_BG)
            cv = tk.Canvas(pg, bg=CARD_BG, highlightthickness=0)
            cv.pack(fill="both", expand=True, padx=(14, 14), pady=(10, 10))
            cv.bind("<MouseWheel>", lambda e, c=cv: c.yview_scroll(wheel_steps(e), "units"))
            cv.bind("<Button-4>", lambda e, c=cv: c.yview_scroll(-WHEEL_UNITS, "units"))
            cv.bind("<Button-5>", lambda e, c=cv: c.yview_scroll(WHEEL_UNITS, "units"))
            cv.configure(yscrollincrement=20)
            self.pages[name] = pg
            if name == "Bio":
                self.bio_cv = cv
            else:
                self.depth_cv = cv
        self._bio = self._depth = None
        self._imgs = []
        self.show_tab("Game Logs")
        # the table area's size never changes, so every player's table is drawn identically
        win.update_idletasks()
        used = (14 + HEAD_H + 8) + tabs.winfo_reqheight() + (12 + bar.winfo_reqheight() + 6) + (4 + 12)
        self._used, self._tabs_h = used, tabs.winfo_reqheight()
        self.ref_cv_h = CARD_H - used       # table is always drawn at the full-card size (scrolls if needed)
        self.page_w = CARD_W - 28
        self._size_to(h)
        if self.detached:
            self.place_detached(*detached)
        if self.embedded:
            self._x_btn.place(relx=1.0, x=-4, y=2, anchor="ne")
            self._x_btn.lift()
            self._drag_tag = f"CardDrag{id(self)}"          # drag the header out: own window
            win.bind_class(self._drag_tag, "<ButtonPress-1>", self._drag_start)
            win.bind_class(self._drag_tag, "<B1-Motion>", self._drag_move)
            self._tag_drag(self.head)
        self.set_player(p)
        if not self.embedded:
            win.deiconify()

    # ------------------------------------------------- pull out of the app --
    def _tag_drag(self, w):
        """The header (and everything on it but ✕) starts a pull-out drag."""
        if not self.embedded or w is getattr(self, "_x_btn", None):
            return
        tags = w.bindtags()
        if self._drag_tag not in tags:
            w.bindtags((self._drag_tag,) + tags)
        for c in w.winfo_children():
            self._tag_drag(c)

    def _drag_start(self, e):
        self._drag0 = (e.x_root, e.y_root,
                       e.x_root - self.win.winfo_rootx(), e.y_root - self.win.winfo_rooty())

    def _drag_move(self, e):
        d = self._drag0
        if not d or abs(e.x_root - d[0]) + abs(e.y_root - d[1]) < 24:
            return
        self._drag0 = None
        p, tab, off = self.p, getattr(self, "tab", "Game Logs"), (d[2], d[3])
        self.ov.root.after_idle(lambda: self.ov.detach_card(p, off, tab))

    def place_detached(self, x, y):
        """Size this pulled-out card to show every week of the game log, on the monitor
        it's on (shorter monitor: as tall as it allows, rows shrink to fit), and keep it
        fully on that monitor."""
        left, top, right, bottom = work_area_at(self.win, x + self._win_w // 2, y + 40)
        h = min(self._used + FULL_LOG_H, bottom - top - 8)
        x = max(left, min(x, right - self._win_w))
        y = max(top, min(y, bottom - h))
        changed = abs(h - getattr(self, "win_h", 0)) >= 3
        if changed:
            self._size_to(h)
        self.win.geometry(f"{self._win_w}x{h}+{x}+{y}")
        if changed and self._shown:
            self._show(*self._shown)

    def _size_to(self, h):
        self.cv_w, self.cv_h = CARD_W - 18 - 27, h - self._used
        self.win_h = h
        self.grid.configure(width=self.cv_w, height=self.cv_h)
        self.dst_depth_cv.configure(height=self.cv_h)
        for cv in (self.bio_cv, self.depth_cv):
            cv.configure(width=self.page_w, height=h - (14 + HEAD_H + 8) - self._tabs_h - 20)

    def set_height(self, h):
        """The matchup beside this card changed height: follow it."""
        if abs(h - self.win_h) < 3:
            return
        self._size_to(h)
        self.win.configure(height=h)
        tab = getattr(self, "tab", None)
        self.set_player(self.p)                      # redraw at the new size (cached data)
        if tab and tab in self.pages and self.mode == "std":
            self.show_tab(tab)

    def set_player(self, p):
        """Show another player in this same window: the layout stays, only the
        names, numbers, photo and table are swapped."""
        self.p, self._gen = p, self._gen + 1
        self._apply_mode("dst" if p["pos"] == "D/ST" else "std")
        self.cache, self._shown = {}, None
        self.week = (self.ov.last or {}).get("week", 1)
        pid = p["id"]
        if self.embedded:
            self.ov.panel_title(p["name"])
        else:
            self.win.title(f"{p['name']} - Fantasy Overlay")
        label, color = INJURY_LABELS.get((p.get("injury") or "ACTIVE").upper(),
                                         ((p.get("injury") or "").replace("_", " ").title(), "#ffd60a"))
        self.inj_lbl.configure(text=label if label and p["pos"] != "D/ST" else "", fg=color)
        team = (p.get("team") or "").upper()
        show_logo = p["pos"] != "D/ST" and team not in ("", "FA")
        reserve = self._reserve = self._logo_reserve if show_logo else 0
        self.name_lbl.configure(text=self._elide(p["name"], "name", reserve=reserve))
        self.team_logo_lbl.place_forget()
        self.team_logo_lbl.configure(image="")
        if show_logo:
            url = NFL_LOGO_URL.format(abbr=team.lower())
            hit = cache_get(("img", url))
            if hit and hit[1]:
                self._set_team_logo(hit[1])
            else:
                def get(url=url):
                    raw = get_bytes_safe(url)
                    if raw and CACHE_ON:
                        cache_put(("img", url), raw)
                    return raw
                self._bg(get, self._set_team_logo)
        self.subline.configure(text=self._elide(f"{p['pos']} - {p['team']}", "sub", reserve=reserve))
        self.season_var.set(str(SEASON))
        self.season_box.configure(values=[str(SEASON)])

        photo = cache_get(("photo", pid))
        self._photo_raw = None
        self.photo_lbl.configure(image="")
        if photo:
            self._set_photo(photo[1])
        else:
            self._bg(lambda: fetch_photo(p), self._set_photo)

        news = cache_get(("news", pid))
        if news:
            self._set_news(news[1])
        else:
            t = self.news
            t.configure(state="normal")
            t.delete("1.0", "end")
            t.insert("end", "Loading news...", "when")
            t.configure(state="disabled")
        if not is_fresh(news, limit=NEWS_FRESH):
            self._bg(lambda: fetch_news_cached(pid), self._set_news)

        bio = cache_get(("bio2", pid)) if pid > 0 else None
        self._render_bio(bio[1] if bio else ("none" if pid <= 0 else None))
        if pid > 0 and not is_fresh(bio, limit=BIO_FRESH):
            self._bg(lambda: fetch_bio_cached(pid), lambda d: self._render_bio(d or "error"))
        team = p.get("pro_id")
        depth = cache_get(("depth", team)) if team else None
        self._render_depth(depth[1] if depth else (None if team else "error"))
        if team and not is_fresh(depth, limit=DEPTH_FRESH):
            self._bg(lambda: fetch_depth_cached(team), lambda d: self._render_depth(d or "error"))

        if not cache_get(("card", pid, str(SEASON))):        # placeholders until data arrives
            self._chips([("Season Rank", "-"), (f"Wk {self.week} Proj", f"{p.get('pregame', 0):.1f}"),
                         (p.get("opp") or "Matchup", "-"), ("Avg / Game", "-")])
        self.load(str(SEASON))

    def _apply_mode(self, mode):
        """Defenses get one combined 'Game Logs + Depth Chart' tab in a wider window;
        everyone else gets the four tabs in the standard window."""
        if mode == self.mode:
            return
        self.mode = mode
        for b in self.tab_btns.values():
            b.pack_forget()
        self.grid.pack_forget()
        self.dst_depth_cv.pack_forget()
        self.dc_title.place_forget()
        self.season_box.pack_forget()
        self.season_box.place_forget()
        if mode == "dst":
            # same cell scale as a full table, so the D/ST columns look like everyone else's
            ref_w = 4 + 36 + 66 + 2 * 64 + 9 * 56 + 12 * 5 + 2 * 14
            dst_w = 4 + 36 + 5 + 66 + 5 + 64 + 5 + 64
            tbl_w = int(dst_w * self.cv_w / ref_w) + 6
            self.tab_btns["Game Logs"].configure(text="Game Logs + Depth Chart")
            self.tab_btns["Game Logs"].pack(side="left")
            self.grid.configure(width=tbl_w)
            self.grid.pack(side="left", fill="y")
            self.dst_depth_cv.configure(height=self.cv_h)
            self.dst_depth_cv.pack(side="left", fill="y", padx=(DST_GAP, 0))
            self.gl_title.configure(font=(FONT, 13, "bold"))      # title + year fit over the table
            self.dc_title.configure(font=(FONT, 13, "bold"))
            self.season_box.configure(width=5)
            fin_right = dst_w * self.cv_w / ref_w      # right edge of the FIN column
            self.season_box.place(x=round(fin_right), rely=0.5, anchor="e")
            self.dc_title.place(x=tbl_w + DST_GAP, rely=0.5, anchor="w")
            width = 18 + tbl_w + DST_GAP + DEPTH_W + 27
        else:
            self.tab_btns["Game Logs"].configure(text="Game Logs")
            for n in ("Bio", "Game Logs", "Depth Chart", "Latest News"):
                self.tab_btns[n].pack(side="left")
            self.grid.configure(width=self.cv_w)
            self.grid.pack(side="left", fill="both", expand=True)
            self.gl_title.configure(font=(FONT, 16, "bold"))
            self.season_box.configure(width=7)
            self.season_box.pack(side="right")
            width = CARD_W
        self._win_w = width
        self.show_tab("Game Logs")
        if self.embedded:
            self.win.configure(width=width, height=self.win_h)
            self.ov.root.after_idle(self.ov.after_layout)
            return
        try:
            x, y = (int(v) for v in self.win.geometry().split("+")[1:3])
            self.win.geometry(f"{width}x{self.win_h}+{x}+{y}")
        except ValueError:
            self.win.geometry(f"{width}x{self.win_h}")

    def _set_team_logo(self, raw):
        if not raw:
            return
        try:
            self._team_logo = ImageTk.PhotoImage(load_any_image(raw, TEAM_LOGO), master=self.win)
        except Exception:
            return
        self.team_logo_lbl.configure(image=self._team_logo)
        x, y = self._logo_xy
        self.team_logo_lbl.place(x=x, y=y, anchor="s")

    def _elide(self, text, font, reserve=0):
        """Cut text with … so it never pushes the fixed layout wider."""
        f = self.hfont[font]
        room = self.info_w - reserve
        if f.measure(text) <= room:
            return text
        while text and f.measure(text + "…") > room:
            text = text[:-1]
        return text.rstrip() + "…"

    # ---------------------------------------------------------- plumbing --
    def _style(self):
        style = ttk.Style(self.win)
        style.theme_use("clam")
        style.configure("Card.Vertical.TScrollbar", background=PILL, troughcolor=CARD_BG,
                        bordercolor=CARD_BG, lightcolor=PILL, darkcolor=PILL, arrowcolor=GREY, gripcount=0)
        style.map("Card.Vertical.TScrollbar", background=[("active", BORDER)])
        style.configure("TCombobox", fieldbackground=PILL, background=PILL, foreground=WHITE,
                        arrowcolor=WHITE, bordercolor=BORDER, lightcolor=PILL, darkcolor=PILL)
        style.map("TCombobox", fieldbackground=[("readonly", PILL)], foreground=[("readonly", WHITE)],
                  selectbackground=[("readonly", PILL)], selectforeground=[("readonly", WHITE)])
        self.win.option_add("*TCombobox*Listbox.background", PILL)
        self.win.option_add("*TCombobox*Listbox.foreground", WHITE)

    def _bg(self, work, done):
        gen = self._gen

        def run():
            try:
                res = work()
            except Exception:
                res = None
            try:
                self.win.after(0, lambda: self.win.winfo_exists() and gen == self._gen and done(res))
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def show_tab(self, name):
        self.tab = name
        for n, page in self.pages.items():
            page.pack_forget()
            self.tab_btns[n].configure(fg=GREY, bg=HEAD_BG)
        self.pages[name].pack(fill="both", expand=True)
        self.tab_btns[name].configure(fg="#64b5f6", bg="#000000")

    # -------------------------------------------------------- bio / depth --
    def _section(self, cv, y, title, w):
        """Section card: returns (top y, header bottom y); the box is closed by _close."""
        box = cv.create_rectangle(0, y, w, y + 10, fill=HEAD_BG, outline="#2a3340")
        cv.create_text(16, y + 22, text=title, anchor="w", fill=WHITE, font=(FONT, 13, "bold"))
        cv.create_line(16, y + 42, w - 16, y + 42, fill="#38383a")
        return box, y + 50

    def _photo_from(self, raw, size):
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
            img.thumbnail((size, size), Image.LANCZOS)
            ph = ImageTk.PhotoImage(img, master=self.win)
            self._imgs.append(ph)
            return ph
        except Exception:
            return None

    def _render_bio(self, b):
        cv, w = self.bio_cv, self.page_w
        cv.delete("all")
        self._imgs = []
        if b is None or b in ("none", "error"):
            msg = {"none": "No biography for team defenses.", "error": "Couldn't load the bio from ESPN."}.get(b, "Loading bio...")
            cv.create_text(16, 20, text=msg, anchor="w", fill=GREY, font=(FONT, 11, "bold"))
            return
        p = self.p
        status = b["status"] or "Active"
        scolor = GREEN
        inj = (p.get("injury") or "ACTIVE").upper()
        if inj not in ("ACTIVE", "NORMAL"):
            status, scolor = INJURY_LABELS.get(inj, (inj.replace("_", " ").title(), "#ffd60a"))
        rows = [("TEAM", b["team"]), ("POSITION", b["position"]), ("HT/WT", b["htwt"]),
                ("BIRTHDATE", b["birth"]), ("BIRTHPLACE", b["birthplace"]), ("STATUS", status),
                ("EXPERIENCE", b["experience"]), ("COLLEGE", b["college"]), ("DRAFT INFO", b["draft"])]
        box, y = self._section(cv, 0, "BIOGRAPHY", w)
        for label, value in rows:
            cv.create_text(16, y + 14, text=label, anchor="w", fill=GREY, font=(FONT, 9, "bold"))
            x = 130
            if label == "STATUS":
                cv.create_oval(x, y + 9, x + 10, y + 19, fill=scolor, outline="")
                x += 16
            cv.create_text(x, y + 14, text=value or "-", anchor="w", fill=WHITE, font=(FONT, 11, "bold"))
            y += 30
        cv.coords(box, 0, 0, w, y + 8)
        y += 22
        if b["history"]:
            top = y
            box, y = self._section(cv, top, "CAREER HISTORY", w)
            for t in b["history"]:
                ph = self._photo_from(t["logo"], 34) if t["logo"] else None
                if ph:
                    cv.create_image(34, y + 20, image=ph)
                cv.create_text(64, y + 11, text=t["name"], anchor="w", fill=WHITE, font=(FONT, 11, "bold"))
                cv.create_text(64, y + 30, text=t["seasons"], anchor="w", fill=GREY, font=(FONT, 10))
                y += 48
            cv.coords(box, 0, top, w, y + 6)
            y += 20
        if b["awards"]:
            top = y
            box, y = self._section(cv, top, "CAREER HIGHLIGHTS", w)
            for a in b["awards"]:
                ph = self._photo_from(a["img"], 40) if a.get("img") else None
                if ph is None:                     # no ESPN photo: cartoon trophy
                    ph = ImageTk.PhotoImage(award_cartoon(a["name"], 40), master=self.win)
                    self._imgs.append(ph)
                cv.create_image(34, y + 20, image=ph)
                name = a["name"] + (f"  ({a['count']})" if a["count"] and a["count"] != "1x" else "")
                cv.create_text(64, y + 11, text=name, anchor="w", fill=WHITE, font=(FONT, 11, "bold"))
                cv.create_text(64, y + 30, text=a["seasons"], anchor="w", fill=GREY, font=(FONT, 10))
                y += 48
            cv.coords(box, 0, top, w, y + 6)
            y += 10
        cv.configure(scrollregion=(0, 0, w, y))
        cv.yview_moveto(0)

    def _render_depth(self, groups):
        if self.mode == "dst":                        # beside the game log; defense listed first
            cv, w = self.dst_depth_cv, DEPTH_W
            if isinstance(groups, list):
                rank = {"Defense": 0, "Special Teams": 1, "Offense": 2}
                groups = sorted(groups, key=lambda g: rank.get(g[0].split(" - ")[0], 3))
        else:
            cv, w = self.depth_cv, self.page_w
        cv.delete("all")
        if not groups or groups == "error":
            msg = "Couldn't load the depth chart from ESPN." if groups == "error" else "Loading depth chart..."
            cv.create_text(16, 20, text=msg, anchor="w", fill=GREY, font=(FONT, 11, "bold"))
            return
        me = self.p["id"]
        name_f = tkfont.Font(root=self.win, family=FONT, size=10)
        bold_f = tkfont.Font(root=self.win, family=FONT, size=10, weight="bold")
        pos_w = 50
        col_w = (w - pos_w - 8) / 3
        y = 0
        for title, rows in groups:
            cv.create_rectangle(0, y, w, y + 34, fill=HEAD_BG, outline="")
            cv.create_text(12, y + 17, text=title, anchor="w", fill=WHITE, font=(FONT, 12, "bold"))
            y += 34
            for i, head in enumerate(("STARTER", "2ND", "3RD")):
                cv.create_text(pos_w + i * col_w, y + 14, text=head, anchor="w", fill=GREY,
                               font=(FONT, 9, "bold"))
            y += 28
            for pos, people in rows:
                cv.create_line(0, y, w, y, fill="#2a3340")
                cv.create_text(12, y + 19, text=pos, anchor="w", fill=GREY, font=(FONT, 10))
                for i in range(3):
                    x = pos_w + i * col_w
                    if i >= len(people):
                        cv.create_text(x, y + 19, text="--", anchor="w", fill=GREY, font=name_f)
                        continue
                    name, aid, tag = people[i]
                    f = bold_f if i == 0 else name_f
                    room = col_w - 10 - (bold_f.measure(" " + tag) if tag else 0)
                    shown = name
                    while shown and f.measure(shown) > room:
                        shown = shown[:-1]
                    if shown != name:
                        shown = shown.rstrip()[:-1] + "…"
                    color = GREEN if aid == me else WHITE
                    cv.create_text(x, y + 19, text=shown, anchor="w", fill=color, font=f)
                    if tag:
                        cv.create_text(x + f.measure(shown) + 4, y + 19, text=tag, anchor="w",
                                       fill="#ff6961", font=bold_f)
                y += 38
            y += 14
        cv.configure(scrollregion=(0, 0, w, y))
        cv.yview_moveto(0)

    def _chips(self, items):
        for w in self.chips.winfo_children():
            w.destroy()
        bg = "#1d2430"
        for i, (label, value) in enumerate(items):
            if i:
                tk.Frame(self.chips, bg="#445063", width=1).grid(row=0, column=i * 2 - 1, sticky="ns", pady=8)
            cell = tk.Frame(self.chips, bg=bg)
            cell.grid(row=0, column=i * 2, sticky="nsew")
            c = tk.Frame(cell, bg=bg)
            c.place(relx=0.5, rely=0.5, anchor="center")
            tk.Label(c, text=label, font=self.hfont["clabel"], fg=GREY, bg=bg).pack()
            if isinstance(value, tuple):        # (stars, rank text, colour)
                stars, rank_txt, col = value
                row = tk.Frame(c, bg=bg)
                row.pack()
                for n in range(5):                  # one label per star: even spacing
                    tk.Label(row, text="★", font=self.hfont["star"], fg=col if n < stars else "#445063",
                             bg=bg, padx=1, pady=0, bd=0, highlightthickness=0).pack(side="left")
                tk.Label(c, text=rank_txt, font=self.hfont["rank"], fg=WHITE, bg=bg).pack()
            else:
                tk.Label(c, text=value, font=self.hfont["cval"], fg=WHITE, bg=bg).pack()
        if self.embedded:
            self._tag_drag(self.chips)

    def _set_photo(self, raw):
        """Fit the photo into the fixed photo box (same size for every player)."""
        if not raw:
            return
        self._photo_raw = raw
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
            box_w, box_h = PHOTO_W, HEAD_H - 2 - 12
            if self.p["id"] > 0:                     # headshot: centre on the head, fill the box
                alpha = img.getchannel("A")
                bb = alpha.crop((0, 0, img.width, int(img.height * 0.55))).getbbox()
                if bb:
                    cx, half = (bb[0] + bb[2]) / 2, (bb[2] - bb[0]) * 1.2
                    img = img.crop((max(0, int(cx - half)), 0, min(img.width, int(cx + half)), img.height))
                img = img.resize((max(1, round(img.width * box_h / img.height)), box_h), Image.LANCZOS)
                if img.width > box_w:
                    x = (img.width - box_w) // 2
                    img = img.crop((x, 0, x + box_w, box_h))
                self.photo_lbl.place_configure(rely=1.0, anchor="s")
            else:                                    # team logo: fit inside, centred
                img.thumbnail((box_w - 16, box_h - 16), Image.LANCZOS)
                self.photo_lbl.place_configure(rely=0.5, anchor="center")
            self._photo = ImageTk.PhotoImage(img, master=self.win)
            self.photo_lbl.configure(image=self._photo)
        except Exception:
            pass

    def _set_news(self, items):
        t = self.news
        t.configure(state="normal")
        t.delete("1.0", "end")
        if not items:
            t.insert("end", "No recent news.", "when")
        for n in items or []:
            if n["note"]:
                t.insert("end", n["headline"] + "\n", "head")
                t.insert("end", nice_date(n["when"]) + "\n", "when")
                if n["body"]:
                    t.insert("end", n["body"] + "\n", "body")
            else:
                t.insert("end", n["headline"] + "\n", "art")
                t.insert("end", nice_date(n["when"]) + "  ·  article\n", "when")
        t.configure(state="disabled")

    # ------------------------------------------------------------- data --
    def load(self, season):
        if season in self.cache:
            self._show(season, self.cache[season])
            return
        entry = cache_get(("card", self.p["id"], season))
        if entry:                                    # show what we have right away
            self._loaded(season, entry[1])
            if card_fresh(entry, self.p, season):
                return
        else:
            self._message(f"Loading {season}...")

        def work():
            d = fetch_card_data(self.p, season)
            threading.Thread(target=save_card_cache, daemon=True).start()
            return d

        def done(d):
            if d and (d["fp"] or d["log"]):
                self.cache.pop(season, None)
                self._loaded(season, d)
            elif not entry:
                self._loaded(season, d if d and (d["fp"] or d["sched"]) else None)

        self._bg(work, done)

    def _loaded(self, season, d):
        if not d:
            self._message("Couldn't load data from ESPN.")
            return
        self.cache[season] = d
        if d["log"] and d["log"]["seasons"]:
            self.season_box.configure(values=d["log"]["seasons"])
        elif len(self.season_box.cget("values")) <= 1:
            self.season_box.configure(values=[str(SEASON - i) for i in range(4)])
        if int(season) == SEASON:
            self._header(d)
        if self.season_var.get() == season:
            self._show(season, d)

    def _header(self, d):
        p, meta, sched = self.p, d["meta"], d["sched"]
        rows = d["log"]["rows"] if d["log"] else {}
        played = [v for w, v in d["fp"].items() if not blank_week(w, d["fp"], rows, p["pos"])]
        bye = next((w for w in range(1, 19) if sched and w not in sched), None)
        bits = [f"{p['pos']} - {p['team']}"]
        if bye:
            bits.append(f"Bye {bye}")
        if meta.get("rostered") is not None:
            bits.append(f"{int(meta['rostered'])}% Rostered")
        if meta.get("age"):
            bits.append(f"Age {meta['age']}")
        self.subline.configure(text=self._elide("  |  ".join(bits), "sub", reserve=getattr(self, "_reserve", 0)))
        g = sched.get(self.week)
        opp_rank = d["defense"].get(POS_ID.get(p["pos"]), {}).get(g["opp_id"]) if g else None
        opp_txt = (("" if g["home"] else "@ ") + g["opp"]) if g else "Matchup"
        matchup = (stars_for(opp_rank), f"{ordinal_s(opp_rank)} vs {p['pos']}" if opp_rank else "",
                   matchup_color(opp_rank)) if opp_rank else "-"
        rank = meta.get("pos_rank")
        self._chips([("Season Rank", f"{p['pos']}{rank}" if rank else "-"),
                     (f"Wk {self.week} Proj", f"{p.get('pregame', 0):.1f}"),
                     (opp_txt, matchup),
                     ("Avg / Game", f"{sum(played) / len(played):.1f}" if played else "-")])

    def _fit(self, need_w, need_h):
        """Resize the card so the full table shows (limited to the screen)."""
        win = self.win
        if not win.winfo_exists():
            return
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        self._fitted = True
        dh = need_h - self.grid.winfo_height()
        h = min(win.winfo_height() + dh, sh - 90)          # leave room for the taskbar
        dw = need_w - self.grid.winfo_width()              # table width decides (no empty band)
        w = max(win.winfo_width() + dw, self.head.winfo_reqwidth() + 28)
        w = min(w, sw - 20)
        # keep the card where it is; only pull it up if the bottom would go off screen
        try:
            x, y = (int(v) for v in win.geometry().split("+")[1:3])
        except ValueError:
            x, y = win.winfo_x(), win.winfo_y()
        y = max(0, min(y, sh - 70 - h))
        win.geometry(f"{w}x{h}+{x}+{y}")

    def _on_grid_configure(self, _e):
        """Window resized: redraw the table scaled to the new size (debounced)."""
        if self._shown is None:
            return
        if self._redraw_job:
            self.win.after_cancel(self._redraw_job)
        self._redraw_job = self.win.after(40, lambda: self._shown and self._show(*self._shown))

    def _on_win_configure(self, e):
        """Remember the card's size and position for next time (debounced)."""
        if e.widget is not self.win:
            return
        if self._save_job:
            self.win.after_cancel(self._save_job)

        def save():
            self._save_job = None
            if self.win.winfo_exists() and self.win.state() == "normal":
                save_state(card_geom=self.win.geometry())
        self._save_job = self.win.after(400, save)

    # ------------------------------------------------------------ table --
    def _message(self, msg):
        self.grid.delete("all")
        self.grid.create_text(10, 20, text=msg, anchor="w", fill=GREY, font=(FONT, 11, "bold"))

    def _week_scroll(self, season, weeks, total, step, top):
        """Scroll fraction that brings this week's row into view (with the next week
        showing below it): only for the current season, and 0 when everything fits."""
        if str(season) != str(SEASON) or self.week not in weeks:
            return 0
        view = self.grid.winfo_height()
        view = view if view > 1 else self.cv_h
        if total <= view:
            return 0
        bottom = top + (weeks.index(self.week) + 2) * step       # end of the next week's row
        return max(0, min(bottom - view, total - view)) / total

    def _show(self, season, d):
        cv = self.grid
        # a redraw of the same season (window resized, data refreshed) keeps the scroll;
        # a newly shown season starts with the current week in view
        redraw = self._shown is not None and self._shown[0] == season
        kept = cv.yview()[0]
        cv.delete("all")
        self._shown = (season, d)
        self._redraw_job = None
        p = self.p
        log, fp, sched, ranks = d["log"], d["fp"], d["sched"], d["ranks"]
        defense = d["defense"].get(POS_ID.get(p["pos"]), {})
        cols = log["cols"] if log else []
        rows = log["rows"] if log else {}
        last_week = max([18] + list(sched) + list(fp))
        weeks = list(range(1, last_week + 1)) if sched or fp else []

        # per-column averages over games played, for colouring
        played = [w for w in weeks if (w in rows or w in fp) and not blank_week(w, fp, rows, p["pos"])]
        def avg(values):
            vals = [v for v in values if v is not None]
            return sum(vals) / len(vals) if vals else 0
        fp_avg = avg([fp.get(w) for w in played])
        col_avg = {c[0]: avg([num(rows[w].get(c[0])) for w in played if w in rows]) for c in cols}
        # columns the player rarely records (e.g. a WR's rushing) stay neutral
        for c in cols:
            vals = [num(rows[w].get(c[0])) or 0 for w in played if w in rows]
            if not vals or sum(1 for v in vals if v) < len(vals) / 2:
                col_avg[c[0]] = 0

        def shade(v, mean, higher_good=True):
            if v is None or mean <= 0:
                return C_MID
            if v >= mean * 1.15:
                return C_GOOD if higher_good else C_BAD
            if v <= mean * 0.85:
                return C_BAD if higher_good else C_GOOD
            return C_MID

        proj = d.get("proj") or {}

        def fpts_color(v, wk):
            """Fantasy points cell colour, by position:
            K: 10+ green, under 7 red.  QB: +-15% of that week's projection, red only under 15.
            RB/WR: +-15% of their average, but over 16.5 is always green and 10+ is never red.
            Others: +-15% of average."""
            if v is None:
                return C_MID
            pos = p["pos"]
            if pos == "K":
                return C_GOOD if v >= 10 else C_BAD if v < 7 else C_MID
            if pos == "QB":
                base = proj.get(wk) or fp_avg
                if base > 0 and v >= base * 1.15:
                    return C_GOOD
                if base > 0 and v <= base * 0.85 and v < 15:
                    return C_BAD
                return C_MID
            c = shade(v, fp_avg)
            if pos in ("RB", "WR"):
                if v > 16.5:                     # a good game, whatever their average
                    return C_GOOD
                if c == C_BAD and v >= 10:       # double digits is never red
                    return C_MID
            return c

        cw, ch, gap = 56, 34, 5
        fw = 64                                       # FPTS / FIN width
        x0, y = 4, 34
        layout = [("WK", 36, None), ("OPP", 66, None), ("FPTS", fw, "Fantasy"), ("FIN", fw, "Fantasy")]
        layout += [(h, cw, g) for _, h, g in cols]
        # column x positions, with a wider gap where one stat group ends and the next begins
        group_gap = 14
        xs, x = [], x0
        for i, (_h, wdt, grp) in enumerate(layout):
            if i and grp and layout[i - 1][2] and grp != layout[i - 1][2]:
                x += group_gap
            xs.append(x)
            x += wdt + gap

        # stretch/shrink the whole table to the space the window gives it, so every row and
        # column is always visible (the first card is sized to fit the table instead)
        base_w = xs[-1] + layout[-1][1]
        base_h = y + 22 + max(1, len(weeks)) * (ch + gap) + 10
        aw, ah = self.cv_w, max(self.cv_h, getattr(self, "ref_cv_h", self.cv_h))
        if self.detached:                     # pulled out: every week fits, no scrolling
            ah = self.cv_h
        if self._fitted and aw > 20 and ah > 20:
            ref_h = y + 22 + max(18, len(weeks)) * (ch + gap) + 10
            kx, ky = max(0.1, aw / base_w), max(0.1, ah / max(base_h, ref_h))
            # few columns (e.g. D/ST): space them like a full table, leave the rest blank
            ref_w = x0 + 36 + 66 + 2 * fw + 9 * cw + 12 * gap + 2 * group_gap
            kx = min(kx, aw / max(base_w, ref_w))
        else:
            kx = ky = 1.0
        kf = min(kx, ky)

        def F(n):
            return max(6, round(n * kf))

        # group headers
        drawn = set()
        for (h, wdt, grp), x in zip(layout, xs):
            if grp and grp not in drawn:
                cv.create_text(x + 4, 12, text=grp, anchor="w", fill=WHITE, font=(FONT, F(13), "bold"))
                drawn.add(grp)
            cv.create_text(x + wdt / 2, y, text=h, fill=GREY, font=(FONT, F(10), "bold"))
        y += 22

        edge = {C_GOOD: "#22863f", C_BAD: "#b34848", C_MID: "#4c586b", C_EMPTY: "#303a48"}

        def cell(x, w, text, bg, fg=WHITE, bold=True):
            if bg:
                round_rect(cv, x, y, x + w, y + ch, 8, fill=bg, outline=edge.get(bg, ""), width=1)
            cv.create_text(x + w / 2, y + ch / 2, text=text, fill=fg,
                           font=(FONT, F(13), "bold" if bold else "normal"))

        for wk in weeks:
            g = sched.get(wk)
            x = x0
            cv.create_text(x + 18, y + ch / 2, text=str(wk), fill=WHITE, font=(FONT, F(13), "bold"))
            x += 36 + gap
            if g:
                r = defense.get(g["opp_id"])
                opp = ("" if g["home"] else "@") + g["opp"]
                cv.create_text(x + 33, y + ch / 2, text=opp, fill=matchup_color(r) if r else WHITE,
                               font=(FONT, F(11), "bold"))
            else:
                cv.create_text(x + 33, y + ch / 2, text="BYE", fill=WHITE, font=(FONT, F(11), "bold"))
            x += 66 + gap
            has_game = wk in rows or wk in fp
            cells = list(zip(layout[2:], xs[2:]))
            if not g:                                   # bye week: empty cells
                for (_, wdt, _g), x in cells:
                    round_rect(cv, x, y, x + wdt, y + ch, 8, fill=CARD_BG, outline=EMPTY_EDGE)
            elif has_game and blank_week(wk, fp, rows, p["pos"]):   # 0.0 and no stats: "-" cells
                for (_, wdt, _g), x in cells:
                    round_rect(cv, x, y, x + wdt, y + ch, 8, fill=CARD_BG, outline=EMPTY_EDGE)
                    cv.create_text(x + wdt / 2, y + ch / 2, text="-", fill=GREY,
                                   font=(FONT, F(13), "bold"))
            elif not has_game:                          # future week (or missed game)
                txt = "DNP" if g.get("result") else "-"
                for (_, wdt, _g), x in cells:
                    cv.create_text(x + wdt / 2, y + ch / 2, text=txt if _g == "Fantasy" else "-",
                                   fill=GREY, font=(FONT, F(11), "bold"))
            else:
                v = fp.get(wk)
                cell(xs[2], fw, "-" if v is None else f"{v:.1f}", fpts_color(v, wk))
                fin = ranks.get(wk, {}).get(p["id"])
                cell(xs[3], fw, f"{p['pos'] if p['pos'] != 'D/ST' else 'DST'}{fin}" if fin else "-", C_MID)
                stats = rows.get(wk, {})
                for (name, h, grp), x in zip(cols, xs[4:]):
                    raw = stats.get(name, "")
                    val = num(raw)
                    if h == "TD":                       # any touchdown is good, none is neutral
                        bg = C_GOOD if val else C_MID
                    elif name == "interceptions":
                        bg = C_BAD if val else C_MID
                    else:
                        bg = shade(val, col_avg.get(name, 0))
                    cell(x, cw, raw if raw != "" else "-", bg)
            y += ch + gap

        if not weeks:
            cv.create_text(10, y + 10, text=f"No {season} data", anchor="w", fill=GREY,
                           font=(FONT, F(11), "bold"))
        if kx != 1.0 or ky != 1.0:
            cv.scale("all", 0, 0, kx, ky)
        cv.configure(scrollregion=(0, 0, base_w * kx, base_h * ky))
        cv.yview_moveto(kept if redraw else self._week_scroll(season, weeks, base_h * ky,
                                                               (ch + gap) * ky, 56 * ky))
        if not self._fitted:
            self.win.after_idle(lambda: self._fit(base_w, base_h))


def get_bytes_safe(url):
    try:
        return http_get(url)
    except Exception:
        return None


# ------------------------------------------------------------ standings ----
def bracket_plan(n):
    """Rounds of the winners bracket for n playoff teams. Each matchup is two slots:
    ("seed", s) or ("win", round, match). 6 teams: seeds 1-2 get a first-round bye."""
    if n <= 2:
        return [[(("seed", 1), ("seed", 2))]]
    if n <= 4:
        return [[(("seed", 1), ("seed", 4)), (("seed", 2), ("seed", 3))],
                [(("win", 0, 0), ("win", 0, 1))]]
    if n <= 6:
        return [[(("seed", 4), ("seed", 5)), (("seed", 3), ("seed", 6))],
                [(("seed", 1), ("win", 0, 0)), (("seed", 2), ("win", 0, 1))],
                [(("win", 1, 0), ("win", 1, 1))]]
    return [[(("seed", 1), ("seed", 8)), (("seed", 4), ("seed", 5)),
             (("seed", 3), ("seed", 6)), (("seed", 2), ("seed", 7))],
            [(("win", 0, 0), ("win", 0, 1)), (("win", 0, 2), ("win", 0, 3))],
            [(("win", 1, 0), ("win", 1, 1))]]



# ----------------------------------------------------------- settings ----
def switch_image(on, w=46, h=26):
    """iOS-style toggle switch (Pillow, supersampled)."""
    ss = 4
    img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    g = ImageDraw.Draw(img)
    g.rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=h * ss // 2,
                        fill=hex_rgb(GREEN if on else "#445063"))
    r = (h - 6) * ss // 2
    cx = (w - h // 2) * ss if on else h * ss // 2
    g.ellipse((cx - r, h * ss // 2 - r, cx + r, h * ss // 2 + r), fill=(255, 255, 255))
    return img.resize((w, h), Image.LANCZOS)


class SettingsPage:
    """The Settings page: a side panel in the full view, its own window when minimized."""
    WIDTH = 440
    ROW_BG, ROW_HOVER, SEP = "#19202b", "#222a36", "#2a3340"

    def __init__(self, overlay, host=None):
        self.ov = overlay
        self.embedded = host is not None
        if self.embedded:
            win = self.win = tk.Frame(host, bg=CARD_BG)
        else:
            win = self.win = tk.Toplevel(overlay.root)
            win.withdraw()
            win.title("Settings - Fantasy Overlay")
            win.attributes("-topmost", overlay.on_top_var.get())
            win.resizable(False, False)
            win.configure(bg=CARD_BG)
            win.protocol("WM_DELETE_WINDOW", overlay.toggle_settings)
            win.bind("<Escape>", lambda e: overlay.toggle_settings())
        self._imgs = {on: ImageTk.PhotoImage(switch_image(on), master=win) for on in (True, False)}
        # the rows live on a canvas so the page can scroll when it's taller than the matchup
        self.scroller = tk.Canvas(win, bg=CARD_BG, highlightthickness=0, width=self.WIDTH + 36,
                                  yscrollincrement=24)
        self.scroller.pack(fill="both", expand=True)
        body = tk.Frame(self.scroller, bg=CARD_BG, width=self.WIDTH)
        self.scroller.create_window(18, 4, window=body, anchor="nw", width=self.WIDTH)
        self.body = body

        self.section("DISPLAY")
        g = self.group()
        self.toggle_row(g, "Always on top",
                        "Off: other apps can open on top of it, like a normal app "
                        "(and it shows in the taskbar).",
                        overlay.on_top_var, overlay._toggle_on_top)
        self.sep(g)
        self.toggle_row(g, "Hide game times",
                        "Show only the opponent under each player.",
                        overlay.hide_times_var, overlay._toggle_hide_times)
        self.sep(g)
        self.opacity_row(g)
        self.sep(g)
        self.button_row(g, "Window size", "", "Reset",
                        lambda: overlay._max_restore is None and overlay._set_scale(1.0, final=True))

        self.section("NOTIFICATIONS")
        g = self.group()
        self.toggle_row(g, "Touchdown alerts",
                        "A pop-up when a player in your matchup scores a touchdown.",
                        overlay.alerts_var, overlay._toggle_alerts)
        self.sep(g)
        self.toggle_row(g, "Alert sound", "", overlay.sound_var, overlay._toggle_sound)
        if IS_WIN:
            self.sep(g)
            self.toggle_row(g, "Start with Windows", "Open the overlay when you sign in.",
                            overlay.startup_var, overlay._toggle_startup)

        self.section("DATA")
        g = self.group()
        self.toggle_row(g, "Cache data",
                        "Save cards, photos and logos so they open instantly.",
                        overlay.cache_var, overlay._toggle_cache)
        self.sep(g)
        self.button_row(g, "Refresh now", "", "Refresh", overlay.refresh)

        self.section("LEAGUE")
        g = self.group()
        self.league_row = self.button_row(g, "", "", "Change...", overlay._open_setup)
        self.sep(g)
        self.login_row = self.button_row(g, "ESPN sign-in", "", "Set up...",
                                         lambda: open_login_dialog(overlay))
        self.refresh_league()

        close = tk.Label(body, text="Close Fantasy Overlay", font=(FONT, 11, "bold"), fg=RED,
                         bg=self.ROW_BG, pady=7, cursor="hand2")
        close.pack(fill="x", pady=(12, 0))
        close.bind("<Button-1>", lambda e: overlay.root.destroy())
        close.bind("<Enter>", lambda e: close.configure(bg=self.ROW_HOVER))
        close.bind("<Leave>", lambda e: close.configure(bg=self.ROW_BG))
        tk.Frame(body, bg=CARD_BG, height=14).pack(fill="x")
        self.fit_height()
        self._bind_wheel(win)

        if not self.embedded:
            win.update_idletasks()
            x = overlay.root.winfo_x() - win.winfo_reqwidth() - 12
            if x < 0:
                x = overlay.root.winfo_x() + overlay.root.winfo_width() + 12
            win.geometry(f"+{max(0, x)}+{overlay.root.winfo_y()}")
            win.deiconify()

    # --------------------------------------------------------- scrolling --
    def fit_height(self):
        """As tall as the content, but no taller than the matchup (then it scrolls)."""
        self.body.update_idletasks()
        need = self.body.winfo_reqheight() + 4
        if self.embedded:
            avail = max(300, self.ov.cv.winfo_reqheight() - PANEL_BAR_H - 1)
        else:
            avail = max(400, self.ov._work_area()[3] - self.ov._work_area()[1] - 80)
        self.scroller.configure(height=min(need, avail), scrollregion=(0, 0, self.WIDTH + 36, need))

    def _bind_wheel(self, w):
        w.bind("<MouseWheel>", self._wheel, add="+")
        w.bind("<Button-4>", lambda e: self.scroller.yview_scroll(-2, "units"), add="+")
        w.bind("<Button-5>", lambda e: self.scroller.yview_scroll(2, "units"), add="+")
        for c in w.winfo_children():
            self._bind_wheel(c)

    def _wheel(self, e):
        if self.scroller.yview() != (0.0, 1.0):
            self.scroller.yview_scroll(-1 if e.delta > 0 else 1, "units")
        return "break"

    # --------------------------------------------------------- building --
    def section(self, text):
        tk.Label(self.body, text=text, font=(FONT, 9, "bold"), fg=GREY, bg=CARD_BG,
                 anchor="w").pack(fill="x", pady=(10, 4), padx=4)

    def group(self):
        g = tk.Frame(self.body, bg=self.ROW_BG)
        g.pack(fill="x")
        return g

    def sep(self, g):
        tk.Frame(g, bg=self.SEP, height=1).pack(fill="x", padx=(14, 0))

    def _row(self, g, title, sub):
        row = tk.Frame(g, bg=self.ROW_BG)
        row.pack(fill="x")
        text = tk.Frame(row, bg=self.ROW_BG)
        text.pack(side="left", fill="x", expand=True, padx=(14, 10), pady=7)
        t = tk.Label(text, text=title, font=(FONT, 11, "bold"), fg=WHITE, bg=self.ROW_BG, anchor="w")
        t.pack(fill="x")
        s = tk.Label(text, text=sub, font=(FONT, 9), fg=GREY, bg=self.ROW_BG, anchor="w",
                     justify="left", wraplength=self.WIDTH - 140)
        if sub:
            s.pack(fill="x", pady=(1, 0))
        row.title_lbl, row.sub_lbl = t, s
        return row

    def toggle_row(self, g, title, sub, var, command):
        row = self._row(g, title, sub)
        sw = tk.Label(row, image=self._imgs[bool(var.get())], bg=self.ROW_BG, cursor="hand2")
        sw.pack(side="right", padx=14)

        def flip(_=None):
            var.set(not var.get())
            sw.configure(image=self._imgs[bool(var.get())])
            command()
        for w in (row, sw, row.title_lbl, row.sub_lbl):
            w.bind("<Button-1>", flip)
        row.configure(cursor="hand2")
        return row

    def button_row(self, g, title, sub, label, command):
        row = self._row(g, title, sub)
        b = tk.Label(row, text=label, font=(FONT, 10, "bold"), fg=WHITE, bg=PILL, padx=14, pady=4,
                     cursor="hand2")
        b.pack(side="right", padx=14)
        b.bind("<Button-1>", lambda e: command())
        b.bind("<Enter>", lambda e: b.configure(bg="#445063"))
        b.bind("<Leave>", lambda e: b.configure(bg=PILL))
        return row

    def opacity_row(self, g):
        row = self._row(g, "Opacity", "How see-through the overlay is.")
        val = tk.Label(row, text="", font=(FONT, 10, "bold"), fg=WHITE, bg=self.ROW_BG, width=5)
        val.pack(side="right", padx=(0, 14))
        var = tk.IntVar(value=round(self.ov.opacity * 100))
        save_job = [None]

        def moved(v):
            v = int(float(v))
            val.configure(text=f"{v}%")
            self.ov._set_opacity(v / 100, save=False)
            if save_job[0]:
                self.win.after_cancel(save_job[0])
            save_job[0] = self.win.after(400, lambda: save_state(opacity=v / 100))
        # custom slider: grey track, green fill, white knob (40%..100%)
        cw, ch, r = 130, 26, 8
        sl = tk.Canvas(row, width=cw, height=ch, bg=self.ROW_BG, highlightthickness=0, cursor="hand2")
        sl.pack(side="right")
        lo, hi = r + 2, cw - r - 2

        def draw():
            sl.delete("all")
            x = lo + (var.get() - 40) / 60 * (hi - lo)
            sl.create_line(lo, ch / 2, hi, ch / 2, fill="#445063", width=4, capstyle="round")
            sl.create_line(lo, ch / 2, x, ch / 2, fill=GREEN, width=4, capstyle="round")
            sl.create_oval(x - r, ch / 2 - r, x + r, ch / 2 + r, fill=WHITE, outline="")

        def drag(e):
            v = 40 + (min(hi, max(lo, e.x)) - lo) / (hi - lo) * 60
            v = int(round(v / 5) * 5)
            if v != var.get():
                var.set(v)
                moved(v)
            draw()
        sl.bind("<Button-1>", drag)
        sl.bind("<B1-Motion>", drag)
        draw()
        val.configure(text=f"{var.get()}%")

    def refresh_login(self):
        on = bool(espn_cookie())
        self.login_row.sub_lbl.configure(text="Signed in: league history unlocked" if on
                                         else "For league history (past seasons)")
        if not self.login_row.sub_lbl.winfo_ismapped():
            self.login_row.sub_lbl.pack(fill="x", pady=(1, 0))

    def refresh_league(self):
        self.refresh_login()
        po = PLAYOFFS
        name = (self.ov.last or {}).get("league") or f"League {LEAGUE_ID}"
        self.league_row.title_lbl.configure(text=f"{MY_TEAM_NAME}")
        self.league_row.sub_lbl.configure(
            text=f"{name} · ID {LEAGUE_ID}\nPlayoffs: {po['teams']} teams, weeks {po['start']}–{po['champ']}")
        if not self.league_row.sub_lbl.winfo_ismapped():
            self.league_row.sub_lbl.pack(fill="x", pady=(1, 0))



class WinProbPage:
    """How my win probability moved this week (sampled by the overlay while it runs:
    ESPN only gives the current number)."""
    WIDTH, HEIGHT = 420, 300

    def __init__(self, overlay, host=None):
        self.ov = overlay
        self.embedded = host is not None
        if self.embedded:
            win = self.win = tk.Frame(host, bg=CARD_BG)
            overlay.panel_title("Win Probability")
        else:
            win = self.win = tk.Toplevel(overlay.root)
            win.title("Win Probability - Fantasy Overlay")
            win.configure(bg=CARD_BG)
            win.attributes("-topmost", overlay.on_top_var.get())
            win.resizable(False, False)
            win.bind("<Escape>", lambda e: win.destroy())
        self.cv = tk.Canvas(win, bg=CARD_BG, highlightthickness=0, width=self.WIDTH, height=self.HEIGHT + 120)
        self.cv.pack(padx=18, pady=(10, 14), anchor="nw")
        self.cv.bind("<Motion>", self._hover)
        self.cv.bind("<Leave>", lambda e: self.cv.delete("tip"))
        self.render()

    def render(self):
        cv, Wd = self.cv, self.WIDTH
        cv.delete("all")
        pts = win_history(self.ov)
        d = self.ov.last or {}
        m = next((m for m in d.get("matchups", []) if m["left"].get("is_me")), None)
        if m:
            me, opp = m["left"], m["right"]
            cur = me["win"] if me["win"] is not None else 0.5
            cv.create_text(4, 22, text=f"{cur * 100:.0f}%", anchor="w", fill=GREEN if cur >= 0.5 else RED,
                           font=(FONT, 26, "bold"))
            cv.create_text(92, 16, text=f"{me['name']} to win", anchor="w", fill=WHITE, font=(FONT, 11, "bold"))
            cv.create_text(92, 34, text=f"vs {opp['name']}  ·  {me['score']:.1f} – {opp['score']:.1f}",
                           anchor="w", fill=GREY, font=(FONT, 10))
        top, bot, x0, x1 = 64, 64 + self.HEIGHT - 70, 38, Wd - 8
        self._geom = (top, bot, x0, x1, pts)
        for v in (0, 0.25, 0.5, 0.75, 1.0):              # grid: 0..100%
            y = bot - (bot - top) * v
            cv.create_line(x0, y, x1, y, fill="#364150" if v == 0.5 else "#1d2430",
                           dash=(3, 3) if v == 0.5 else None)
            cv.create_text(x0 - 6, y, text=f"{int(v * 100)}%", anchor="e", fill=GREY, font=(FONT, 9))
        if len(pts) < 2:
            cv.create_text((x0 + x1) / 2, (top + bot) / 2, text="Collecting data...\nThe graph fills in "
                           "while the overlay is open.", fill=GREY, font=(FONT, 10, "bold"), justify="center")
        else:
            t0, t1 = pts[0][0], max(pts[-1][0], pts[0][0] + 1)
            xy = [(x0 + (x1 - x0) * (t - t0) / (t1 - t0), bot - (bot - top) * w) for t, w, *_ in pts]
            # shaded area relative to 50%, then the line (green above 50%, red below)
            mid = bot - (bot - top) * 0.5
            for (xa, ya), (xb, yb) in zip(xy, xy[1:]):
                col = GREEN if (ya + yb) / 2 <= mid else RED
                cv.create_polygon(xa, mid, xa, ya, xb, yb, xb, mid, fill="#16301f" if col == GREEN else "#3a1c1c",
                                  outline="")
                cv.create_line(xa, ya, xb, yb, fill=col, width=2)
            from datetime import datetime
            for t, anchor, x in ((t0, "w", x0), (t1, "e", x1)):
                cv.create_text(x, bot + 14, text=datetime.fromtimestamp(t).strftime("%a %I:%M %p").replace(" 0", " "),
                               anchor=anchor, fill=GREY, font=(FONT, 9))
        cv.create_text(4, bot + 44, text="Recorded while the overlay is running; ESPN only shares the "
                       "current number.", anchor="w", fill="#6b778a", font=(FONT, 9), width=Wd - 8)
        cv.configure(height=bot + 64)

    def _hover(self, e):
        self.cv.delete("tip")
        top, bot, x0, x1, pts = getattr(self, "_geom", (0, 0, 0, 0, []))
        if len(pts) < 2 or not (x0 <= e.x <= x1):
            return
        t0, t1 = pts[0][0], max(pts[-1][0], pts[0][0] + 1)
        t = t0 + (e.x - x0) / (x1 - x0) * (t1 - t0)
        sample = min(pts, key=lambda q: abs(q[0] - t))
        x = x0 + (x1 - x0) * (sample[0] - t0) / (t1 - t0)
        y = bot - (bot - top) * sample[1]
        from datetime import datetime
        label = f"{datetime.fromtimestamp(sample[0]).strftime('%a %I:%M %p').replace(' 0', ' ')}   {sample[1] * 100:.0f}%"
        if len(sample) > 3:
            label += f"   {sample[2]:.1f}–{sample[3]:.1f}"
        self.cv.create_line(x, top, x, bot, fill="#445063", tags="tip")
        self.cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=WHITE, outline="", tags="tip")
        tid = self.cv.create_text(min(max(x, x0 + 90), x1 - 90), top - 10, text=label, fill=WHITE,
                                  font=(FONT, 9, "bold"), tags="tip")
        bx = self.cv.bbox(tid)
        bg = self.cv.create_rectangle(bx[0] - 6, bx[1] - 3, bx[2] + 6, bx[3] + 3, fill="#2a3340", outline="",
                                      tags="tip")
        self.cv.tag_lower(bg, tid)


def win_history(overlay):
    """This week's [(time, win, my score, their score)] samples for my matchup."""
    h = load_state().get("winhist") or {}
    d = overlay.last or {}
    if h.get("league") != LEAGUE_ID or h.get("week") != d.get("week"):
        return []
    return [tuple(q) for q in h.get("pts", [])]


class HistoryPage:
    """A league member's history: finishing positions year by year, titles, record."""
    WIDTH = 420

    def __init__(self, overlay, team_id, host=None):
        self.ov, self.team_id = overlay, team_id
        self.embedded = host is not None
        self._imgs = []
        if self.embedded:
            win = self.win = tk.Frame(host, bg=CARD_BG)
        else:
            win = self.win = tk.Toplevel(overlay.root)
            win.title("League History - Fantasy Overlay")
            win.configure(bg=CARD_BG)
            win.attributes("-topmost", overlay.on_top_var.get())
            win.resizable(False, False)
            win.bind("<Escape>", lambda e: win.destroy())
            x = overlay.root.winfo_x() - self.WIDTH - 50
            if x < 0:
                x = overlay.root.winfo_x() + overlay.root.winfo_width() + 12
            win.geometry(f"+{max(0, x)}+{overlay.root.winfo_y()}")
        self.cv = tk.Canvas(win, bg=CARD_BG, highlightthickness=0, width=self.WIDTH, height=200)
        self.cv.pack(padx=18, pady=(10, 14), anchor="nw")
        name = next((t["name"] for m in (overlay.last or {}).get("matchups", [])
                     for t in (m["left"], m["right"]) if t["id"] == team_id), "League History")
        self.title(name)
        self.cv.create_text(4, 20, text="Loading league history...", anchor="w", fill=GREY,
                            font=(FONT, 11, "bold"))
        self.load()

    def title(self, name):
        if self.embedded:
            self.ov.panel_title(f"{name}  ·  League History")
        else:
            self.win.title(f"{name} - League History")

    def load(self):
        def run():
            try:
                h = league_history(self.team_id)
            except Exception:
                h = None
            try:
                self.win.after(0, lambda: self.win.winfo_exists() and self.render(h))
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def target_height(self):
        if self.embedded:
            return max(420, self.ov.cv.winfo_height() - PANEL_BAR_H - 1 - 24)
        return 640

    def render(self, h):
        cv = self.cv
        cv.delete("all")
        self._imgs = []
        Wd = self.WIDTH
        if not h:
            cv.configure(height=60)
            cv.create_text(4, 20, text="Couldn't load this team's history.", anchor="w", fill=GREY,
                           font=(FONT, 11, "bold"))
            return
        self.title(h["name"])
        H = self.target_height()
        rows = [("All-Time Record", h["record"]), ("Total Matchups Played", str(h["matchups"])),
                ("Seasons Played", str(h["seasons"]))]
        note_h = 64 if h["needs_login"] else 0
        fixed = 34 + 76 + 14 + 26 + 14 + 74 + 8 + 44 * len(rows) + note_h
        ch = max(150, H - fixed)
        cv.configure(height=fixed + ch)
        shapes = []                                       # (kind, geometry, colour)
        # title + average finish
        cv.create_text(0, 14, text="Finishing Position", anchor="w", fill=WHITE, font=(FONT, 15, "bold"))
        y = 34
        shapes.append(("box", (0, y, Wd, y + 76)))
        cv.create_text(16, y + 22, text="AVERAGE FINISHING POSITION", anchor="w", fill=GREY,
                       font=(FONT, 9))
        cv.create_text(16, y + 52, text=ordinal(h["avg"]) if h["avg"] else "-", anchor="w", fill=WHITE,
                       font=(FONT, 20, "bold"))
        y += 76 + 14
        cv.create_text(0, y + 12, text="Year by Year", anchor="w", fill=WHITE, font=(FONT, 11, "bold"))
        y += 26
        # chart: finishing rank (1 at the top) by season
        size = max(2, h["size"])
        left, right = 34, Wd - 14
        top, bottom = y + 14, y + ch - 30
        ticks = list(range(1, size + 1, 3))
        for r in ticks:
            ry = top + (r - 1) / (size - 1) * (bottom - top)
            cv.create_text(4, ry, text=str(r), anchor="w", fill=GREY, font=(FONT, 9))
            cv.create_line(left, ry, right, ry, fill="#5d697c", dash=(4, 4))
        years = h["years"]
        pts = []
        self._hover_pts = []
        if years:
            n = len(years)
            for i, (yr, fin, _sz) in enumerate(years):
                x = (left + right) / 2 if n == 1 else left + i * (right - left) / (n - 1)
                ry = top + (fin - 1) / (size - 1) * (bottom - top)
                pts.append((x, ry))
                self._hover_pts.append((x, ry, yr, fin))
                cv.create_text(x, bottom + 18, text=str(yr), fill=WHITE, font=(FONT, 10),
                               anchor="center" if 0 < i < n - 1 or n == 1 else ("w" if i == 0 else "e"))
            shapes.append(("chart", (pts, bottom)))
        else:
            msg = "Sign in to ESPN to see past seasons" if h["needs_login"] else "No finished seasons yet"
            cv.create_text((left + right) / 2, (top + bottom) / 2, text=msg, fill=GREY, font=(FONT, 10, "bold"))
        y += ch + 14
        # three stat boxes
        bw = (Wd - 20) / 3
        for i, (label, val) in enumerate((("CHAMP. WON", h["champs"]), ("PLAYOFF APP.", h["playoffs"]),
                                          ("TOP 3 FINISHES", h["top3"]))):
            x = i * (bw + 10)
            shapes.append(("box", (x, y, x + bw, y + 74)))
            cv.create_text(x + 14, y + 22, text=label, anchor="w", fill=GREY, font=(FONT, 9))
            cv.create_text(x + 14, y + 50, text=str(val) if years else "-", anchor="w", fill=WHITE,
                           font=(FONT, 18, "bold"))
        y += 74 + 8
        for label, val in rows:
            cv.create_text(0, y + 22, text=label, anchor="w", fill=GREY, font=(FONT, 11, "bold"))
            cv.create_text(Wd, y + 22, text=val, anchor="e", fill=WHITE, font=(FONT, 11, "bold"))
            y += 44
            cv.create_line(0, y, Wd, y, fill=S_LINE)
        if h["needs_login"]:
            cv.create_text(0, y + 20, text="Past seasons need ESPN sign-in (this season shown).",
                           anchor="w", fill=GREY, font=(FONT, 9))
            b = tk.Label(cv, text="Set up ESPN sign-in", font=(FONT, 10, "bold"), fg=WHITE, bg=PILL,
                         padx=12, pady=3, cursor="hand2")
            b.bind("<Button-1>", lambda e: open_login_dialog(self.ov, on_saved=self.load))
            cv.create_window(0, y + 46, window=b, anchor="w")
        # smooth boxes, line and green fill (Pillow, supersampled)
        ss = 3
        ih = int(cv.cget("height"))
        img = Image.new("RGBA", (Wd * ss, ih * ss), hex_rgb(CARD_BG) + (255,))
        g = ImageDraw.Draw(img)
        for kind, geo in shapes:
            if kind == "box":
                x1, y1, x2, y2 = (v * ss for v in geo)
                g.rounded_rectangle((x1, y1, x2 - 1, y2 - 1), radius=12 * ss, outline=hex_rgb("#364150"),
                                    width=ss)
            elif kind == "chart":
                pts, base = geo
                P = [(x * ss, yy * ss) for x, yy in pts]
                if len(P) > 1:
                    # green fill under the line, fading downwards
                    mask = Image.new("L", img.size, 0)
                    ImageDraw.Draw(mask).polygon(P + [(P[-1][0], base * ss), (P[0][0], base * ss)], fill=255)
                    grad = Image.new("L", (1, img.size[1]), 0)
                    top_y = min(p[1] for p in P)
                    for yy in range(img.size[1]):
                        t = (yy - top_y) / max(1, base * ss - top_y)
                        grad.putpixel((0, yy), int(max(0, min(1, 1 - t)) * 70 + 18) if yy >= top_y else 88)
                    alpha = Image.composite(grad.resize(img.size), Image.new("L", img.size, 0), mask)
                    fill = Image.new("RGBA", img.size, hex_rgb(GREEN) + (0,))
                    fill.putalpha(alpha)
                    img.alpha_composite(fill)
                    g = ImageDraw.Draw(img)
                    g.line(P, fill=hex_rgb(GREEN), width=3 * ss, joint="curve")
                for x, yy in P:
                    r = 5 * ss
                    g.ellipse((x - r, yy - r, x + r, yy + r), fill=hex_rgb(CARD_BG), outline=hex_rgb(GREEN),
                              width=2 * ss)
        ph = ImageTk.PhotoImage(img.resize((Wd, ih), Image.LANCZOS), master=self.win)
        self._imgs.append(ph)
        cv.tag_lower(cv.create_image(0, 0, image=ph, anchor="nw"))
        self._chart_box = (left - 20, top - 20, right + 20, bottom + 30)
        cv.bind("<Motion>", self._hover)
        cv.bind("<Leave>", lambda e: cv.delete("tip"))

    def _hover(self, e):
        """Over the Year by Year chart: show the nearest season's finish."""
        cv = self.cv
        cv.delete("tip")
        pts = getattr(self, "_hover_pts", [])
        x1, y1, x2, y2 = getattr(self, "_chart_box", (0, 0, 0, 0))
        if not pts or not (x1 <= e.x <= x2 and y1 <= e.y <= y2):
            return
        x, y, yr, fin = min(pts, key=lambda p: abs(p[0] - e.x))
        text = f"{yr}:  {ordinal(fin)} place"
        f = tkfont.Font(family=FONT, size=10, weight="bold")
        w, h = f.measure(text) + 20, 28
        bx = min(max(0, x - w / 2), self.WIDTH - w)
        by = y - h - 12 if y - h - 12 > y1 else y + 12      # above the point, or below near the top
        cv.create_line(x, y1 + 20, x, y2 - 30, fill="#445063", tags="tip")
        cv.create_rectangle(bx, by, bx + w, by + h, fill="#2a3340", outline=GREEN, tags="tip")
        cv.create_text(bx + w / 2, by + h / 2, text=text, fill=WHITE, font=(FONT, 10, "bold"), tags="tip")
        r = 6
        cv.create_oval(x - r, y - r, x + r, y + r, fill=GREEN, outline=WHITE, width=2, tags="tip")


def open_login_dialog(overlay, on_saved=None):
    """ESPN sign-in: paste the espn_s2 and SWID cookies once. Saved only on this computer,
    sent only to ESPN's fantasy API (to read past seasons of the league)."""
    if getattr(overlay, "_login_win", None) is not None and overlay._login_win.winfo_exists():
        overlay._login_win.lift()
        return
    st = load_state()
    win = overlay._login_win = tk.Toplevel(overlay.root)
    win.title("ESPN sign-in - Fantasy Overlay")
    win.configure(bg=PANEL, padx=22, pady=18)
    win.attributes("-topmost", True)
    win.resizable(False, False)
    lab, txt = (FONT, 9, "bold"), (FONT, 10)
    tk.Label(win, text="ESPN sign-in", font=(FONT, 15, "bold"), fg=WHITE, bg=PANEL).pack(anchor="w")
    steps = ("Needed to read past seasons of your league (league history).\n\n"
             "1.  Open fantasy.espn.com in your browser and sign in.\n"
             "2.  Press Ctrl+Shift+I (or F12 / Fn+F12) to open the developer tools.\n"
             "3.  Chrome / Edge: click the Application tab (if hidden, click  >>  in the\n"
             "     tab row). Firefox: click the Storage tab.\n"
             "4.  In the left list: Cookies > https://fantasy.espn.com\n"
             "5.  Type espn_s2 in the Filter box, double-click its Value and copy it.\n"
             "     Do the same for SWID. Paste both below.\n\n"
             "They're saved only on this computer and sent only to ESPN.")
    tk.Label(win, text=steps, font=(FONT, 9), fg=GREY, bg=PANEL, justify="left").pack(anchor="w", pady=(6, 12))
    entries = {}
    for key, label in (("espn_s2", "ESPN_S2"), ("swid", "SWID")):
        tk.Label(win, text=label, font=lab, fg=GREY, bg=PANEL).pack(anchor="w")
        e = tk.Entry(win, font=txt, bg=PILL, fg=WHITE, insertbackground=WHITE, relief="flat", width=52)
        e.insert(0, st.get(key, ""))
        e.pack(anchor="w", ipady=5, pady=(2, 10))
        entries[key] = e
    status = tk.Label(win, text="", font=lab, fg=GREY, bg=PANEL, justify="left")
    status.pack(anchor="w")
    btns = tk.Frame(win, bg=PANEL)
    btns.pack(anchor="w", pady=(10, 0))

    def clear_hist():
        with _card_lock:
            for k in [k for k in _card_cache if k[0] == "hist"]:
                _card_cache.pop(k, None)

    def save():
        save_state(espn_s2=entries["espn_s2"].get().strip(), swid=entries["swid"].get().strip())
        clear_hist()
        status.configure(text="Checking with ESPN...", fg=GREY)

        def test():
            prev = []
            try:
                prev = fetch_season_teams(SEASON)["prev"]
                if prev:
                    fetch_season_teams(prev[-1])
                ok, msg = True, "Connected. League history is available."
            except NeedsLogin:
                ok, msg = False, "ESPN didn't accept these. Check both values and try again."
            except Exception:
                ok, msg = False, "Couldn't reach ESPN. Try again in a moment."
            if ok and not prev:
                msg = "Saved. (This league has no past seasons on ESPN.)"
            win.after(0, lambda: win.winfo_exists() and status.configure(text=msg, fg=GREEN if ok else RED))
            if ok:
                overlay.root.after(0, overlay.retry_login_images)
            if ok and on_saved:
                overlay.root.after(0, on_saved)
            overlay.root.after(0, overlay.refresh_settings_page)
        threading.Thread(target=test, daemon=True).start()

    def clear():
        for e in entries.values():
            e.delete(0, "end")
        save_state(espn_s2="", swid="")
        clear_hist()
        status.configure(text="Signed out.", fg=GREY)
        overlay.refresh_settings_page()

    for text, cmd, bg, fg in (("Save", save, GREEN, "#000000"), ("Sign out", clear, PILL, WHITE)):
        b = tk.Label(btns, text=text, font=(FONT, 10, "bold"), bg=bg, fg=fg, padx=16, pady=5, cursor="hand2")
        b.pack(side="left", padx=(0, 8))
        b.bind("<Button-1>", lambda e, c=cmd: c())
    win.bind("<Return>", lambda e: save())
    win.bind("<Escape>", lambda e: win.destroy())
    win.update_idletasks()
    win.geometry(f"+{overlay.root.winfo_x() + 40}+{overlay.root.winfo_y() + 80}")
    win.lift()
    win.focus_force()
    entries["espn_s2"].focus_set()


# standings palette
S_BOX, S_LINE, S_CONN, S_MINE = "#19202b", "#2a3340", "#445063", "#2f6b3e"
S_STRIPE, S_ME_ROW = "#141922", "#15241a"


class StandingsWindow:
    """League standings: playoff bracket (left) and standings table (right)."""
    BOX_W, ROW_H, COL_GAP = 166, 26, 28
    TABLE_COLS = [("RECORD", 72, "e"), ("WIN%", 58, "e"), ("PF", 80, "e"), ("PA", 80, "e"),
                  ("STRK", 54, "e"), ("PLAYOFF %", 88, "e")]
    T_ROW = 40

    def __init__(self, overlay, host=None):
        self.ov = overlay
        self.embedded = host is not None
        self._imgs = []
        self._save_job = None
        if self.embedded:                 # panel inside the main window
            win = self.win = tk.Frame(host, bg=CARD_BG)
            self.cv = tk.Canvas(win, bg=CARD_BG, highlightthickness=0)
            self.cv.pack(padx=16, pady=(12, 16), anchor="nw")
            self.render()
            return
        win = self.win = tk.Toplevel(overlay.root)
        win.withdraw()
        win.title("League Standings - Fantasy Overlay")
        win.configure(bg=CARD_BG)
        win.attributes("-topmost", overlay.on_top_var.get())
        win.resizable(False, False)
        self.cv = tk.Canvas(win, bg=CARD_BG, highlightthickness=0)
        self.cv.pack(padx=14, pady=14)
        win.bind("<Escape>", lambda e: overlay.toggle_standings())
        win.protocol("WM_DELETE_WINDOW", overlay.toggle_standings)
        win.bind("<Configure>", self._moved)
        self.render()
        pos = load_state().get("standings_pos")
        win.update_idletasks()
        if pos:
            win.geometry(f"+{pos[0]}+{pos[1]}")
        else:
            win.geometry(f"+{max(0, overlay.root.winfo_x() - win.winfo_reqwidth() - 12)}"
                         f"+{overlay.root.winfo_y()}")
        win.deiconify()

    def _moved(self, e):
        if e.widget is not self.win:
            return
        if self._save_job:
            self.win.after_cancel(self._save_job)
        self._save_job = self.win.after(
            400, lambda: self.win.winfo_exists() and save_state(
                standings_pos=[self.win.winfo_x(), self.win.winfo_y()]))

    def _logo(self, url, size):
        raw = self.ov.raw.get(url) if url else None
        if not raw:
            return None
        try:
            ph = ImageTk.PhotoImage(load_any_image(raw, size), master=self.win)
            self._imgs.append(ph)
            return ph
        except Exception:
            return None

    @staticmethod
    def _fit(font, text, width):
        f = tkfont.Font(font=font)
        if f.measure(text) <= width:
            return text
        while text and f.measure(text + "…") > width:
            text = text[:-1]
        return text.rstrip() + "…"

    # layout: size factor k (matches the matchup view when fitted to the screen) and
    # side-by-side (bracket left, table right) or stacked (bracket above the table)
    k = 1.0
    stack = False
    PAD_X, PAD_Y = 32, 28                     # canvas padding inside the panel (pack padx/pady)

    def z(self, v):
        return round(v * self.k)

    def font(self, size, bold=True):
        return (FONT, max(7, round(size * self.k)), "bold") if bold else (FONT, max(7, round(size * self.k)))

    def set_layout(self, k, stack):
        if (k, stack) != (self.k, self.stack):
            self.k, self.stack = k, stack
            self.render()

    def size_for(self, k, stack):
        """Panel size (px) the standings would need at size k in that layout."""
        d = self.ov.last
        if not d or "standings" not in d:
            return 440, 110
        n = len(d["standings"])
        rounds = len(bracket_plan(PLAYOFFS["teams"]))
        first = len(bracket_plan(PLAYOFFS["teams"])[0])
        tw = 50 + 36 + self.NAME_W + sum(c[1] for c in self.TABLE_COLS)
        th = 36 + n * self.T_ROW + 2
        bw = rounds * (self.BOX_W + self.COL_GAP) + self.BOX_W
        bh = 48 + max(first * (self.ROW_H * 2 + 18) - 18, 2 * self.ROW_H + 34) + 2
        if stack:
            w, h = tw, bh + 30 + th
        else:
            w, h = bw + 36 + tw, max(bh, th)
        return round(w * k) + self.PAD_X, round(h * k) + self.PAD_Y + PANEL_BAR_H + 4

    def render(self):
        cv = self.cv
        cv.delete("all")
        self._imgs = []
        z = self.z
        d = self.ov.last
        if not d or "standings" not in d:
            cv.configure(width=420, height=80)
            cv.create_text(10, 40, text="Loading standings...", anchor="w", fill=GREY,
                           font=(FONT, 11, "bold"))
            return
        tw, th = self._table_size(d)
        if self.stack:                       # bracket stretched to the table's width, on top
            box_w = (tw - len(bracket_plan(PLAYOFFS["teams"])) * z(self.COL_GAP)) \
                // (len(bracket_plan(PLAYOFFS["teams"])) + 1)
            bw, bh = self._bracket(d, 0, 0, draw=False, box_w=box_w)
            gap = z(30)
            cv.configure(width=tw, height=bh + gap + th)
            self._bracket(d, 0, 0, draw=True, box_w=box_w)
            self._table(d, 0, bh + gap)
        else:
            bw, bh = self._bracket(d, 0, 0, draw=False)
            gap = z(36)
            cv.configure(width=bw + gap + tw, height=max(bh, th))
            self._bracket(d, 0, 0, draw=True)
            cv.create_line(bw + gap // 2, 0, bw + gap // 2, max(bh, th), fill=S_LINE)
            self._table(d, bw + gap, 0)

    # ------------------------------------------------------------ bracket --
    def _bracket(self, d, x0, y0, draw, box_w=None):
        z = self.z
        n = PLAYOFFS["teams"]
        plan = bracket_plan(n)
        rounds = len(plan)
        champ = PLAYOFFS["champ"]
        by_seed = {t["seed"]: t for t in d["standings"]}
        by_id = {t["id"]: t for t in d["standings"]}
        games = d.get("games", [])
        BW, RH, GAP = box_w or z(self.BOX_W), z(self.ROW_H), z(self.COL_GAP)
        box_h = RH * 2
        top0 = z(48)                                  # below the round titles
        first = len(plan[0])
        spacing = box_h + z(18)
        # vertical centre of each matchup (whole pixels: lines stay straight)
        centers = [[top0 + i * spacing + box_h // 2 for i in range(first)]]
        for r in range(1, rounds):
            row = []
            for i, (a, b) in enumerate(plan[r]):
                feeders = [centers[s[1]][s[2]] for s in (a, b) if s[0] == "win"]
                row.append(round(sum(feeders) / len(feeders)) if feeders
                           else top0 + i * spacing + box_h // 2)
            centers.append(row)
        width = rounds * (BW + GAP) + BW
        height = max(top0 + first * spacing - z(18),
                     max(max(c) for c in centers) + z(34)) + 2
        if not draw:
            return width, height
        cv = self.cv
        shapes = []                                   # drawn smooth with Pillow, under the text
        winners = {}
        dim = "#8b96a8"

        def team_for(slot):
            if slot[0] == "seed":
                return by_seed.get(slot[1])
            return winners.get((slot[1], slot[2]))

        names = {1: "CHAMPIONSHIP", 2: "SEMIFINALS", 3: "QUARTERFINALS"}
        for r in range(rounds):
            week = champ - (rounds - 1 - r)
            x = x0 + r * (BW + GAP)
            label = names.get(rounds - r, f"ROUND {r + 1}")
            cv.create_text(x + 2, y0 + z(10), text=label, anchor="w", fill=GOLD, font=self.font(10))
            cv.create_text(x + 2, y0 + z(28), text=f"Week {week}", anchor="w", fill=GREY,
                           font=self.font(9, False))
            for i, (a, b) in enumerate(plan[r]):
                ta, tb = team_for(a), team_for(b)
                game = None
                if ta and tb:
                    game = next((g for g in games if g["week"] == week
                                 and {g["home"], g["away"]} == {ta["id"], tb["id"]}), None)
                win_id = None
                pts = {}
                if game:
                    pts = {game["home"]: game["hp"], game["away"]: game["ap"]}
                    if game["winner"] in ("HOME", "AWAY"):
                        win_id = game["home"] if game["winner"] == "HOME" else game["away"]
                        winners[(r, i)] = by_id.get(win_id)
                cy = y0 + centers[r][i]
                top = cy - box_h // 2
                mine = any(t and t["is_me"] for t in (ta, tb))
                shapes.append(("box", (x, top, x + BW, top + box_h), S_BOX, S_MINE if mine else S_LINE))
                shapes.append(("line", [(x + z(8), cy), (x + BW - z(8), cy)], S_LINE, 1))
                for k, t in enumerate((ta, tb)):
                    ry = top + RH * k + RH // 2
                    if not t:
                        cv.create_text(x + z(12), ry, text="TBD", anchor="w", fill=dim, font=self.font(10, False))
                        continue
                    lost = win_id is not None and win_id != t["id"]
                    col = dim if lost else (GREEN if t["is_me"] else WHITE)
                    cv.create_text(x + z(12), ry, text=str(t["seed"]), anchor="w", fill=GREY,
                                   font=self.font(9))
                    cv.create_text(x + z(28), ry, text=self._fit(self.font(10), t["name"], BW - z(80)),
                                   anchor="w", fill=col, font=self.font(10))
                    if t["id"] in pts:
                        won = win_id == t["id"]
                        cv.create_text(x + BW - z(12), ry, text=f"{pts[t['id']]:.1f}", anchor="e",
                                       fill=GREEN if won else (dim if lost else WHITE), font=self.font(10))
                # connector into the next round: straight lines with square corners
                if r + 1 < rounds:
                    for j, (na, nb) in enumerate(plan[r + 1]):
                        for k, sl in enumerate((na, nb)):
                            if sl[0] == "win" and sl[1] == r and sl[2] == i:
                                ny = y0 + centers[r + 1][j] - box_h // 2 + RH * k + RH // 2
                                mx = x + BW + GAP // 2
                                shapes.append(("line", [(x + BW, cy), (mx, cy), (mx, ny),
                                                        (x + BW + GAP, ny)], S_CONN, 2))
        # champion
        x = x0 + rounds * (BW + GAP)
        cy = y0 + centers[-1][0]
        shapes.append(("line", [(x - GAP, cy), (x, cy)], S_CONN, 2))
        champion = winners.get((rounds - 1, 0))
        shapes.append(("box", (x, cy - z(30), x + BW, cy + z(30)), "#2a2410", GOLD))
        cv.create_text(x + BW // 2, cy - z(12), text="CHAMPION", fill=GOLD, font=self.font(9))
        cv.create_text(x + BW // 2, cy + z(9), text=self._fit(self.font(11), champion["name"], BW - z(16))
                       if champion else "TBD", fill=GREEN if champion and champion["is_me"] else WHITE,
                       font=self.font(11))
        # paint the boxes and lines (supersampled: smooth corners, perfectly straight lines)
        ss = 3
        lw = max(1, round(self.k))
        img = Image.new("RGB", (width * ss, height * ss), hex_rgb(CARD_BG))
        g = ImageDraw.Draw(img)
        for kind, geo, a, b in shapes:
            if kind == "box":
                x1, y1, x2, y2 = (v * ss for v in geo)
                g.rounded_rectangle((x1, y1, x2 - 1, y2 - 1), radius=z(7) * ss, fill=hex_rgb(a),
                                    outline=hex_rgb(b), width=lw * ss)
        for kind, geo, a, b in shapes:
            if kind == "line":
                pts = [(px * ss, py * ss) for px, py in geo]
                hw = b * lw * ss / 2
                for p1, p2 in zip(pts, pts[1:]):
                    g.line((p1, p2), fill=hex_rgb(a), width=round(b * lw * ss))
                    for px, py in (p1, p2):          # square joints
                        g.rectangle((px - hw, py - hw, px + hw - 1, py + hw - 1), fill=hex_rgb(a))
        ph = ImageTk.PhotoImage(img.resize((width, height), Image.LANCZOS), master=self.win)
        self._imgs.append(ph)
        cv.tag_lower(cv.create_image(x0, y0, image=ph, anchor="nw"))
        return width, height

    # -------------------------------------------------------------- table --
    NAME_W = 172

    def sort_by(self, col):
        """Header click: highest first -> lowest first -> default (standings) order."""
        cur = getattr(self, "sort", None)
        if cur is None or cur[0] != col:
            self.sort = (col, True)
        elif cur[1]:
            self.sort = (col, False)
        else:
            self.sort = None
        self.render()

    @staticmethod
    def _sort_key(t, col):
        name = StandingsWindow.TABLE_COLS[col][0]
        if name in ("RECORD", "WIN%"):
            return (t["pct"], t["pf"])
        if name == "PF":
            return t["pf"]
        if name == "PA":
            return t["pa"]
        if name == "STRK":
            st = t.get("streak") or ""
            n = int(st[1:]) if st[1:].isdigit() else 0
            return n if st[:1] == "W" else -n
        if name == "PLAYOFF %":
            return t["playoff_pct"] if t["playoff_pct"] is not None else -1
        return 0

    def _table_size(self, d):
        w = 50 + 36 + self.NAME_W + sum(c[1] for c in self.TABLE_COLS)
        return self.z(w), self.z(36 + len(d["standings"]) * self.T_ROW) + 2

    def _table(self, d, x0, y0):
        cv, z = self.cv, self.z
        w, _ = self._table_size(d)
        row = z(self.T_ROW)
        cv.create_text(x0 + z(10), y0 + z(16), text="LEAGUE STANDINGS", anchor="w", fill=WHITE,
                       font=self.font(11))
        x = x0 + z(50 + 36 + self.NAME_W)
        col_x = []
        sort = getattr(self, "sort", None)            # (column, highest_first) or None
        for j, (name, cw, anchor) in enumerate(self.TABLE_COLS):
            col_x.append(x + z(cw - 10))
            active = sort is not None and sort[0] == j
            label = name + ((" ▼" if sort[1] else " ▲") if active else "")
            tag = f"hdr{j}"
            # invisible hit box over the whole header cell, then the label
            cv.create_rectangle(x, y0, x + z(cw), y0 + z(32), fill=CARD_BG, outline="", tags=tag)
            cv.create_text(x + z(cw - 10), y0 + z(16), text=label, anchor="e",
                           fill=WHITE if active else GREY, font=self.font(9), tags=tag)
            cv.tag_bind(tag, "<Button-1>", lambda e, j=j: self.sort_by(j))
            cv.tag_bind(tag, "<Enter>", lambda e: cv.configure(cursor="hand2"))
            cv.tag_bind(tag, "<Leave>", lambda e: cv.configure(cursor=""))
            x += z(cw)
        cv.create_line(x0, y0 + z(34), x0 + w, y0 + z(34), fill=S_LINE)
        y = y0 + z(36)
        cut = PLAYOFFS["teams"]
        teams = list(d["standings"])
        if sort is not None:
            teams.sort(key=lambda t: self._sort_key(t, sort[0]), reverse=sort[1])
            cut = 0                                   # playoff line only in the default order
        for i, t in enumerate(teams):
            if t["is_me"]:
                cv.create_rectangle(x0, y, x0 + w, y + row, fill=S_ME_ROW, outline="")
                cv.create_rectangle(x0, y, x0 + max(3, z(3)), y + row, fill=GREEN, outline="")
            elif i % 2:
                cv.create_rectangle(x0, y, x0 + w, y + row, fill=S_STRIPE, outline="")
            cy = y + row // 2
            in_po = (t["seed"] or 99) <= cut
            if t["clinch"]:
                cv.create_text(x0 + z(12), cy, text=t["clinch"], anchor="w", fill=GREY, font=self.font(9))
            cv.create_text(x0 + z(44), cy, text=str(t["seed"]), anchor="e", fill=WHITE if in_po else GREY,
                           font=self.font(11))
            ph = self._logo(t["logo"], z(28))
            if ph:
                cv.create_image(x0 + z(50 + 17), cy, image=ph)
            tag = f"tm{t['id']}"
            cv.create_text(x0 + z(50 + 36), cy, text=self._fit(self.font(11), t["name"], z(self.NAME_W - 8)),
                           anchor="w", fill=GREEN if t["is_me"] else WHITE, font=self.font(11), tags=tag)
            if ph:
                cv.addtag_withtag(tag, cv.find_closest(x0 + z(50 + 17), cy)[0])
            cv.tag_bind(tag, "<Button-1>", lambda e, tid=t["id"]: self.ov.open_history(tid))
            cv.tag_bind(tag, "<Enter>", lambda e: cv.configure(cursor="hand2"))
            cv.tag_bind(tag, "<Leave>", lambda e: cv.configure(cursor=""))
            pp = t["playoff_pct"]
            vals = [t["record"], f"{t['pct']:.3f}".lstrip("0") if t["pct"] < 1 else "1.000",
                    f"{t['pf']:.2f}".rstrip("0").rstrip("."), f"{t['pa']:.2f}".rstrip("0").rstrip("."),
                    t["streak"], "-" if pp is None else f"{pp * 100:.0f}%"]
            for j, v in enumerate(vals):
                col = "#d1d1d6"
                if j == 4 and v[:1] == "W":
                    col = GREEN
                elif j == 4 and v[:1] == "L":
                    col = RED
                cv.create_text(col_x[j], cy, text=v, anchor="e", fill=col,
                               font=self.font(11, j in (0, 4)))   # record + streak bold
            y += row
            if cut and i + 1 == cut and cut < len(d["standings"]):  # playoff line
                cv.create_line(x0, y, x0 + w, y, fill="#6b5a12", dash=(4, 3), width=max(1, round(self.k)))


# ------------------------------------------------------------- setup ----
def league_url(league_id):
    return ("https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/"
            f"{SEASON}/segments/0/leagues/{league_id}")


def apply_choice(league, team, playoffs=None):
    """Switch the whole app to a league/team and remember it for next launch."""
    global LEAGUE_ID, MY_TEAM_NAME, LEAGUE_URL, PLAYOFFS, CACHE_ON
    LEAGUE_ID, MY_TEAM_NAME = int(league), team
    LEAGUE_URL = league_url(LEAGUE_ID)
    saved = load_state()
    PLAYOFFS = dict(PLAYOFF_DEFAULTS, **(playoffs or saved.get("playoffs") or {}))
    CACHE_ON = bool(saved.get("cache", True))
    save_state(league=LEAGUE_ID, team=MY_TEAM_NAME, playoffs=PLAYOFFS)
    _cache.clear()
    load_card_cache()


def run_setup(parent=None, on_done=None, on_close=None, league=None, team=None):
    """Ask for a league ID, list its teams in a dropdown.
    Standalone (no parent): blocks and returns (league_id, team_name) or None.
    From the overlay (parent given): opens a window and calls on_done(league, team)."""
    result = {}
    win = tk.Toplevel(parent) if parent else tk.Tk()
    win.title("Fantasy Overlay - Setup")
    win._icon = ImageTk.PhotoImage(league_icon(64), master=win)
    win.iconphoto(False, win._icon)
    win.configure(bg=PANEL, padx=24, pady=20)
    win.resizable(False, False)
    win.attributes("-topmost", True)

    style = ttk.Style(win)
    style.theme_use("clam")
    style.configure("TCombobox", fieldbackground=PILL, background=PILL, foreground=WHITE,
                    arrowcolor=WHITE, bordercolor=BORDER)
    style.map("TCombobox", fieldbackground=[("readonly", PILL)], foreground=[("readonly", WHITE)])
    win.option_add("*TCombobox*Listbox.background", PILL)
    win.option_add("*TCombobox*Listbox.foreground", WHITE)
    win.option_add("*TCombobox*Listbox.font", (FONT, 11))

    big = (FONT, 16, "bold")
    lab = (FONT, 10, "bold")
    txt = (FONT, 11)

    tk.Label(win, text="Fantasy Overlay", font=big, fg=WHITE, bg=PANEL).grid(
        row=0, column=0, columnspan=2, sticky="w")
    tk.Label(win, text=f"ESPN fantasy football · {SEASON} season", font=lab, fg=GREY,
             bg=PANEL).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 16))

    tk.Label(win, text="LEAGUE ID", font=lab, fg=GREY, bg=PANEL).grid(row=2, column=0, sticky="w")
    entry = tk.Entry(win, font=txt, bg=PILL, fg=WHITE, insertbackground=WHITE,
                     relief="flat", width=22)
    entry.grid(row=3, column=0, sticky="we", ipady=5)
    load_btn = tk.Button(win, text="Find league", font=lab, bg=GREEN, fg="#000000",
                         activebackground=GREEN, relief="flat", padx=12, cursor="hand2")
    load_btn.grid(row=3, column=1, padx=(8, 0), sticky="ns")
    tk.Label(win, text="The number after leagueId= in your ESPN league's web address",
             font=(FONT, 8), fg=GREY, bg=PANEL).grid(row=4, column=0, columnspan=2,
                                                           sticky="w", pady=(3, 12))

    status = tk.Label(win, text="", font=lab, fg=GREY, bg=PANEL, wraplength=320, justify="left")
    status.grid(row=5, column=0, columnspan=2, sticky="w")

    team_label = tk.Label(win, text="YOUR TEAM", font=lab, fg=GREY, bg=PANEL)
    team_var = tk.StringVar()
    combo = ttk.Combobox(win, textvariable=team_var, state="readonly", font=txt, width=30)
    start_btn = tk.Button(win, text="Start overlay", font=lab, bg=GREEN, fg="#000000",
                          activebackground=GREEN, relief="flat", pady=6, cursor="hand2")

    # playoff format (used for the standings bracket and round names)
    po = dict(PLAYOFF_DEFAULTS, **(load_state().get("playoffs") or {}))
    po_frame = tk.Frame(win, bg=PANEL)
    po_vars = {k: tk.StringVar(value=str(po[k])) for k in ("teams", "start", "champ")}
    for col, (key, label) in enumerate((("teams", "PLAYOFF TEAMS"), ("start", "PLAYOFFS START WK"),
                                        ("champ", "CHAMPIONSHIP WK"))):
        cell = tk.Frame(po_frame, bg=PANEL)
        cell.grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 12, 0))
        tk.Label(cell, text=label, font=(FONT, 8, "bold"), fg=GREY, bg=PANEL).pack(anchor="w")
        if key == "teams":
            w = ttk.Combobox(cell, textvariable=po_vars[key], state="readonly", width=6,
                             values=["2", "4", "6", "8"], font=txt)
        else:
            w = tk.Entry(cell, textvariable=po_vars[key], font=txt, bg=PILL, fg=WHITE,
                         insertbackground=WHITE, relief="flat", width=8)
        w.pack(anchor="w", ipady=3)
    po_note = tk.Label(po_frame, text="", font=(FONT, 8), fg=GREY, bg=PANEL, justify="left")
    po_note.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def po_teams_changed(*_):
        n = int(po_vars["teams"].get() or 4)
        champ = int(po_vars["champ"].get() or 17) if po_vars["champ"].get().isdigit() else 17
        rounds = {2: 1, 4: 2, 6: 3, 8: 3}.get(n, 2)
        po_vars["start"].set(str(champ - rounds + 1))     # 6 teams: top 2 seeds get a bye
        po_note.configure(text="Top 2 seeds get a first-round bye." if n == 6 else "")
    po_vars["teams"].trace_add("write", po_teams_changed)
    po_note.configure(text="Top 2 seeds get a first-round bye." if po["teams"] == 6 else "")

    def find(_=None):
        raw = entry.get().strip()
        # accept a pasted URL too: ...?leagueId=12345&...
        if "leagueId=" in raw:
            raw = raw.split("leagueId=")[1].split("&")[0]
        if not raw.isdigit():
            status.configure(text="Enter the numeric league ID.", fg=RED)
            return
        status.configure(text="Looking up league...", fg=GREY)
        load_btn.configure(state="disabled")

        def work():
            try:
                d = get_json(league_url(raw) + "?view=mTeam&view=mSettings")
                names = sorted((clean_name(t.get("name") or f'{t.get("location", "")} {t.get("nickname", "")}')
                                for t in d.get("teams", [])), key=str.lower)
                league = d.get("settings", {}).get("name", "League")
                win.after(0, loaded, raw, league, names, None)
            except urllib.error.HTTPError as ex:
                msg = ("This league is private. Ask the commissioner to make it viewable "
                       "to the public in League Settings.") if ex.code in (401, 403) else \
                      "League not found. Check the ID and season."
                win.after(0, loaded, raw, None, None, msg)
            except Exception as ex:
                win.after(0, loaded, raw, None, None, f"Couldn't reach ESPN: {ex}")

        threading.Thread(target=work, daemon=True).start()

    def loaded(league_id, league, names, err):
        load_btn.configure(state="normal")
        if err or not names:
            status.configure(text=err or "No teams found in that league.", fg=RED)
            for w in (team_label, combo, po_frame, start_btn):
                w.grid_remove()
            return
        status.configure(text=f"Found {league} · {len(names)} teams", fg=GREEN)
        result["league"] = int(league_id)
        combo.configure(values=names)
        team_var.set(team if team in names and str(league_id) == str(prefill_league) else "")
        team_label.grid(row=6, column=0, columnspan=2, sticky="w", pady=(14, 0))
        combo.grid(row=7, column=0, columnspan=2, sticky="we", ipady=4)
        po_frame.grid(row=8, column=0, columnspan=2, sticky="we", pady=(14, 0))
        start_btn.grid(row=9, column=0, columnspan=2, sticky="we", pady=(16, 0))

    def start():
        if not team_var.get():
            status.configure(text="Pick your team from the list.", fg=RED)
            return
        try:
            playoffs = {k: int(v.get()) for k, v in po_vars.items()}
        except ValueError:
            status.configure(text="Playoff weeks must be numbers.", fg=RED)
            return
        if not (1 <= playoffs["start"] <= playoffs["champ"] <= 18):
            status.configure(text="Check the playoff weeks (start ≤ championship ≤ 18).", fg=RED)
            return
        result["team"] = team_var.get()
        result["playoffs"] = playoffs
        win.destroy()
        if on_done:
            on_done(result["league"], result["team"], result["playoffs"])

    load_btn.configure(command=find)
    entry.bind("<Return>", find)
    start_btn.configure(command=start)
    entry.focus_set()
    win.update_idletasks()
    win.geometry(f"+{(win.winfo_screenwidth() - win.winfo_reqwidth()) // 2}+"
                 f"{(win.winfo_screenheight() - win.winfo_reqheight()) // 3}")
    if on_close:
        win.bind("<Destroy>", lambda e: e.widget is win and on_close())
    prefill_league = league
    if league:
        entry.insert(0, str(league))
        find()
    if parent:
        win.lift()
        win.focus_force()
        return None
    win.mainloop()
    if "team" not in result:
        return None
    return result["league"], result["team"], result["playoffs"]


if __name__ == "__main__":
    saved = load_state()
    choice = (saved["league"], saved["team"], saved.get("playoffs")) \
        if saved.get("league") and saved.get("team") else run_setup()
    if choice:
        apply_choice(*choice)
        Overlay().run()
