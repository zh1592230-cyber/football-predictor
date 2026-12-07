"""Dixon-Coles fit, matrix consistency, de-vigged totals, and walk-forward leakage."""

from __future__ import annotations

import math
import random
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from src.backtest.walkforward import _choose_market_weight, walk_forward
from src.data.public_history import elo_ratings, parse_csv, prematch_elo
from src.data.public_http import PublicSourceError
from src.fit_dc import main as fit_main
from src.pipeline import blend_with_dc
from src.model.devig import de_vig_over_under
from src.model.dixon_coles import _dc_parts, _objective, _prepare, fit_by_league, fit_league
from src.predict import (
    load_settings,
    outcomes_from_matrix,
    predict,
    reweight_by_totals,
    resolve_over_probability,
    score_matrix,
)

ROOT = Path(__file__).resolve().parents[1]
E0_CSV = (ROOT / "tests" / "fixtures" / "public" / "e0_sample.csv").read_text(encoding="utf-8")


def _sample_score(rng: random.Random, lam: float, mu: float, rho: float) -> tuple[int, int]:
    weights: list[float] = []
    cells: list[tuple[int, int]] = []
    for home_goals in range(12):
        for away_goals in range(12):
            parts = _dc_parts(home_goals, away_goals, lam, mu, rho)
            weights.append(0.0 if parts is None else math.exp(parts[0]))
            cells.append((home_goals, away_goals))
    total = math.fsum(weights)
    draw = rng.random() * total
    acc = 0.0
    for weight, cell in zip(weights, cells):
        acc += weight
        if draw <= acc:
            return cell
    return cells[-1]


def _static_rows(n: int = 900, seed: int = 7) -> tuple[list[dict], dict, dict, float, float]:
    teams = ["A", "B", "C", "D", "E", "F"]
    attack = {"A": 0.45, "B": 0.25, "C": 0.05, "D": -0.10, "E": -0.25, "F": -0.40}
    defence = {"A": -0.35, "B": -0.15, "C": 0.0, "D": 0.08, "E": 0.18, "F": 0.24}
    home = 0.28
    rho = -0.08
    rng = random.Random(seed)
    start = date(2022, 8, 1)
    rows = []
    for index in range(n):
        home_name, away_name = rng.sample(teams, 2)
        lam = math.exp(attack[home_name] + defence[away_name] + home)
        mu = math.exp(attack[away_name] + defence[home_name])
        home_goals, away_goals = _sample_score(rng, lam, mu, rho)
        rows.append(
            {
                "date": (start + timedelta(days=index)).isoformat(),
                "league": "SYN",
                "home": home_name,
                "away": away_name,
                "home_goals": home_goals,
                "away_goals": away_goals,
            }
        )
    return rows, attack, defence, home, rho


