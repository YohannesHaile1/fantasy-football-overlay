"""Tests for the overlay's pure logic (no window, no network).

Run from the project folder:  python -m unittest discover tests
"""
import importlib.util
import os
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "fantasy_overlay_setup_test.pyw")

_spec = importlib.util.spec_from_loader(
    "overlay", importlib.machinery.SourceFileLoader("overlay", APP))
fo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fo)

QB, RB, WR, TE, FLEX, BENCH, IR = 0, 2, 4, 6, 23, 20, 21


def player(pid, slot, pregame=10.0, points=0.0, state="pre", injury=None, elig=None):
    return {"id": pid, "short": f"P{pid}", "slot": slot, "pregame": pregame,
            "points": points, "state": state, "injury": injury,
            "elig": elig if elig is not None else [slot]}


class LineupIssues(unittest.TestCase):
    def test_no_issues_for_healthy_lineup(self):
        s = [player(1, RB, 15), player(2, WR, 12)]
        b = [player(3, BENCH, 5, elig=[RB, FLEX])]
        self.assertEqual(fo.lineup_issues(s, b), {})

    def test_bye_and_out_are_red_with_replacement(self):
        s = [player(1, RB, 15, state="bye"), player(2, WR, 12, injury="OUT")]
        b = [player(3, BENCH, 8, elig=[RB, FLEX]), player(4, BENCH, 7, elig=[WR, FLEX])]
        notes = fo.lineup_issues(s, b)
        self.assertEqual(notes[1], ("BYE WEEK · ↑ P3 8.0", fo.RED))
        self.assertEqual(notes[2], ("OUT · ↑ P4 7.0", fo.RED))

    def test_doubtful_is_gold(self):
        s = [player(1, RB, 15, injury="DOUBTFUL")]
        self.assertEqual(fo.lineup_issues(s, []), {1: ("DOUBTFUL", fo.GOLD)})

    def test_better_bench_needs_margin(self):
        s = [player(1, WR, 10)]
        close = [player(2, BENCH, 10.5, elig=[WR])]            # within SWAP_MARGIN
        self.assertEqual(fo.lineup_issues(s, close), {})
        better = [player(2, BENCH, 14, elig=[WR])]
        self.assertEqual(fo.lineup_issues(s, better), {1: ("↑ P2 14.0", fo.GOLD)})

    def test_started_games_and_ineligible_bench_are_ignored(self):
        s = [player(1, WR, 5, state="in"), player(2, QB, 5)]
        b = [player(3, BENCH, 20, elig=[WR]),                  # WR starter already playing
             player(4, BENCH, 20, elig=[RB]),                  # can't play QB
             player(5, BENCH, 20, elig=[QB], injury="OUT"),    # hurt
             player(6, IR, 20, elig=[QB])]                     # on IR, not bench
        self.assertEqual(fo.lineup_issues(s, b), {})

    def test_each_bench_player_suggested_once(self):
        s = [player(1, WR, 5), player(2, FLEX, 4)]
        b = [player(3, BENCH, 15, elig=[WR, FLEX])]
        notes = fo.lineup_issues(s, b)
        self.assertEqual(len(notes), 1)
        self.assertIn(2, notes)                # biggest gain wins: replaces the 4.0, not the 5.0


class BestLineup(unittest.TestCase):
    def test_bench_player_moves_in(self):
        s = [player(1, RB, points=4), player(2, FLEX, points=10, elig=[RB, WR, FLEX])]
        b = [player(3, BENCH, points=20, elig=[RB, FLEX])]
        self.assertEqual(fo.best_lineup(s, b), 30.0)

    def test_flex_assignment_is_optimal(self):
        # putting the top scorer (20) in FLEX first would leave 15 at RB (35);
        # the best is 20 at RB and the WR-eligible 18 at FLEX (38)
        s = [player(1, RB, points=0), player(2, FLEX, points=0, elig=[RB, WR, FLEX])]
        b = [player(3, BENCH, points=20, elig=[RB, FLEX]),
             player(4, BENCH, points=18, elig=[WR, FLEX]),
             player(5, BENCH, points=15, elig=[RB, FLEX])]
        self.assertEqual(fo.best_lineup(s, b), 38.0)

    def test_ir_is_excluded(self):
        s = [player(1, QB, points=5)]
        b = [player(2, IR, points=40, elig=[QB])]
        self.assertEqual(fo.best_lineup(s, b), 5.0)


class Touchdowns(unittest.TestCase):
    def test_counts_all_td_kinds(self):
        self.assertEqual(fo.touchdowns({"4": 2, "25": 1, "43": 1.0, "101": 0, "102": 1}), 5)
        self.assertEqual(fo.touchdowns({"3": 300}), 0)


class RefreshDelay(unittest.TestCase):
    NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)

    def game(self, state, minutes=0):
        return {"state": state,
                "date": (self.NOW + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%MZ")}

    def test_fast_before_first_scoreboard(self):
        self.assertEqual(fo.refresh_delay(self.NOW, []), fo.REFRESH_SECONDS)

    def test_fast_when_live(self):
        g = [self.game("post"), self.game("in")]
        self.assertEqual(fo.refresh_delay(self.NOW, g), fo.REFRESH_SECONDS)

    def test_fast_when_kickoff_soon(self):
        g = [self.game("pre", fo.SOON_MINUTES - 5)]
        self.assertEqual(fo.refresh_delay(self.NOW, g), fo.REFRESH_SECONDS)

    def test_slow_when_idle(self):
        g = [self.game("post"), self.game("pre", 600)]
        self.assertEqual(fo.refresh_delay(self.NOW, g), fo.IDLE_REFRESH_SECONDS)


class SmallHelpers(unittest.TestCase):
    def test_points_color(self):
        self.assertEqual(fo.points_color({"points": 2, "pregame": 15}), fo.WHITE)   # never red
        self.assertEqual(fo.points_color({"points": 17, "pregame": 15}), fo.WHITE)  # +13%
        self.assertEqual(fo.points_color({"points": 18, "pregame": 15}), fo.GREEN)  # +20%
        self.assertEqual(fo.points_color({"points": 5, "pregame": 0}), fo.WHITE)

    def test_wl_record(self):
        self.assertEqual(fo.wl_record(11, 4), "11-4")
        self.assertEqual(fo.wl_record(11, 4, 1), "11-4-1")

    def test_ordinal(self):
        self.assertEqual([fo.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"])

    def test_team_text_color_is_readable(self):
        def lum(h):
            r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        for team in ({"color": "002244", "alternateColor": "69be28"},   # navy + green
                     {"color": "000000", "alternateColor": "ffffff"},   # black + white
                     {"color": "a71930"}, {}):
            c = fo.team_text_color(team)
            self.assertRegex(c, r"^#[0-9a-f]{6}$")
            self.assertGreaterEqual(lum(c), 100, team)

    def test_award_cartoon_sizes(self):
        for name in ("Super Bowl Champion", "AP MVP", "Pro Bowl"):
            img = fo.award_cartoon(name, 48)
            self.assertEqual(img.size, (48, 48))
            self.assertIsNotNone(img.getbbox())                 # something was drawn


if __name__ == "__main__":
    unittest.main()
