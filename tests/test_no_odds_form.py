"""No-odds mode, pre-match goal form, and an unchanged v0.9.8 default."""

from __future__ import annotations

import random
import unittest
from datetime import date, timedelta

from src.backtest.no_odds_form_study import (
    _findings,
    choose_form_weight,
    forecast_v098,
    no_odds_settings,
    production_fingerprint,
    render_markdown,
    score_joined_forward,
    walk_forward_form_study,
)
from src.model.form_rates import (
    GoalBaseline,
    SideRates,
    adjust_lambdas,
    build_form_index,
    lambda_factors,
)
from src.predict import load_settings, predict
from src.runtime_config import PRODUCTION_SETTINGS_PATH, RELEASE_VERSION


def _match(day: str, home: str, away: str, home_goals: int, away_goals: int) -> dict:
    return {
        "date": day,
        "league": "PL",
        "home": home,
        "away": away,
        "home_goals": home_goals,
        "away_goals": away_goals,
    }


class FormLeakageTests(unittest.TestCase):
    def test_windows_exclude_the_match_and_the_future(self) -> None:
        rows = []
        for index in range(5):
            day = date(2024, 1, 1) + timedelta(days=index)
            rows.append(_match(day.isoformat(), "Other", "Arsenal", 3, 0))
        for index in range(5):
            day = date(2024, 2, 1) + timedelta(days=index)
            rows.append(_match(day.isoformat(), "Arsenal", "Other", 4, 1))
        rows.append(_match("2024-03-01", "Arsenal", "Other", 9, 0))
        rows.append(_match("2024-03-02", "Arsenal", "Other", 8, 0))
        index = build_form_index(rows)
        home = index.rates("Arsenal", "2024-03-01", at_home=True)
        away = index.rates("Arsenal", "2024-03-01", at_home=False)
        self.assertIsNotNone(home)
        self.assertIsNotNone(away)
        assert home is not None and away is not None
        self.assertEqual(home.matches, 5)
        self.assertEqual(home.goals_for, 4.0)
        self.assertEqual(home.goals_against, 1.0)
        self.assertEqual(home.venue_matches, 5)
        self.assertEqual(home.venue_goals_for, 4.0)
        self.assertEqual(away.venue_matches, 5)
        self.assertEqual(away.venue_goals_for, 0.0)
        self.assertEqual(away.venue_goals_against, 3.0)
        earlier = index.rates("Arsenal", "2024-02-01", at_home=True)
        assert earlier is not None
        self.assertEqual(earlier.venue_goals_for, None)
        self.assertEqual(earlier.goals_for, 0.0)

    def test_same_day_and_unsorted_future_rows_stay_out(self) -> None:
        past = [_match(f"2024-01-{index:02d}", "Arsenal", "Other", 1, 0) for index in range(1, 6)]
        same_day = _match("2024-02-01", "Arsenal", "Other", 7, 0)
        future = _match("2024-02-02", "Other", "Arsenal", 0, 6)
        shuffled = [future, same_day, *reversed(past)]
        with_leak = build_form_index(shuffled).rates("Arsenal", "2024-02-01", at_home=True)
        without = build_form_index(past).rates("Arsenal", "2024-02-01", at_home=True)
        self.assertIsNotNone(with_leak)
        self.assertIsNotNone(without)
        assert with_leak is not None and without is not None
        self.assertEqual(with_leak.goals_for, without.goals_for)
        self.assertEqual(with_leak.goals_against, without.goals_against)
        self.assertEqual(with_leak.venue_goals_for, 1.0)
        self.assertEqual(with_leak.matches, 5)

    def test_goals_are_from_the_club_not_the_scoreline_orientation(self) -> None:
        index = build_form_index([_match("2024-01-01", "Arsenal", "Chelsea", 2, 1)])
        arsenal = index.rates("Arsenal", "2024-01-02", at_home=True)
        chelsea = index.rates("Chelsea", "2024-01-02", at_home=False)
        assert arsenal is not None and chelsea is not None
        self.assertEqual((arsenal.goals_for, arsenal.goals_against), (2.0, 1.0))
        self.assertEqual(arsenal.venue_goals_for, 2.0)
        self.assertEqual((chelsea.goals_for, chelsea.goals_against), (1.0, 2.0))
        self.assertEqual(chelsea.venue_goals_for, 1.0)
        self.assertIsNone(index.rates("Chelsea", "2024-01-02", at_home=True).venue_goals_for)

    def test_home_window_ignores_away_matches(self) -> None:
        rows = [
            _match("2024-01-01", "Other", "Arsenal", 5, 0),
            _match("2024-01-02", "Arsenal", "Other", 1, 0),
        ]
        home = build_form_index(rows).rates("Arsenal", "2024-01-03", at_home=True)
        assert home is not None
        self.assertEqual(home.goals_for, 0.5)
        self.assertEqual(home.venue_matches, 1)
        self.assertEqual(home.venue_goals_for, 1.0)
        self.assertEqual(home.venue_goals_against, 0.0)


