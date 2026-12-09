"""Team-name matching must not collapse City/United or reverse a fixture."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from pathlib import Path

from src.data.public_history import lookup_elo
from src.data.results_collector import _record, find_result
from src.utils.team_names import (
    CN_TEAM_NAMES,
    align_fixture_odds,
    canonical_team,
    match_fixture_to_odds,
    teams_match,
)

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "public"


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
            ("Coventry City", "考文垂"),
            ("Hull City", "赫尔城"),
            ("Ipswich Town", "伊普斯维奇"),
            ("Leeds United", "利兹联"),
            ("Derby County", "德比郡"),
            ("Bolton Wanderers", "博尔顿"),
            ("Fagiano Okayama", "冈山绿雉"),
            ("Hiroshima Sanfrecce FC", "广岛三箭"),
            ("Fagiano Okayama", "Okayama"),
            ("Hiroshima Sanfrecce FC", "Sanfrecce Hiroshima"),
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

    def _rating_table(self, names: list[str]) -> dict:
        return {name: {"rating": 1000.0 + index, "played": 5} for index, name in enumerate(names)}

    def _covered(self, names: list[str]) -> list[str]:
        table = self._rating_table(names)
        covered: list[str] = []
        for name in names:
            matched = False
            for zh, csv_name in CN_TEAM_NAMES.items():
                if not teams_match(csv_name, name):
                    continue
                self.assertEqual(lookup_elo(zh, table), table[name]["rating"], msg=f"{zh} -> {name}")
                matched = True
                break
            if matched:
                covered.append(name)
        return covered

    def test_chinese_aliases_cover_recorded_league_names(self) -> None:
        main = [
            line.strip()
            for line in (FIXTURES / "main_teams_2627.txt").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        japan = [
            line.strip()
            for line in (FIXTURES / "j1_teams.txt").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(main), 156)
        self.assertEqual(len(japan), 20)
        self.assertEqual(self._covered(main), main)
        self.assertEqual(self._covered(japan), japan)

    def test_colliding_clubs_stay_distinct_in_chinese_and_english(self) -> None:
        names = [
            "Man City",
            "Man United",
            "Sheffield United",
            "Sheffield Wednesday",
            "Bristol City",
            "Bristol Rovers",
            "Paris FC",
            "Paris SG",
            "Yokohama FC",
            "Yokohama F. Marinos",
            "Cerezo Osaka",
            "Gamba Osaka",
            "Real Madrid",
            "Sociedad",
            "Sp Lisbon",
            "Sp Braga",
            "Shanghai Port",
            "Shanghai Shenhua",
            "Qingdao Hainiu",
            "Qingdao West Coast",
            "Excelsior",
            "Sparta Rotterdam",
            "Jeonbuk Hyundai Motors",
            "Ulsan Hyundai",
            "Jeju United",
            "Incheon United",
        ]
        table = self._rating_table(names)
        pairs = (
            ("曼城", "曼联"),
            ("曼彻斯特城", "曼彻斯特联"),
            ("谢菲尔德联", "谢周三"),
            ("谢联", "谢菲尔德星期三"),
            ("布里斯托尔城", "布里斯托尔流浪"),
            ("布里斯托城", "布里斯托流浪"),
            ("巴黎FC", "巴黎圣日耳曼"),
            ("巴黎FC", "大巴黎"),
            ("横滨FC", "横滨水手"),
            ("大阪樱花", "大阪钢巴"),
            ("皇马", "皇家社会"),
            ("葡萄牙体育", "葡萄牙布拉加"),
            ("上海海港", "上海申花"),
            ("青岛海牛", "青岛西海岸"),
            ("鹿特丹精英", "鹿特丹斯巴达"),
            ("全北现代", "蔚山现代"),
            ("济州联", "仁川联"),
        )
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                self.assertFalse(teams_match(left, right))
                self.assertNotEqual(lookup_elo(left, table), lookup_elo(right, table))
                self.assertIsNotNone(lookup_elo(left, table))
                self.assertIsNotNone(lookup_elo(right, table))
        for bare in ("城", "联", "谢菲尔德", "布里斯托尔", "巴黎", "横滨", "大阪", "米兰", "皇家", "青岛", "上海", "东京"):
            with self.subTest(bare=bare):
                self.assertIsNone(lookup_elo(bare, table))
                self.assertNotIn(bare, CN_TEAM_NAMES)
        self.assertFalse(teams_match("Paris FC", "Paris Saint-Germain"))
        self.assertFalse(teams_match("Yokohama FC", "Yokohama F. Marinos"))
        self.assertFalse(teams_match("Sporting Braga", "Sporting"))
        self.assertTrue(teams_match("谢周三", "Sheffield Weds"))
        self.assertTrue(teams_match("布里斯托尔流浪", "Bristol Rvs"))

    def test_snapshot_spellings_match_loaded_csv_names_only(self) -> None:
        table = {
            "Palmeiras": {"rating": 1600.0, "played": 10},
            "Toluca": {"rating": 1550.0, "played": 8},
            "Southampton": {"rating": 1490.0, "played": 12},
            "Burnley": {"rating": 1510.0, "played": 12},
            "Lens": {"rating": 1540.0, "played": 11},
            "LASK": {"rating": 1400.0, "played": 9},
            "Fenerbahce": {"rating": 1700.0, "played": 9},
            "Bodo/Glimt": {"rating": 1650.0, "played": 9},
        }
        self.assertTrue(teams_match("南安普敦", "Southampton"))
        self.assertTrue(teams_match("南安普敦", "南安普顿"))
        self.assertTrue(teams_match("帕梅拉斯", "帕尔梅拉斯"))
        self.assertTrue(teams_match("帕梅拉斯", "Palmeiras"))
        self.assertTrue(teams_match("托卢卡", "Toluca"))
        self.assertEqual(lookup_elo("帕梅拉斯", table), 1600.0)
        self.assertEqual(lookup_elo("帕尔梅拉斯", table), 1600.0)
        self.assertEqual(lookup_elo("托卢卡", table), 1550.0)
        self.assertEqual(lookup_elo("南安普敦", table), 1490.0)
        self.assertEqual(lookup_elo("南安普顿", table), 1490.0)
        self.assertEqual(lookup_elo("朗斯", table), 1540.0)
        self.assertEqual(CN_TEAM_NAMES["LASK林茨"], "LASK")
        self.assertEqual(CN_TEAM_NAMES["费内巴切"], "Fenerbahce")
        self.assertEqual(CN_TEAM_NAMES["博德闪耀"], "Bodo/Glimt")
        self.assertEqual(lookup_elo("LASK林茨", table), 1400.0)
        self.assertEqual(lookup_elo("费内巴切", table), 1700.0)
        self.assertEqual(lookup_elo("博德闪耀", table), 1650.0)
        self.assertTrue(teams_match("LASK林茨", "LASK"))
        self.assertTrue(teams_match("费内巴切", "Fenerbahçe"))
        self.assertTrue(teams_match("博德闪耀", "Bodø/Glimt"))
        self.assertTrue(teams_match("博德闪耀", "Bodo Glimt"))
        self.assertFalse(teams_match("LASK林茨", "费内巴切"))
        self.assertFalse(teams_match("安德莱", "圣吉联合"))
        self.assertFalse(teams_match("格风暴", "LASK林茨"))
        self.assertFalse(teams_match("比亚韦", "博德闪耀"))
        self.assertTrue(teams_match("贝西克塔", "Besiktas"))
        self.assertTrue(teams_match("圣吉尔联合", "St. Gilloise"))
        self.assertTrue(teams_match("格拉茨风暴", "Sturm Graz"))
        self.assertTrue(teams_match("比亚韦斯托克", "Jagiellonia"))


if __name__ == "__main__":
    unittest.main()