class FitRecoveryTests(unittest.TestCase):
    def test_synthetic_matches_recover_known_parameters(self) -> None:
        rows, attack, defence, home, rho = _static_rows()
        fitted = fit_league(rows, xi=0.0, select_xi=False, max_iter=30)
        names, prepared = _prepare(rows)
        true_attack = [attack[name] for name in names]
        true_defence = [defence[name] for name in names]
        true_ll = _objective(prepared, true_attack, true_defence, home, rho, 0.0)
        self.assertGreaterEqual(fitted["log_likelihood"], true_ll - 1.0)
        self.assertAlmostEqual(fitted["rho"], rho, delta=0.04)
        self.assertAlmostEqual(fitted["home_advantage"], home, delta=0.08)
        self.assertAlmostEqual(sum(team["attack"] for team in fitted["teams"].values()), 0.0, places=6)
        for name in names:
            self.assertAlmostEqual(fitted["teams"][name]["attack"], attack[name], delta=0.15)
            self.assertAlmostEqual(fitted["teams"][name]["defence"], defence[name], delta=0.15)
        self.assertEqual(fitted["date_start"], rows[0]["date"])
        self.assertEqual(fitted["date_end"], rows[-1]["date"])
        self.assertEqual(fitted["n_matches"], len(rows))

    def test_time_decay_prefers_the_recent_regime(self) -> None:
        rng = random.Random(1)
        teams = ["A", "B", "C", "D"]
        defence = {"A": -0.1, "B": 0.0, "C": 0.05, "D": 0.05}
        home = 0.25
        rho = -0.06

        def block(attack_a: float, count: int, start: date) -> list[dict]:
            attack = {"A": attack_a, "B": 0.1, "C": -0.05, "D": -attack_a - 0.05}
            rows = []
            for index in range(count):
                home_name, away_name = rng.sample(teams, 2)
                lam = math.exp(attack[home_name] + defence[away_name] + home)
                mu = math.exp(attack[away_name] + defence[home_name])
                home_goals, away_goals = _sample_score(rng, lam, mu, rho)
                rows.append(
                    {
                        "date": (start + timedelta(days=index)).isoformat(),
                        "league": "SYN",
                        "home": home_name,
                        "away": away_name,
                        "home_goals": home_goals,
                        "away_goals": away_goals,
                    }
                )
            return rows

        rows = block(-0.5, 420, date(2020, 1, 1)) + block(0.7, 220, date(2021, 6, 1))
        fitted = fit_league(rows, select_xi=True, max_iter=18)
        scores = fitted["xi_selection"]["scores"]
        self.assertGreater(fitted["xi"], 0.0)
        self.assertGreater(scores["0.0080"], scores["0.0000"])
        self.assertGreater(fitted["teams"]["A"]["attack"], 0.0)

    def test_fit_metadata_counts_matches_and_skips_a_short_league(self) -> None:
        rows, _, _, _, _ = _static_rows(120)
        for row in rows:
            row["league"] = "PL"
        rows.append(
            {
                "date": "2024-01-01",
                "league": "TINY",
                "home": "X",
                "away": "Y",
                "home_goals": 1,
                "away_goals": 0,
            }
        )
        payload = fit_by_league(rows, min_matches=80, xi=0.0, select_xi=False, max_iter=12)
        self.assertEqual(payload["metadata"]["leagues"], ["PL"])
        self.assertEqual(payload["metadata"]["n_matches"], 120)
        self.assertEqual(payload["metadata"]["data_start"], rows[0]["date"])
        self.assertEqual(payload["skipped"][0]["league"], "TINY")
        self.assertEqual(payload["model"], "dixon-coles")
        self.assertIn("sum(attack)=0", payload["constraint"])

    def test_unreachable_history_exits_zero_without_writing(self) -> None:
        with patch(
            "src.data.public_history.load_historical_matches",
            side_effect=PublicSourceError("HTTP 567"),
        ):
            self.assertEqual(fit_main([]), 0)