class LambdaAdjustmentTests(unittest.TestCase):
    def test_zero_weight_is_identity(self) -> None:
        baseline = GoalBaseline(1.5, 1.1, 100)
        home = SideRates(3.0, 0.2, 5, 3.0, 0.2, 5)
        away = SideRates(0.2, 3.0, 5, 0.2, 3.0, 5)
        self.assertEqual(adjust_lambdas(1.25, 0.8, home, away, baseline, 0.0, 1.0), (1.25, 0.8))
        self.assertEqual(lambda_factors(home, away, baseline, 0.0, 1.0), {"home": 1.0, "away": 1.0})

    def test_high_recent_scoring_raises_the_home_lambda(self) -> None:
        baseline = GoalBaseline(1.4, 1.1, 80)
        home = SideRates(2.8, 0.6, 5, 1.4, 1.1, 5)
        away = SideRates(0.8, 2.4, 5, 1.1, 1.4, 5)
        adjusted_home, adjusted_away = adjust_lambdas(1.4, 1.1, home, away, baseline, 0.4, 0.0)
        self.assertGreater(adjusted_home, 1.4)
        self.assertLess(adjusted_away, 1.1)

    def test_venue_weight_ignores_the_overall_window(self) -> None:
        baseline = GoalBaseline(1.5, 1.2, 80)
        home = SideRates(0.2, 2.5, 5, 3.0, 0.4, 5)
        away = SideRates(2.5, 0.2, 5, 0.4, 3.0, 5)
        factors = lambda_factors(home, away, baseline, 1.0, 1.0)
        self.assertGreater(factors["home"], 1.0)
        overall = lambda_factors(home, away, baseline, 1.0, 0.0)
        self.assertLess(overall["home"], 1.0)

    def test_short_samples_do_not_move_lambda(self) -> None:
        baseline = GoalBaseline(1.5, 1.1, 40)
        home = SideRates(4.0, 0.0, 2, 4.0, 0.0, 2)
        away = SideRates(0.0, 4.0, 2, 0.0, 4.0, 2)
        self.assertEqual(adjust_lambdas(1.5, 1.1, home, away, baseline, 0.4, 1.0), (1.5, 1.1))


