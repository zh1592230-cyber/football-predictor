"""Team-name matching must not collapse City/United or reverse a fixture."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from src.data.public_history import lookup_elo
from src.data.results_collector import _record, find_result
from src.utils.team_names import (
    align_fixture_odds,
    canonical_team,
    match_fixture_to_odds,
    teams_match,
)


class TeamNameTests(unittest.TestCase):
    def test_city_and_united_stay_distinct(self) -> None:
        self.assertFalse(teams_match("Manchester City", "Manchester United"))
        self.assertFalse(teams_match("Man City", "Man United"))
        self.assertFalse(teams_match("Manchester City FC", "Manchester United FC"))
        self.assertFalse(teams_match("City", "Manchester City"))
        self.assertFalse(teams_match("United", "Manchester United"))
        self.assertNotEqual(canonical_team("Manchester City"), canonical_team("Manchester United"))

    def test_both_sheffields_and_both_bristols_stay_distinct(self) -> None:
        self.assertFalse(teams_match("Sheffield Wed", "Sheffield United"))
        self.assertFalse(teams_match("Sheffield Wednesday", "Sheffield United"))
        self.assertFalse(teams_match("Sheff Wed", "Sheff Utd"))
        self.assertTrue(teams_match("Sheffield Wed", "Sheffield Weds"))
        self.assertTrue(teams_match("Sheffield Wed", "Sheffield Wednesday"))
        self.assertFalse(teams_match("Bristol Rovers", "Bristol City"))
        self.assertFalse(teams_match("Bristol Rovers FC", "Bristol City"))
        self.assertTrue(teams_match("Bristol Rovers FC", "Bristol Rvs"))
        self.assertTrue(teams_match("Bristol City FC", "Bristol City"))

    def test_existing_aliases_still_match(self) -> None:
        pairs = (
            ("Man United", "Manchester United"),
            ("Man Utd", "Manchester United FC"),
            ("Man City", "Manchester City"),
            ("Manchester City FC", "Man City"),
            ("Wolves", "Wolverhampton Wanderers"),
            ("Spurs", "Tottenham Hotspur"),
            ("Nott'm Forest", "Nottingham Forest"),
            ("Nottingham", "Nott'm Forest"),
            ("Arsenal FC", "Arsenal"),
            ("Olympique Lyon", "Lyon"),
            ("Ath Madrid", "Atletico Madrid"),
            ("PSG", "Paris Saint-Germain"),
        )
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                self.assertTrue(teams_match(left, right))

    def test_substring_is_not_enough(self) -> None:
        self.assertFalse(teams_match("Sheffield", "Sheffield United"))
        self.assertFalse(teams_match("Bristol", "Bristol City"))
        self.assertFalse(teams_match("Madrid", "Atletico Madrid"))
        self.assertFalse(teams_match("Real Madrid", "Atletico Madrid"))

    def test_lookup_elo_uses_the_alias_table(self) -> None:
        table = {
            "Man City": {"rating": 1800.0, "played": 10},
            "Man United": {"rating": 1600.0, "played": 10},
            "Sheffield United": {"rating": 1500.0, "played": 8},
            "Sheffield Weds": {"rating": 1400.0, "played": 8},
            "Bristol City": {"rating": 1450.0, "played": 8},
            "Bristol Rvs": {"rating": 1300.0, "played": 8},
        }
        self.assertEqual(lookup_elo("Manchester United FC", table), 1600.0)
        self.assertEqual(lookup_elo("Manchester City", table), 1800.0)
        self.assertEqual(lookup_elo("Sheffield Wed", table), 1400.0)
        self.assertEqual(lookup_elo("Bristol Rovers FC", table), 1300.0)
        self.assertIsNone(lookup_elo("Sheffield", table))
        self.assertIsNone(lookup_elo("Bristol", table))

    def test_find_result_does_not_return_man_city_for_man_united(self) -> None:
        city = _record(
            home="Man City",
            away="Leeds United",
            home_goals=2,
            away_goals=0,
            status="FINISHED",
            source="override",
        )
        united = _record(
            home="Man United",
            away="Leeds United",
            home_goals=1,
            away_goals=1,
            status="FINISHED",
            source="override",
        )
        self.assertIsNone(find_result("Man United vs Leeds United", [city]))
        found = find_result("Man United vs Leeds United", [city, united])
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["score"], "1-1")
        self.assertEqual(found["home"], "Man United")

    def test_swapped_home_and_away_are_not_used(self) -> None:
        odds = [
            {
                "home_team": "Everton",
                "away_team": "Fulham",
                "implied_probs": {"home": 0.48, "draw": 0.27, "away": 0.25},
            }
        ]
        matched, reason = align_fixture_odds("Fulham", "Everton", odds)
        self.assertIsNone(matched)
        self.assertEqual(reason, "home_away_swapped")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            returned = match_fixture_to_odds("Fulham", "Everton", odds)
        self.assertIsNone(returned)
        self.assertIn("home_away_swapped", buffer.getvalue())
        oriented = {
            "home_team": "Fulham",
            "away_team": "Everton",
            "implied_probs": {"home": 0.41, "draw": 0.28, "away": 0.31},
        }
        matched, reason = align_fixture_odds("Fulham", "Everton", [odds[0], oriented])
        self.assertEqual(reason, None)
        self.assertEqual(matched["home_team"], "Fulham")
        self.assertAlmostEqual(matched["implied_probs"]["home"], 0.41)


if __name__ == "__main__":
    unittest.main()