class MatrixAndDevigTests(unittest.TestCase):
    def test_draw_boost_lookup_ignores_case(self) -> None:
        settings = dict(load_settings())
        settings["elo_blend_weight"] = 0
        settings["market_blend_weight"] = 0
        settings["draw_protect"] = 1
        settings["upset_floor"] = 0
        settings["common_score_strength"] = 0
        settings["totals_blend_weight"] = 0
        settings["extreme_total_decay"] = {
            "domestic": {"6": 1, "7": 1, "8": 1},
            "international": {"6": 1, "7": 1, "8": 1},
        }
        settings["deep_extreme_extra"] = 1
        lower = predict(1.4, 1.15, context="domestic", settings_override=settings)
        upper = predict(1.4, 1.15, context="DOMESTIC", settings_override=settings)
        premier = predict(1.4, 1.15, context="pl", settings_override=settings)
        premier_upper = predict(1.4, 1.15, context="PL", settings_override=settings)
        unknown = predict(1.4, 1.15, context="no-such-league", settings_override=settings)
        self.assertEqual(lower["outcomes"], upper["outcomes"])
        self.assertEqual(premier["outcomes"], premier_upper["outcomes"])
        self.assertGreater(lower["outcomes"]["draw"], unknown["outcomes"]["draw"])
        self.assertGreater(premier["outcomes"]["draw"], lower["outcomes"]["draw"])

    def test_reported_1x2_matches_the_score_matrix(self) -> None:
        result = predict(
            1.55,
            1.15,
            context="domestic",
            market_probs={"home": 0.46, "draw": 0.28, "away": 0.26},
            market_totals={"over_odds": 1.91, "under_odds": 1.91},
            elo_home=1600,
            elo_away=1480,
            return_intermediate=True,
        )
        matrix = {}
        for label, probability in result["intermediate"]["matrix"].items():
            home_goals, away_goals = label.split("-")
            matrix[(int(home_goals), int(away_goals))] = probability
        marginal = outcomes_from_matrix(matrix)
        for outcome in ("home", "draw", "away"):
            self.assertAlmostEqual(result["outcomes"][outcome], round(marginal[outcome], 4))
        self.assertAlmostEqual(sum(result["outcomes"].values()), 1.0, places=3)
        top_label, top_probability = result["top_scores"][0]
        self.assertAlmostEqual(matrix[tuple(int(part) for part in top_label.split("-"))], top_probability, places=4)

    def test_v010_outcomes_are_the_dixon_coles_marginal(self) -> None:
        settings = load_settings(str(ROOT / "configs" / "MODEL_settings_v0.10.0.json"))
        self.assertFalse(settings["use_stacked_draw_corrections"])
        self.assertEqual(settings["version"], "0.10.0")
        result = predict(1.4, 1.1, context="PL", settings_override=settings, return_intermediate=True)
        plain = outcomes_from_matrix(score_matrix(1.4, 1.1, settings["base_rho"]))
        for outcome in ("home", "draw", "away"):
            self.assertAlmostEqual(result["outcomes"][outcome], round(plain[outcome], 4))
        self.assertEqual(result["elo_blend"], "skipped")
        self.assertEqual(result["dc_params_file"], "configs/dc_params_2026-12-07.json")

    def test_over_under_prices_are_de_vigged_before_reweight(self) -> None:
        over_odds, under_odds = 1.993, 1.811
        probability = de_vig_over_under(over_odds, under_odds)
        self.assertIsNotNone(probability)
        assert probability is not None
        raw = 1.0 / over_odds
        self.assertAlmostEqual(probability, raw / (raw + 1.0 / under_odds))
        self.assertLess(probability, raw)
        self.assertIsNone(de_vig_over_under(1.8, 0.9))
        self.assertIsNone(resolve_over_probability({"over_odds": 1.8}))
        matrix = score_matrix(1.4, 1.2, 0.0)
        fair = reweight_by_totals(matrix, {"over_odds": 1.8, "under_odds": 1.8}, weight=1.0)
        vigged = reweight_by_totals(matrix, {"over_2.5": 1.0 / 1.8}, weight=1.0)
        untouched = reweight_by_totals(matrix, {"over_odds": 1.5, "under_odds": 0.9}, weight=1.0)

        def over_mass(table: dict) -> float:
            return sum(value for (home_goals, away_goals), value in table.items() if home_goals + away_goals >= 3)

        self.assertAlmostEqual(over_mass(fair), 0.5, delta=0.02)
        self.assertGreater(abs(over_mass(fair) - over_mass(vigged)), 0.01)
        self.assertEqual(untouched, matrix)
        parsed = parse_csv(E0_CSV, league="PL", division="E0")
        totals = parsed[0]["closing_totals_odds"]
        self.assertIsNotNone(totals)
        assert totals is not None
        self.assertGreater(totals["over"], 1.0)
        self.assertGreater(totals["under"], 1.0)
        self.assertLess(de_vig_over_under(totals["over"], totals["under"]) or 1.0, 1.0 / totals["over"])