class NoOddsAndDefaultTests(unittest.TestCase):
    def test_shipped_v098_output_is_unchanged(self) -> None:
        result = predict(
            1.55,
            1.15,
            context="PL",
            market_probs={"home": 0.46, "draw": 0.28, "away": 0.26},
            market_totals={"over_odds": 1.91, "under_odds": 1.91},
            elo_home=1600,
            elo_away=1500,
            stakes="normal",
        )
        self.assertEqual(result["version"], "0.9.8")
        self.assertEqual(result["outcomes"], {"home": 0.4208, "draw": 0.3594, "away": 0.2198})
        self.assertEqual(result["totals"], {"over_2_5": 0.4583, "under_2_5": 0.5417})
        self.assertEqual(result["lambda"], {"home": 1.55, "away": 1.15})
        self.assertEqual(result["top_scores"][0], ("1-1", 0.1785))
        self.assertEqual(result["elo_blend"], "applied")

    def test_ignore_market_inputs_drops_prices_without_mutating_settings(self) -> None:
        override = {
            "ignore_market_inputs": True,
            "market_blend_weight": 0.28,
            "totals_blend_weight": 0.27,
        }
        blocked = predict(
            1.55,
            1.15,
            context="PL",
            market_probs={"home": 0.7, "draw": 0.2, "away": 0.1},
            market_totals={"over_odds": 1.4, "under_odds": 2.8},
            elo_home=1600,
            elo_away=1500,
            settings_override=override,
        )
        plain = predict(1.55, 1.15, context="PL", elo_home=1600, elo_away=1500)
        blended = predict(
            1.55,
            1.15,
            context="PL",
            market_probs={"home": 0.7, "draw": 0.2, "away": 0.1},
            market_totals={"over_odds": 1.4, "under_odds": 2.8},
            elo_home=1600,
            elo_away=1500,
        )
        self.assertEqual(blocked["outcomes"], plain["outcomes"])
        self.assertEqual(blocked["top_scores"], plain["top_scores"])
        self.assertEqual(blocked["totals"], plain["totals"])
        self.assertNotEqual(blended["outcomes"], plain["outcomes"])
        self.assertEqual(override["market_blend_weight"], 0.28)
        self.assertEqual(override["totals_blend_weight"], 0.27)

    def test_study_no_odds_forecast_ignores_prices(self) -> None:
        settings = no_odds_settings(load_settings())
        home = SideRates(1.4, 1.1, 5, 1.4, 1.1, 5)
        away = SideRates(1.1, 1.4, 5, 1.1, 1.4, 5)
        baseline = GoalBaseline(1.4, 1.1, 50)
        kwargs = {
            "context": "PL",
            "settings": settings,
            "elo_home": 1550.0,
            "elo_away": 1480.0,
            "home_rates": home,
            "away_rates": away,
            "baseline": baseline,
            "goals_weight": 0.4,
            "venue_weight": 1.0,
        }
        first = forecast_v098(
            1.4,
            1.1,
            market={"home": 0.2, "draw": 0.3, "away": 0.5},
            totals={"over_odds": 1.3, "under_odds": 3.2},
            **kwargs,
        )
        second = forecast_v098(
            1.4,
            1.1,
            market={"home": 0.8, "draw": 0.1, "away": 0.1},
            totals={"over_odds": 3.4, "under_odds": 1.25},
            **kwargs,
        )
        self.assertEqual(first["outcomes"], second["outcomes"])
        self.assertEqual(first["totals"], second["totals"])
        self.assertEqual(first["top_scores"], second["top_scores"])

    def test_production_files_stay_on_v098(self) -> None:
        settings = load_settings()
        self.assertEqual(settings["version"], "0.9.8")
        self.assertAlmostEqual(settings["market_blend_weight"], 0.28)
        self.assertAlmostEqual(settings["totals_blend_weight"], 0.27)
        text = PRODUCTION_SETTINGS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("ignore_market_inputs", text)
        self.assertNotIn("goals_form_weight", text)
        self.assertEqual(RELEASE_VERSION, "0.9.8")
        fingerprint = production_fingerprint()
        self.assertEqual(fingerprint["settings_version"], "0.9.8")
        self.assertTrue(fingerprint["config_points_at_v098"])
        self.assertFalse(fingerprint["ignore_market_inputs_in_file"])
        self.assertFalse(fingerprint["goal_form_keys_in_file"])


class WeightSelectionTests(unittest.TestCase):
    def _items(self, count: int, home_rates: SideRates | None) -> list[dict]:
        baseline = GoalBaseline(1.2, 1.0, 100)
        away = SideRates(0.4, 2.6, 5, 0.4, 2.8, 5)
        return [
            {
                "actual": "home",
                "context": "PL",
                "market": {"home": 0.34, "draw": 0.33, "away": 0.33},
                "totals": None,
                "elo_home": None,
                "elo_away": None,
                "home_rates": home_rates,
                "away_rates": away,
                "baseline": baseline,
                "dc_rates": None,
                "lam_market": (1.2, 1.0),
                "lam_no_odds": (1.2, 1.0),
            }
            for _index in range(count)
        ]

    def test_sparse_validation_keeps_zero_weight(self) -> None:
        home = SideRates(3.0, 0.4, 5, 3.0, 0.4, 5)
        chosen = choose_form_weight(self._items(10, home), "v098_no_odds", no_odds_settings(load_settings()))
        self.assertEqual(chosen["goals_weight"], 0.0)
        self.assertEqual(chosen["venue_weight"], 0.0)

    def test_missing_rates_do_not_select_a_positive_weight(self) -> None:
        chosen = choose_form_weight(self._items(36, None), "v098_no_odds", no_odds_settings(load_settings()))
        self.assertEqual((chosen["goals_weight"], chosen["venue_weight"]), (0.0, 0.0))

    def test_strong_prematch_scoring_can_select_a_positive_weight(self) -> None:
        home = SideRates(3.0, 0.4, 5, 3.2, 0.3, 5)
        chosen = choose_form_weight(self._items(36, home), "v098_no_odds", no_odds_settings(load_settings()))
        self.assertGreater(chosen["goals_weight"], 0.0)
        self.assertGreaterEqual(chosen["validation_n"], 30)


