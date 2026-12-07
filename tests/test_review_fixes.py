"""Elo skip, one injury adjustment, fixture cap, and backtest proper scores."""

from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.backtest.metrics import calculate_metrics, coerce_1x2
from src.backtest.runner import iso_week_id, run_backtest_for_date, update_weekly_summary
from src.backtest.settle import score_probabilities
from src.pipeline import estimate_lambda, resolve_max_fixtures, run_pipeline
from src.predict import load_settings, predict


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "backtest" / "sample_day.json"


def _independent_scores(probabilities: dict[str, float], actual: str) -> dict[str, float]:
    order = ("home", "draw", "away")
    brier = sum((probabilities[name] - (1.0 if name == actual else 0.0)) ** 2 for name in order)
    log_loss = -math.log(probabilities[actual])
    rank = {"home": 0, "draw": 1, "away": 2}[actual]
    cumulative = 0.0
    rps = 0.0
    for index, outcome in enumerate(order[:-1]):
        cumulative += probabilities[outcome]
        observed = 1.0 if rank <= index else 0.0
        rps += (cumulative - observed) ** 2
    return {"brier": brier, "log_loss": log_loss, "rps": rps / 2.0}


class EloAndInjuryTests(unittest.TestCase):
    def test_missing_elo_skips_the_blend(self) -> None:
        settings = load_settings()
        skipped = predict(1.8, 1.1, context="PL", settings_override=settings)
        one_side = predict(1.8, 1.1, context="PL", elo_home=1900, settings_override=settings)
        both_default = predict(
            1.8, 1.1, context="PL", elo_home=1500, elo_away=1500, settings_override=settings
        )
        self.assertEqual(skipped["elo_blend"], "skipped")
        self.assertEqual(one_side["elo_blend"], "skipped")
        self.assertEqual(one_side["outcomes"], skipped["outcomes"])
        self.assertEqual(both_default["elo_blend"], "applied")
        self.assertNotEqual(both_default["outcomes"], skipped["outcomes"])

    def test_weakened_does_not_scale_both_sides_again(self) -> None:
        settings = load_settings()
        self.assertEqual(settings["stakes_multipliers"]["weakened"], {"home": 0.92, "away": 0.92})
        normal = predict(1.6, 1.1, context="PL", stakes="normal", settings_override=settings)
        weakened = predict(1.6, 1.1, context="PL", stakes="weakened", settings_override=settings)
        boosted = predict(1.6, 1.1, context="PL", stakes="must_win", settings_override=settings)
        self.assertEqual(weakened["lambda"], normal["lambda"])
        self.assertGreater(boosted["lambda"]["home"], normal["lambda"]["home"])

    def test_injury_adjustment_is_side_specific(self) -> None:
        prices = {"home": 0.4, "draw": 0.3, "away": 0.3}
        base_home, base_away = estimate_lambda(prices)
        home_only = {
            "status": "override",
            "home": {"out": ["a"], "key_absences": ["k1", "k2"]},
            "away": {"out": [], "key_absences": []},
        }
        away_only = {
            "status": "partial",
            "home": {"out": [], "key_absences": []},
            "away": {"out": ["b", "c"], "key_absences": ["k"]},
        }
        home_lambda, away_lambda = estimate_lambda(prices, injury_data=home_only)
        self.assertLess(home_lambda, base_home)
        self.assertEqual(away_lambda, base_away)
        home_lambda, away_lambda = estimate_lambda(prices, injury_data=away_only)
        self.assertEqual(home_lambda, base_home)
        self.assertLess(away_lambda, base_away)
        scored = predict(home_lambda, away_lambda, stakes="weakened", settings_override=load_settings())
        self.assertEqual(scored["lambda"]["home"], home_lambda)
        self.assertEqual(scored["lambda"]["away"], away_lambda)


class FixtureCapTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._previous = os.environ.get("FOOTBALL_DATA_ROOT")
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.root)

    def tearDown(self) -> None:
        if self._previous is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous
        self._tmp.cleanup()

    def _write_slate(self, count: int, *, odds_for: set[int] | None = None, swap: set[int] | None = None) -> str:
        day = "2026-12-11"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        matches = []
        odds = []
        covered = odds_for if odds_for is not None else set(range(count))
        swapped = swap or set()
        for index in range(count):
            home = f"Home {index:02d}"
            away = f"Away {index:02d}"
            matches.append(
                {
                    "id": index + 1,
                    "utcDate": "2026-12-11T15:00:00Z",
                    "status": "TIMED",
                    "competition": {"code": "PL"},
                    "homeTeam": {"id": 1000 + index, "name": home, "shortName": home},
                    "awayTeam": {"id": 2000 + index, "name": away, "shortName": away},
                }
            )
            if index not in covered and index not in swapped:
                continue
            odds_home, odds_away = (away, home) if index in swapped else (home, away)
            odds.append(
                {
                    "home_team": odds_home,
                    "away_team": odds_away,
                    "implied_probs": {"home": 0.45, "draw": 0.28, "away": 0.27},
                    "avg_odds": {"home": 2.1, "draw": 3.4, "away": 3.5},
                }
            )
        (raw / "fixtures.json").write_text(
            json.dumps({"target_date": day, "count": count, "matches": matches}),
            encoding="utf-8",
        )
        (raw / "odds.json").write_text(json.dumps({"matches": odds}), encoding="utf-8")
        return day

    def test_scheduled_fixtures_are_not_capped_at_15(self) -> None:
        self.assertIsNone(resolve_max_fixtures(None))
        day = self._write_slate(16)
        report = run_pipeline(day, save_report=False, offline=True)
        self.assertIsNone(report["max_fixtures"])
        self.assertEqual(report["predictions_count"], 16)
        self.assertEqual(report["skipped_fixtures"], [])

    def test_cap_and_missing_odds_are_recorded(self) -> None:
        day = self._write_slate(4, odds_for={0, 2, 3})
        report = run_pipeline(day, save_report=True, offline=True, max_fixtures=2)
        self.assertEqual(report["max_fixtures"], 2)
        self.assertEqual(report["predictions_count"], 1)
        reasons = {item["match"]: item["reason"] for item in report["skipped_fixtures"]}
        self.assertEqual(reasons["Home 01 vs Away 01"], "no_odds")
        self.assertEqual(reasons["Home 02 vs Away 02"], "fixture_cap")
        self.assertEqual(reasons["Home 03 vs Away 03"], "fixture_cap")
        markdown = (self.root / "reports" / f"report_{day}.md").read_text(encoding="utf-8")
        self.assertIn("no_odds", markdown)
        self.assertIn("fixture_cap", markdown)
        self.assertNotIn("投注", markdown)

    def test_swapped_odds_are_skipped(self) -> None:
        day = self._write_slate(1, odds_for=set(), swap={0})
        report = run_pipeline(day, save_report=False, offline=True)
        self.assertEqual(report["predictions_count"], 0)
        self.assertEqual(report["skipped_fixtures"][0]["reason"], "home_away_swapped")
        self.assertEqual(report["skipped_fixtures"][0]["match"], "Home 00 vs Away 00")


class BacktestScoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._previous = os.environ.get("FOOTBALL_DATA_ROOT")
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.root)
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        day = payload["date"]
        report_dir = self.root / "reports"
        report_dir.mkdir(parents=True)
        results_dir = self.root / "results"
        results_dir.mkdir(parents=True)
        report = {
            "date": day,
            "model_version": payload["model_version"],
            "predictions": payload["predictions"],
        }
        (report_dir / f"report_{day}.json").write_text(json.dumps(report), encoding="utf-8")
        (results_dir / f"{day}.json").write_text(
            json.dumps({"date": day, "matches": payload["results"]}),
            encoding="utf-8",
        )
        self.day = day
        self.payload = payload

    def tearDown(self) -> None:
        if self._previous is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous
        self._tmp.cleanup()

    def test_fixture_scores_model_and_devigged_market(self) -> None:
        summary = run_backtest_for_date(self.day)
        self.assertEqual(summary["evaluated"], 3)
        self.assertEqual(summary["model_version"], "0.9.8")
        by_match = {item["match"]: item for item in summary["evaluations"]}
        self.assertNotIn("hit_1x2", by_match["Leeds vs Sunderland"])
        self.assertEqual(by_match["Leeds vs Sunderland"]["status"], "not_final")
        self.assertEqual(by_match["Burnley vs Millwall"]["result_status"], "CANCELLED")
        self.assertEqual(by_match["Leeds vs Sunderland"]["model_version"], "0.9.8")

        arsenal_market = coerce_1x2(self.payload["predictions"][0]["market_probs"])
        fulham_market = coerce_1x2(self.payload["predictions"][1]["odds"])
        assert arsenal_market is not None and fulham_market is not None
        self.assertAlmostEqual(sum(arsenal_market.values()), 1.0)
        self.assertAlmostEqual(arsenal_market["home"], 0.5 / 1.05)
        expected = {
            "Arsenal vs Liverpool": ("home", self.payload["predictions"][0]["prediction"]["outcomes"], arsenal_market),
            "Fulham vs Everton": ("away", self.payload["predictions"][1]["prediction"]["outcomes"], fulham_market),
            "Chelsea vs Wolves": ("draw", self.payload["predictions"][2]["prediction"]["outcomes"], None),
        }
        model_rows = []
        market_rows = []
        for match, (actual, model_probs, market_probs) in expected.items():
            row = by_match[match]
            self.assertEqual(row["model_version"], "0.9.8")
            self.assertEqual(row["actual_side"], actual)
            model_scores = _independent_scores(model_probs, actual)
            self.assertAlmostEqual(row["brier"], round(model_scores["brier"], 6))
            self.assertAlmostEqual(row["log_loss"], round(model_scores["log_loss"], 6))
            self.assertAlmostEqual(row["rps"], round(model_scores["rps"], 6))
            scored = score_probabilities(model_probs, actual)
            self.assertAlmostEqual(scored["rps"], model_scores["rps"])
            model_rows.append(model_scores)
            if market_probs is None:
                self.assertIsNone(row["market_brier"])
                continue
            market_scores = _independent_scores(market_probs, actual)
            self.assertAlmostEqual(row["market_brier"], round(market_scores["brier"], 6))
            self.assertAlmostEqual(row["market_log_loss"], round(market_scores["log_loss"], 6))
            self.assertAlmostEqual(row["market_rps"], round(market_scores["rps"], 6))
            market_rows.append(market_scores)
        self.assertEqual(summary["model_scores"]["count"], 3)
        self.assertEqual(summary["market_scores"]["count"], 2)
        self.assertAlmostEqual(
            summary["model_scores"]["brier"],
            round(sum(item["brier"] for item in model_rows) / 3, 6),
        )
        self.assertAlmostEqual(
            summary["market_scores"]["log_loss"],
            round(sum(item["log_loss"] for item in market_rows) / 2, 6),
        )
        self.assertAlmostEqual(
            summary["market_scores"]["rps"],
            round(sum(item["rps"] for item in market_rows) / 2, 6),
        )
        self.assertIn("hit_rate", summary)
        self.assertEqual(summary["hit_1x2"], 2)

    def test_weekly_markdown_shows_model_and_market(self) -> None:
        week = iso_week_id(date.fromisoformat(self.day))
        summary = update_weekly_summary(week)
        self.assertEqual(summary["evaluated"], 3)
        self.assertEqual(summary["market_scores"]["count"], 2)
        text = Path(summary["path"]).read_text(encoding="utf-8")
        self.assertIn("模型概率评分", text)
        self.assertIn("市场概率评分", text)
        self.assertIn("Brier", text)
        self.assertIn("log-loss", text)
        self.assertIn("RPS", text)
        self.assertIn("Leeds vs Sunderland", text)
        self.assertNotIn("投注", text)
        stored = json.loads((self.root / "reports" / f"backtest_{self.day}.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["model_scores"]["count"], 3)
        self.assertEqual(stored["market_scores"]["count"], 2)
        self.assertEqual(stored["evaluations"][0]["model_version"], "0.9.8")

    def test_metrics_module_includes_rps(self) -> None:
        metrics = calculate_metrics(
            [
                {
                    "actual_outcome": "home",
                    "model_probabilities": {"home": 0.6, "draw": 0.25, "away": 0.15},
                    "probabilities": {"home": 0.6, "draw": 0.25, "away": 0.15},
                    "market_probabilities": {"home": 0.5, "draw": 0.3, "away": 0.2},
                    "league": "PL",
                }
            ]
        )
        self.assertIn("rps", metrics["model"])
        self.assertIn("model_minus_market_rps", metrics["model_vs_market_on_same_matches"])
        self.assertGreaterEqual(metrics["model"]["rps"], 0.0)


if __name__ == "__main__":
    unittest.main()
