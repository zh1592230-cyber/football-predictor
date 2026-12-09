"""Opt-in scoreline metrics, totals calibration, and Jingcai 比分 parsing."""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

import unittest

from src.backtest.scoreline import (
    ScorelineBatch,
    empirical_forecast,
    select_configuration,
    top_score_keys,
)
from src.backtest.scoreline_study import _closing_row, _top_parts
from src.backtest.walkforward import walk_forward
from src.data.public_sporttery import CALCULATOR_URL, map_calculator
from src.predict import (
    blend_matrix_with_correct_score,
    calibrate_lambdas_to_over,
    devig_correct_score,
    load_settings,
    matrix_over_probability,
    parse_correct_score_prices,
    predict,
    score_matrix,
)
from src.runtime_config import PRODUCTION_SETTINGS_PATH, RELEASE_VERSION

ROOT = Path(__file__).resolve().parents[1]


class ProductionDefaultTests(unittest.TestCase):
    def test_shipped_default_is_unchanged(self) -> None:
        self.assertEqual(RELEASE_VERSION, "0.9.8")
        self.assertTrue(str(PRODUCTION_SETTINGS_PATH).endswith("MODEL_settings_v0.9.8.json"))
        settings = json.loads(PRODUCTION_SETTINGS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(settings["version"], "0.9.8")
        self.assertAlmostEqual(settings["draw_protect"], 1.3)
        self.assertAlmostEqual(settings["base_rho"], -0.105)
        self.assertAlmostEqual(settings["totals_blend_weight"], 0.27)
        self.assertNotIn("calibrate_lambda_to_totals", settings)
        self.assertNotIn("score_matrix_without_draw_inflation", settings)

    def test_default_predict_matches_the_recorded_champions_league_row(self) -> None:
        result = predict(
            1.504,
            1.274,
            context="欧冠",
            market_probs={"home": 0.3538, "draw": 0.2437, "away": 0.4025},
            elo_home=1550.187,
            elo_away=1549.996,
            market_totals={"over_2.5": 0.6763},
        )
        self.assertEqual(result["outcomes"], {"home": 0.3798, "draw": 0.3135, "away": 0.3068})
        self.assertEqual(result["top_scores"][0], ("1-1", 0.149))
        self.assertEqual(result["totals"]["over_2_5"], 0.5304)
        self.assertEqual(result["version"], "0.9.8")


class ScoreMatrixExperimentTests(unittest.TestCase):
    def test_lambda_calibration_moves_over_under_toward_the_market(self) -> None:
        settings = dict(load_settings())
        settings["score_matrix_without_draw_inflation"] = True
        settings["calibrate_lambda_to_totals"] = True
        settings["lambda_totals_weight"] = 1.0
        settings["base_rho"] = 0.0
        settings["totals_blend_weight"] = 0.0
        settings["common_score_strength"] = 0.0
        result = predict(
            1.1,
            0.9,
            context="PL",
            market_totals={"over_2.5": 0.75},
            settings_override=settings,
        )
        self.assertAlmostEqual(result["totals"]["over_2_5"], 0.75, delta=0.02)
        untouched = calibrate_lambdas_to_over(1.1, 0.9, 0.0, 0.75, weight=0.0)
        self.assertEqual(untouched, (1.1, 0.9))

    def test_clean_matrix_drops_draw_mass_and_can_keep_the_1x2(self) -> None:
        kwargs = dict(
            context="欧冠",
            market_probs={"home": 0.3538, "draw": 0.2437, "away": 0.4025},
            elo_home=1550.187,
            elo_away=1549.996,
            market_totals={"over_2.5": 0.6763},
        )
        baseline = predict(1.504, 1.274, return_intermediate=True, **kwargs)
        settings = dict(load_settings())
        settings["score_matrix_without_draw_inflation"] = True
        settings["keep_stacked_1x2"] = True
        alternative = predict(1.504, 1.274, settings_override=settings, return_intermediate=True, **kwargs)
        self.assertEqual(alternative["outcomes"], baseline["outcomes"])

        def _cell(result: dict, label: str) -> float:
            return float(result["intermediate"]["matrix"][label])

        self.assertLess(_cell(alternative, "1-1"), _cell(baseline, "1-1"))
        self.assertLess(_cell(alternative, "0-0"), _cell(baseline, "0-0"))

    def test_correct_score_blend_is_off_unless_asked(self) -> None:
        matrix = score_matrix(1.4, 1.1, 0.0)
        book = {"scores": {"1-0": 2.0, "0-0": 2.0}, "other": {}}
        self.assertEqual(blend_matrix_with_correct_score(matrix, book, 0.0), matrix)
        blended = blend_matrix_with_correct_score(matrix, book, 1.0)
        self.assertAlmostEqual(blended[(1, 0)] + blended[(0, 0)], 1.0, places=6)
        self.assertGreater(blended[(1, 0)], matrix[(1, 0)])
        devigged = devig_correct_score(book)
        self.assertIsNotNone(devigged)
        assert devigged is not None
        self.assertAlmostEqual(devigged["cells"][(1, 0)], 0.5, places=6)
        self.assertIsNone(parse_correct_score_prices({}))
        self.assertIsNone(parse_correct_score_prices(None))


class JingcaiCorrectScoreTests(unittest.TestCase):
    def test_calculator_url_requests_the_correct_score_pool(self) -> None:
        self.assertIn("crs", CALCULATOR_URL)
        self.assertIn("hhad,had,ttg", CALCULATOR_URL)

    def test_missing_crs_stays_optional(self) -> None:
        payload = json.loads((ROOT / "tests" / "fixtures" / "public" / "sporttery_calculator.json").read_text(encoding="utf-8"))
        _, odds = map_calculator(payload, "2026-06-19")
        usa = next(row for row in odds["matches"] if row["home_team"] == "美国")
        self.assertIsNone(usa["correct_score"])
        self.assertIsNone(usa["sp"]["crs"])
        self.assertAlmostEqual(usa["avg_odds"]["home"], 1.44)
        self.assertIsNotNone(usa["totals"]["over_implied"])

    def test_crs_prices_are_parsed_when_present(self) -> None:
        parsed = parse_correct_score_prices(
            {"s01s00": "6.50", "s00s00": "8.00", "s-1sh": "40", "s-1sd": "80", "s-1sa": "50", "goalLine": ""}
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertAlmostEqual(parsed["scores"]["1-0"], 6.5)
        self.assertAlmostEqual(parsed["scores"]["0-0"], 8.0)
        self.assertAlmostEqual(parsed["other"]["home"], 40.0)
        self.assertNotIn("goalLine", parsed["scores"])


class ScorelineMetricTests(unittest.TestCase):
    def test_top_keys_and_empirical_frequencies(self) -> None:
        matrix = {(1, 1): 0.4, (1, 0): 0.3, (0, 0): 0.3}
        self.assertEqual(top_score_keys(matrix, 1), [(1, 1)])
        rows = [{"home_goals": 1, "away_goals": 1}] * 5 + [{"home_goals": 2, "away_goals": 1}] * 3
        forecast = empirical_forecast(rows)
        self.assertIsNotNone(forecast)
        assert forecast is not None
        self.assertEqual(forecast["top"][0], (1, 1))
        self.assertGreater(forecast["probs"][(1, 1)], forecast["other"])
        batch = ScorelineBatch(("naive", "market"))
        batch.add_naive(forecast, 1, 1)
        batch.add_market({"home": 0.5, "draw": 0.3, "away": 0.2}, 0.6, 1, 1)
        summary = batch.summary()
        self.assertEqual(summary["naive"]["top1"], 1.0)
        self.assertEqual(summary["naive"]["scoreline_n"], 1)
        self.assertIsNone(summary["market"]["top1"])
        self.assertEqual(summary["market"]["n"], 1)
        self.assertIsNotNone(summary["market"]["ou25_brier"])

    def test_selection_rejects_a_worse_1x2(self) -> None:
        metrics = {
            "v098": {"brier": 0.5, "log_loss": 1.0, "rps": 0.2, "scoreline_log_loss": 3.0, "ou25_brier": 0.25},
            "worse_1x2": {"brier": 0.6, "log_loss": 0.9, "rps": 0.2, "scoreline_log_loss": 2.0, "ou25_brier": 0.2},
            "hybrid_dc": {"brier": 0.5, "log_loss": 1.0, "rps": 0.2, "scoreline_log_loss": 2.5, "ou25_brier": 0.22},
            "market": {"brier": 0.4, "log_loss": 0.8, "rps": 0.1, "scoreline_log_loss": None, "ou25_brier": 0.2},
        }
        self.assertEqual(select_configuration(metrics), "hybrid_dc")

    def test_walk_forward_scoreline_does_not_use_the_future(self) -> None:
        teams = ["A", "B", "C", "D"]
        rng = random.Random(5)
        rows = []
        start = date(2023, 1, 1)
        for index in range(140):
            home, away = rng.sample(teams, 2)
            rows.append(
                {
                    "date": (start + timedelta(days=index)).isoformat(),
                    "league": "PL",
                    "home": home,
                    "away": away,
                    "home_goals": 1 if index % 3 else 2,
                    "away_goals": 0 if index % 2 else 1,
                    "closing_odds": {"home": 2.1, "draw": 3.4, "away": 3.6},
                    "closing_totals_odds": {"over": 1.9, "under": 1.9},
                }
            )
        kwargs = {
            "step_days": 25,
            "min_train": 60,
            "val_days": 20,
            "xi": 0.0,
            "select_xi": False,
            "max_iter": 8,
        }
        early = walk_forward(rows[:100], **kwargs)
        full = walk_forward(rows, **kwargs)
        self.assertIn("v098", early["metrics"]["scoreline"])
        self.assertGreater(early["metrics"]["scoreline"]["v098"]["scoreline_n"], 0)
        self.assertIsNone(early["metrics"]["scoreline"]["market"]["scoreline_log_loss"])
        self.assertIsNotNone(early["metrics"]["scoreline"]["market"]["brier"])
        early_map = {(item["date"], item["home"], item["away"]): item for item in early["predictions"]}
        compared = 0
        for item in full["predictions"]:
            key = (item["date"], item["home"], item["away"])
            if key not in early_map:
                continue
            compared += 1
            self.assertEqual(item["v098"], early_map[key]["v098"])
            self.assertEqual(item["dc"], early_map[key]["dc"])
            self.assertLess(item["train_end"], item["date"])
        self.assertGreater(compared, 0)
        over = matrix_over_probability(score_matrix(1.2, 1.0, -0.105))
        self.assertGreater(over, 0.0)
        self.assertLess(over, 1.0)


class ForwardJoinTests(unittest.TestCase):
    def test_top_parts_accept_pairs_and_score_objects(self) -> None:
        self.assertEqual(_top_parts(["1-1", 0.149]), ("1-1", 0.149))
        self.assertEqual(_top_parts({"score": "2-1", "probability": 0.12}), ("2-1", 0.12))
        self.assertEqual(_top_parts({"score": "0-0"}), ("0-0", None))

    def test_closing_join_crosses_a_month_boundary(self) -> None:
        history = [
            {
                "date": "2026-02-28",
                "home": "Arsenal",
                "away": "Chelsea",
                "closing_totals_odds": {"over": 1.8, "under": 2.0},
            },
            {
                "date": "2026-03-04",
                "home": "Arsenal",
                "away": "Chelsea",
                "closing_totals_odds": {"over": 2.4, "under": 1.55},
            },
        ]
        joined = _closing_row(
            {"match": "Arsenal vs Chelsea", "utcDate": "2026-03-01T15:00:00Z"},
            history,
        )
        self.assertIsNotNone(joined)
        assert joined is not None
        self.assertEqual(joined["date"], "2026-02-28")
        self.assertIsNone(
            _closing_row(
                {"match": "Arsenal vs Chelsea", "utcDate": "2026-03-08T15:00:00Z"},
                history,
            )
        )


if __name__ == "__main__":
    unittest.main()