class WalkForwardLeakageTests(unittest.TestCase):
    def _rows(self, count: int, odds: dict | None = None) -> list[dict]:
        teams = ["Arsenal", "Chelsea", "Liverpool", "Everton"]
        rng = random.Random(7)
        rows = []
        start = date(2023, 1, 1)
        prices = odds or {"home": 2.4, "draw": 3.3, "away": 3.1}
        for index in range(count):
            home, away = rng.sample(teams, 2)
            rows.append(
                {
                    "date": (start + timedelta(days=index)).isoformat(),
                    "league": "PL",
                    "home": home,
                    "away": away,
                    "home_goals": (index + len(home)) % 4,
                    "away_goals": index % 3,
                    "closing_odds": dict(prices),
                    "closing_totals_odds": {"over": 1.9, "under": 1.9},
                }
            )
        return rows

    def test_later_matches_do_not_change_earlier_forecasts(self) -> None:
        rows = self._rows(130)
        kwargs = {
            "step_days": 30,
            "min_train": 50,
            "val_days": 15,
            "xi": 0.0,
            "select_xi": False,
            "max_iter": 8,
            "score_grid": False,
            "select_weights": False,
            "fixed_weight": (0.4, 1.0),
            "keep_predictions": True,
        }
        early = walk_forward_form_study(rows[:90], **kwargs)
        full = walk_forward_form_study(rows, **kwargs)
        early_map = {
            (item["date"], item["home"], item["away"]): item["outcomes"] for item in early["predictions"]
        }
        self.assertGreater(len(early_map), 0)
        compared = 0
        for item in full["predictions"]:
            key = (item["date"], item["home"], item["away"])
            if key not in early_map:
                continue
            compared += 1
            self.assertEqual(item["outcomes"], early_map[key])
            self.assertLess(item["train_end"], item["date"])
            self.assertIn("v098_no_odds", item["outcomes"])
            self.assertIn("v098_no_odds_form", item["outcomes"])
            self.assertIn("v098_market", item["outcomes"])
            self.assertIn("dc", item["outcomes"])
        self.assertGreater(compared, 0)
        self.assertTrue(full["no_lookahead"])
        self.assertEqual(full["baseline_model_version"], "0.9.8")
        self.assertFalse(full["production_fingerprint"]["ignore_market_inputs_in_file"])

    def test_report_text_has_no_wagering_language(self) -> None:
        text = render_markdown(
            {
                "report_date": "2026-12-12",
                "generated_at": "2026-12-12T00:00:00+00:00",
                "baseline_model_version": "0.9.8",
                "production_settings": "configs/MODEL_settings_v0.9.8.json",
                "production_release": "0.9.8",
                "methodology": ["Research probabilities."],
                "best_form_variant": "v098_no_odds_form",
                "metrics": {
                    "pooled": {
                        "v098_no_odds": {
                            "n": 3,
                            "brier": 0.5,
                            "log_loss": 1.0,
                            "rps": 0.2,
                            "scoreline_log_loss": 2.5,
                            "top1": 0.1,
                            "top3": 0.3,
                            "ou25_brier": 0.25,
                            "ou25_n": 3,
                            "mean_predicted_goals": 2.4,
                            "mean_actual_goals": 2.6,
                        }
                    },
                    "by_league": {},
                    "grid": {},
                },
                "weight_summary": {},
                "production_fingerprint": {
                    "release": "0.9.8",
                    "settings_version": "0.9.8",
                    "market_blend_weight": 0.28,
                    "totals_blend_weight": 0.27,
                    "config_points_at_v098": True,
                },
            }
        )
        lowered = text.casefold()
        for phrase in ("主推", "parlay", "betting tip", "recommended pick", "投注建议"):
            self.assertNotIn(phrase, lowered)

    def test_findings_follow_the_table(self) -> None:
        def row(brier: float, log_loss: float, rps: float) -> dict:
            return {"n": 10, "brier": brier, "log_loss": log_loss, "rps": rps}

        market_best = _findings(
            {
                "metrics": {
                    "pooled": {
                        "market": row(0.50, 0.90, 0.15),
                        "v098_market": row(0.60, 1.00, 0.20),
                        "v098_no_odds": row(0.70, 1.10, 0.25),
                    },
                    "by_league": {
                        "PL": {"v098_no_odds": row(0.70, 1.10, 0.25), "v098_market": row(0.60, 1.00, 0.20)},
                        "ELC": {"v098_no_odds": row(0.65, 1.05, 0.22), "v098_market": row(0.60, 1.00, 0.20)},
                    },
                }
            }
        )
        text = " ".join(market_best)
        self.assertIn("lowest Brier, log-loss, and RPS", text)
        self.assertIn("worse than market-blended v0.9.8 on 1X2 log-loss in every league", text)

        market_not_best = _findings(
            {
                "metrics": {
                    "pooled": {
                        "market": row(0.70, 1.10, 0.25),
                        "v098_market": row(0.50, 0.90, 0.15),
                        "v098_no_odds": row(0.40, 0.80, 0.10),
                    },
                    "by_league": {
                        "PL": {"v098_no_odds": row(0.70, 1.20, 0.25), "v098_market": row(0.60, 1.00, 0.20)},
                        "PPL": {"v098_no_odds": row(0.40, 0.80, 0.10), "v098_market": row(0.60, 1.00, 0.20)},
                    },
                }
            }
        )
        other = " ".join(market_not_best)
        self.assertNotIn("lowest Brier, log-loss, and RPS", other)
        self.assertIn("not the lowest row on every 1X2 score", other)
        self.assertNotIn("in every league", other)
        self.assertIn("worse on 1X2 log-loss in PL", other)
        self.assertIn("better in PPL", other)

    def test_lift_size_uses_absolute_change(self) -> None:
        def row(log_loss: float) -> dict:
            return {"n": 10, "brier": 0.5, "log_loss": log_loss, "rps": 0.2}

        # Market-off form is worse by 0.05. Market-blend form is better by 0.001.
        # The favorable move is smaller, so it must not be called the larger change.
        text = " ".join(
            _findings(
                {
                    "metrics": {
                        "pooled": {
                            "market": row(0.9),
                            "v098_market": row(1.0),
                            "v098_market_form": row(0.999),
                            "v098_no_odds": row(1.0),
                            "v098_no_odds_form": row(1.05),
                        },
                        "by_league": {},
                    }
                }
            )
        )
        self.assertIn("absolute market-off log-loss change is larger", text)
        self.assertNotIn("market-blend log-loss change is larger", text)
        self.assertNotIn("already in the closing prices", text)

        opposite = " ".join(
            _findings(
                {
                    "metrics": {
                        "pooled": {
                            "market": row(0.9),
                            "v098_market": row(1.0),
                            "v098_market_form": row(0.98),
                            "v098_no_odds": row(1.0),
                            "v098_no_odds_form": row(1.02),
                        },
                        "by_league": {},
                    }
                }
            )
        )
        self.assertIn("about the same size", opposite)
        self.assertNotIn("absolute market-blend log-loss change is larger", opposite)
        self.assertNotIn("absolute market-off log-loss change is larger", opposite)