class WalkForwardLeakageTests(unittest.TestCase):
    def _rows(self, count: int) -> list[dict]:
        teams = ["A", "B", "C", "D"]
        rng = random.Random(3)
        rows = []
        start = date(2023, 1, 1)
        for index in range(count):
            home, away = rng.sample(teams, 2)
            home_goals = 1 if index < count // 2 else 3
            rows.append(
                {
                    "date": (start + timedelta(days=index)).isoformat(),
                    "league": "PL",
                    "home": home,
                    "away": away,
                    "home_goals": home_goals,
                    "away_goals": 0,
                    "closing_odds": {"home": 2.2, "draw": 3.3, "away": 3.4},
                    "closing_totals_odds": {"over": 1.95, "under": 1.9},
                }
            )
        return rows

    def test_later_matches_do_not_change_earlier_forecasts(self) -> None:
        rows = self._rows(140)
        kwargs = {
            "step_days": 25,
            "min_train": 60,
            "val_days": 20,
            "xi": 0.0,
            "select_xi": False,
            "max_iter": 10,
        }
        early = walk_forward(rows[:100], **kwargs)
        full = walk_forward(rows, **kwargs)
        self.assertGreater(len(early["predictions"]), 0)
        early_map = {(item["date"], item["home"], item["away"]): item for item in early["predictions"]}
        compared = 0
        for item in full["predictions"]:
            key = (item["date"], item["home"], item["away"])
            if key not in early_map:
                continue
            previous = early_map[key]
            compared += 1
            self.assertEqual(item["dc"], previous["dc"])
            self.assertEqual(item["blend"], previous["blend"])
            self.assertEqual(item["v098"], previous["v098"])
            self.assertEqual(item["market"], previous["market"])
            self.assertEqual(item["market_weight"], previous["market_weight"])
            self.assertEqual(item["train_end"], previous["train_end"])
            self.assertLess(item["train_end"], item["date"])
            self.assertLess(item["n_train"], 100)
        self.assertGreater(compared, 0)
        for item in full["predictions"]:
            self.assertLess(item["train_end"], item["date"])
            self.assertLess(item["train_end"], item["window_start"])
        self.assertIsNone(full["dc_params_file"])
        self.assertEqual(full["model_version"], "0.10.0")
        self.assertEqual(full["baseline_model_version"], "0.9.8")
        self.assertTrue(full["no_lookahead"])

    def test_blend_weight_can_move_off_the_midpoint(self) -> None:
        params = {
            "leagues": {
                "PL": {
                    "rho": 0.0,
                    "home_advantage": 0.0,
                    "teams": {
                        "A": {"attack": 0.0, "defence": 0.0},
                        "B": {"attack": 0.0, "defence": 0.0},
                    },
                }
            }
        }
        rows = [
            {
                "date": f"2024-03-{(index % 27) + 1:02d}",
                "league": "PL",
                "home": "A",
                "away": "B",
                "home_goals": 3,
                "away_goals": 0,
                "closing_odds": {"home": 1.25, "draw": 7.0, "away": 12.0},
            }
            for index in range(40)
        ]
        chosen = _choose_market_weight(params, rows, (0.0, 0.5, 1.0))
        self.assertEqual(chosen, 1.0)

    def test_league_blend_weight_overrides_the_settings_fallback(self) -> None:
        params = {
            "leagues": {
                "PL": {
                    "rho": -0.05,
                    "home_advantage": 0.2,
                    "lambda_blend_market_weight": 0.0,
                    "teams": {
                        "Arsenal": {"attack": 0.3, "defence": -0.2},
                        "Liverpool": {"attack": 0.1, "defence": 0.0},
                    },
                }
            }
        }
        settings = {"lambda_blend_market_weight": 1.0, "base_rho": -0.2, "version": "0.10.0"}
        lam_home, lam_away, updated, applied = blend_with_dc(
            1.7, 1.1, settings, params, "PL", "Arsenal", "Liverpool", "Arsenal", "Liverpool"
        )
        self.assertTrue(applied)
        self.assertAlmostEqual(updated["base_rho"], -0.05)
        self.assertNotAlmostEqual(lam_home, 1.7)
        kept_home, kept_away, _, market_only = blend_with_dc(
            1.7,
            1.1,
            settings,
            {
                "leagues": {
                    "PL": {**params["leagues"]["PL"], "lambda_blend_market_weight": 1.0}
                }
            },
            "PL",
            "Arsenal",
            "Liverpool",
            "Arsenal",
            "Liverpool",
        )
        self.assertTrue(market_only)
        self.assertAlmostEqual(kept_home, 1.7)
        self.assertAlmostEqual(kept_away, 1.1)

    def test_same_day_elo_does_not_use_that_days_result(self) -> None:
        rows = [
            {"date": "2024-01-01", "home": "A", "away": "B", "home_goals": 1, "away_goals": 0},
            {"date": "2024-01-01", "home": "C", "away": "D", "home_goals": 0, "away_goals": 2},
            {"date": "2024-01-08", "home": "A", "away": "C", "home_goals": 1, "away_goals": 1},
        ]
        rated = prematch_elo(rows)
        by_date = {}
        for row, home_elo, away_elo in rated:
            by_date.setdefault(row["date"], []).append((home_elo, away_elo))
        self.assertEqual(by_date["2024-01-01"], [(None, None), (None, None)])
        self.assertIsNotNone(by_date["2024-01-08"][0][0])
        self.assertIsNotNone(by_date["2024-01-08"][0][1])
        prior = elo_ratings(rows[:2])
        home_elo, away_elo = by_date["2024-01-08"][0]
        self.assertEqual(round(home_elo, 3), prior["A"]["rating"])
        self.assertEqual(round(away_elo, 3), prior["C"]["rating"])


if __name__ == "__main__":
    unittest.main()