class ForwardSampleTests(unittest.TestCase):
    def test_same_day_score_does_not_change_the_forward_forecast(self) -> None:
        history = []
        start = date(2024, 1, 1)
        teams = ["Arsenal", "Chelsea", "Liverpool", "Everton"]
        for index in range(40):
            home = teams[index % 4]
            away = teams[(index + 1) % 4]
            history.append(
                _match((start + timedelta(days=index)).isoformat(), home, away, 1 + (index % 2), index % 2)
            )
        sample = {
            "date": "2024-03-01",
            "league": "PL",
            "home": "Arsenal",
            "away": "Chelsea",
            "home_goals": 1,
            "away_goals": 0,
            "market": {"home": 0.45, "draw": 0.28, "away": 0.27},
            "totals": None,
            "elo_home": 1600,
            "elo_away": 1500,
        }
        choices = [
            {
                "league": "PL",
                "regime": "v098_no_odds",
                "window_start": "2024-02-01",
                "goals_weight": 0.4,
                "venue_weight": 1.0,
            }
        ]
        settings = load_settings()
        clean = score_joined_forward([sample], history, choices, settings, fit_dc=False)
        leaked_rows = history + [_match("2024-03-01", "Arsenal", "Chelsea", 8, 0)]
        leaked = score_joined_forward([sample], leaked_rows, choices, settings, fit_dc=False)
        self.assertEqual(clean["n"], 1)
        self.assertEqual(
            clean["metrics"]["v098_no_odds_form"]["mean_predicted_goals"],
            leaked["metrics"]["v098_no_odds_form"]["mean_predicted_goals"],
        )
        self.assertEqual(
            clean["metrics"]["v098_no_odds"]["mean_predicted_goals"],
            leaked["metrics"]["v098_no_odds"]["mean_predicted_goals"],
        )


if __name__ == "__main__":
    unittest.main()
