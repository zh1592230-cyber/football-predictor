"""Coverage for the v0.9.8 model, offline pipeline, and scheduled-run guard."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.backtest.runner import evaluate_prediction
from src.config import BASE_DIR
from src.data.fixture_collector import FixtureCollector
from src.data.odds_collector import OddsCollector
from src.pipeline import determine_stakes, estimate_lambda, run_pipeline
from src.predict import load_settings, predict, reweight_common_scores, score_matrix, settings_path
from src.runtime_config import (
    FOOTBALL_DATA_KEY_ENV,
    MissingApiCredentials,
    ODDS_API_KEY_ENV,
    load_project_config,
    load_yaml_mapping,
)
from src.utils.team_names import match_fixture_to_odds, teams_match


ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "configs" / "model_history"


class ModelSettingsTests(unittest.TestCase):
    def test_production_settings_are_v098(self) -> None:
        settings = load_settings()
        self.assertEqual(settings["version"], "0.9.8")
        self.assertEqual(settings["parent"], "0.9.7")
        self.assertEqual(
            Path(settings_path()).resolve(),
            (ROOT / "configs" / "MODEL_settings_v0.9.8.json").resolve(),
        )

    def test_notable_parameter_moves_from_v097(self) -> None:
        current = load_settings()
        previous = load_settings(str(HISTORY / "MODEL_settings_v0.9.7.json"))
        self.assertEqual(previous["version"], "0.9.7")
        self.assertAlmostEqual(previous["common_score_strength"], 0.22)
        self.assertAlmostEqual(current["common_score_strength"], 0.27)
        self.assertAlmostEqual(previous["extreme_total_decay"]["domestic"]["6"], 0.58)
        self.assertAlmostEqual(current["extreme_total_decay"]["domestic"]["6"], 0.62)
        self.assertAlmostEqual(current["score_refinement"]["low_score_boost"], 1.12)
        self.assertAlmostEqual(current["score_refinement"]["high_score_decay"], 0.85)
        self.assertIn("weakened", current["stakes_supported"])
        self.assertNotIn("weakened", previous["stakes_supported"])

    def test_score_matrix_is_normalized(self) -> None:
        matrix = score_matrix(1.45, 1.15, rho=-0.105, max_goals=8)
        self.assertAlmostEqual(sum(matrix.values()), 1.0)
        self.assertTrue(all(value >= 0.0 for value in matrix.values()))

    def test_common_score_prior_lifts_frequent_scores(self) -> None:
        base = {(1, 1): 0.2, (0, 4): 0.2, (2, 1): 0.2}
        untouched = reweight_common_scores(base, strength=0.0)
        adjusted = reweight_common_scores(base, strength=0.27)
        self.assertAlmostEqual(untouched[(1, 1)] / untouched[(0, 4)], 1.0)
        self.assertGreater(adjusted[(1, 1)] / adjusted[(0, 4)], 1.0)
        self.assertAlmostEqual(sum(adjusted.values()), 1.0)

    def test_predict_uses_v098_and_weakened_stakes(self) -> None:
        settings = load_settings()
        result = predict(
            1.6,
            1.1,
            context="PL",
            market_probs={"home": 0.46, "draw": 0.28, "away": 0.26},
            market_totals={"over_2.5": 0.51},
            stakes="normal",
            settings_override=settings,
        )
        weakened = predict(1.6, 1.1, context="PL", stakes="weakened", settings_override=settings)
        self.assertEqual(result["version"], "0.9.8")
        self.assertAlmostEqual(sum(result["outcomes"].values()), 1.0, places=3)
        self.assertEqual(settings["stakes_multipliers"]["weakened"], {"home": 0.92, "away": 0.92})
        self.assertEqual(weakened["stakes"], "weakened")
        self.assertEqual(weakened["lambda"], result["lambda"])
        self.assertEqual(result["elo_blend"], "skipped")
        self.assertTrue(result["top_scores"])


class PipelineTests(unittest.TestCase):
    def test_lambda_and_stakes_follow_form_and_absences(self) -> None:
        home, away = estimate_lambda({"home": 0.5, "draw": 0.25, "away": 0.25}, "WWW", "LLL")
        flat_home, flat_away = estimate_lambda({"home": 0.5, "draw": 0.25, "away": 0.25})
        self.assertGreater(home, flat_home)
        self.assertLess(away, flat_away)
        injury = {
            "status": "override",
            "home": {"key_absences": ["A", "B"], "out": []},
            "away": {"key_absences": [], "out": []},
        }
        self.assertEqual(determine_stakes("D", "D", injury), "weakened")
        self.assertEqual(determine_stakes("WWW", "D", None), "in_form")

    def test_team_names_align_fixture_and_odds(self) -> None:
        self.assertTrue(teams_match("Man City", "Manchester City"))
        matched = match_fixture_to_odds(
            "Arsenal FC",
            "Liverpool FC",
            [{"home_team": "Arsenal", "away_team": "Liverpool", "implied_probs": {"home": 0.4}}],
        )
        self.assertIsNotNone(matched)
        self.assertEqual(matched["home_team"], "Arsenal")

    def test_offline_pipeline_scores_with_v098_model(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw" / "2026-12-06"
            raw.mkdir(parents=True)
            fixtures = {
                "target_date": "2026-12-06",
                "count": 1,
                "matches": [
                    {
                        "id": 1,
                        "utcDate": "2026-12-06T15:00:00Z",
                        "status": "TIMED",
                        "competition": {"id": 2021, "name": "Premier League", "code": "PL"},
                        "homeTeam": {"id": 57, "name": "Arsenal FC", "shortName": "Arsenal"},
                        "awayTeam": {"id": 64, "name": "Liverpool FC", "shortName": "Liverpool"},
                    }
                ],
            }
            odds = {
                "matches": [
                    {
                        "home_team": "Arsenal",
                        "away_team": "Liverpool",
                        "implied_probs": {"home": 0.45, "draw": 0.27, "away": 0.28},
                        "totals": {"over_implied": 0.52},
                    }
                ]
            }
            injury = {
                "status": "override",
                "impact_summary": "two named absences",
                "source": "club.example/injuries",
                "captured_at": "2026-12-06T09:00:00+00:00",
                "home": {"out": [], "key_absences": ["Player A", "Player B"]},
                "away": {"out": [], "key_absences": []},
            }
            (raw / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")
            (raw / "odds.json").write_text(json.dumps(odds), encoding="utf-8")
            (raw / "injury_override_Arsenal_vs_Liverpool.json").write_text(
                json.dumps(injury), encoding="utf-8"
            )
            previous = os.environ.get("FOOTBALL_DATA_ROOT")
            os.environ["FOOTBALL_DATA_ROOT"] = str(root)
            saved_keys = self._cleared_api_env()
            try:
                with patch("urllib.request.urlopen") as urlopen:
                    report = run_pipeline("2026-12-06", save_report=True, offline=True)
                    urlopen.assert_not_called()
            finally:
                self._restore_api_env(saved_keys)
                if previous is None:
                    os.environ.pop("FOOTBALL_DATA_ROOT", None)
                else:
                    os.environ["FOOTBALL_DATA_ROOT"] = previous
            self.assertEqual(report["model_version"], "0.9.8")
            self.assertEqual(report["pipeline_version"], "0.9.8")
            self.assertTrue(report["offline"])
            self.assertEqual(report["predictions_count"], 1)
            item = report["predictions"][0]
            self.assertEqual(item["stakes"], "weakened")
            self.assertEqual(item["prediction"]["lambda"], item["lambda"])
            self.assertEqual(item["elo"]["blend"], "skipped")
            self.assertEqual(item["elo"]["reason"], "missing_elo")
            self.assertEqual(item["prediction"]["elo_blend"], "skipped")
            self.assertEqual(report["skipped_fixtures"], [])
            self.assertIsNone(report["max_fixtures"])
            self.assertEqual(item["prediction"]["version"], "0.9.8")
            self.assertAlmostEqual(sum(item["prediction"]["outcomes"].values()), 1.0, places=3)
            stored = json.loads((root / "reports" / "report_2026-12-06.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["model_version"], "0.9.8")
            markdown = (root / "reports" / "report_2026-12-06.md").read_text(encoding="utf-8")
            self.assertIn("v0.9.8", markdown)
            self.assertNotIn("投注", markdown)

    def _cleared_api_env(self):
        saved = {
            ODDS_API_KEY_ENV: os.environ.get(ODDS_API_KEY_ENV),
            FOOTBALL_DATA_KEY_ENV: os.environ.get(FOOTBALL_DATA_KEY_ENV),
        }
        os.environ.pop(ODDS_API_KEY_ENV, None)
        os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        return saved

    def _restore_api_env(self, saved: dict[str, str | None]) -> None:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_live_pipeline_does_not_call_network_without_credentials(self) -> None:
        saved = self._cleared_api_env()
        previous_source = os.environ.get("DATA_SOURCE")
        os.environ["DATA_SOURCE"] = "keys"
        try:
            with patch("urllib.request.urlopen") as urlopen:
                with self.assertRaises(MissingApiCredentials):
                    run_pipeline("2026-12-06", save_report=False, offline=False)
                urlopen.assert_not_called()
        finally:
            self._restore_api_env(saved)
            if previous_source is None:
                os.environ.pop("DATA_SOURCE", None)
            else:
                os.environ["DATA_SOURCE"] = previous_source

    def test_collectors_reject_empty_credentials_before_http(self) -> None:
        saved = self._cleared_api_env()
        try:
            with patch("urllib.request.urlopen") as urlopen:
                with self.assertRaisesRegex(MissingApiCredentials, ODDS_API_KEY_ENV):
                    OddsCollector().get_odds("soccer_epl")
                with self.assertRaisesRegex(MissingApiCredentials, FOOTBALL_DATA_KEY_ENV):
                    FixtureCollector().get_matches("2026-12-06")
                urlopen.assert_not_called()
        finally:
            self._restore_api_env(saved)

    def test_backtest_scores_highest_probability_outcome(self) -> None:
        item = {
            "match": "Arsenal vs Liverpool",
            "prediction": {
                "outcomes": {"home": 0.55, "draw": 0.25, "away": 0.20},
                "top_scores": [["2-1", 0.12], ["1-0", 0.10], ["1-1", 0.09]],
                "confidence": "medium",
            },
        }
        hit = evaluate_prediction(item, {"winner": "HOME_TEAM", "score": "2-1"})
        miss = evaluate_prediction(item, {"winner": "AWAY_TEAM", "score": "0-4"})
        self.assertTrue(hit["hit_1x2"])
        self.assertTrue(hit["hit_score_top3"])
        self.assertFalse(miss["hit_1x2"])
        self.assertFalse(miss["hit_score_top3"])


class ConfigAndWorkflowTests(unittest.TestCase):
    def test_project_config_version_and_ignores_file_secrets(self) -> None:
        config = load_project_config()
        self.assertEqual(config["project"]["version"], "0.9.8")
        self.assertEqual(config["model"]["settings_file"], "configs/MODEL_settings_v0.9.8.json")
        self.assertIn("PL", config["leagues"]["priority"])
        self.assertAlmostEqual(config["model"]["common_score_strength"], 0.27)
        self.assertEqual(config["api"]["the_odds_api"]["key"], os.environ.get(ODDS_API_KEY_ENV, ""))
        self.assertEqual(
            config["api"]["football_data"]["key"],
            os.environ.get(FOOTBALL_DATA_KEY_ENV, ""),
        )
        planted = "super-" + "secret-value"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "api:\n"
                "  the_odds_api:\n"
                f"    key: {planted}\n"
                "    base_url: https://example.test\n",
                encoding="utf-8",
            )
            loaded = load_project_config(path)
        self.assertNotIn(planted, json.dumps(loaded))
        self.assertEqual(loaded["api"]["the_odds_api"]["base_url"], "https://example.test")
        yaml_text = (BASE_DIR / "config" / "config.yaml").read_text(encoding="utf-8")
        self.assertNotIn(planted, yaml_text)
        parsed = load_yaml_mapping(BASE_DIR / "config" / "config.yaml")
        self.assertNotIn("key", parsed["api"]["the_odds_api"])
        self.assertNotIn("key", parsed["api"]["football_data"])

    def test_scheduled_workflow_skips_without_secrets_and_calls_v098(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "0 0 * * *"', workflow)
        self.assertIn("python -m src.pipeline", workflow)
        self.assertIn("mode=skip", workflow)
        self.assertIn("github.event_name", workflow)
        self.assertIn("THE_ODDS_API_KEY", workflow)
        self.assertIn("FOOTBALL_DATA_API_KEY", workflow)
        self.assertIn("--offline", workflow)
        self.assertIn("python -m src.backtest.runner --sync-recent", workflow)
        self.assertNotIn("FOOTBALL_SCHEDULE_URL", workflow)
        self.assertNotIn("--recommend", workflow)
        self.assertNotIn("run_today", workflow)
        self.assertEqual(workflow.count("secrets."), 5)

    def test_operator_surface_has_one_daily_entry(self) -> None:
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("THE_ODDS_API_KEY=", example)
        self.assertIn("FOOTBALL_DATA_API_KEY=", example)
        for name in ("FOOTBALL_SCHEDULE_URL", "FOOTBALL_ODDS_URL", "FOOTBALL_API_TOKEN"):
            self.assertNotIn(name, example)
        retired = (
            "scripts/run_today.py",
            "scripts/fetch_live.py",
            "scripts/scan_params.py",
            "scripts/run_backtest.py",
            "scripts/run_backtest_report.py",
            "configs/params_v0941.json",
        )
        for relative in retired:
            self.assertFalse((ROOT / relative).exists(), relative)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        automation = (ROOT / "AUTOMATION.md").read_text(encoding="utf-8")
        for text in (readme, automation):
            self.assertIn("python -m src.pipeline", text)
            self.assertNotIn("scripts/run_today.py", text)
            self.assertNotIn("scripts/run_backtest.py", text)
            self.assertNotIn("scripts/fetch_live.py", text)
            self.assertNotIn("scripts/scan_params.py", text)
            self.assertNotIn("params_v0941.json", text)
        for name in ("FOOTBALL_SCHEDULE_URL", "FOOTBALL_ODDS_URL", "FOOTBALL_API_TOKEN"):
            self.assertNotIn(name, readme)
        daily = (ROOT / "run_daily.sh").read_text(encoding="utf-8")
        self.assertIn("python -m src.pipeline", daily)
        self.assertIn(
            "Skipping live pipeline: THE_ODDS_API_KEY or FOOTBALL_DATA_API_KEY is unset.",
            daily,
        )
        self.assertIn("python -m src.backtest.runner", daily)

    def test_tree_has_no_embedded_credential_assignments(self) -> None:
        forbidden = ("super-" + "secret-value", "sk_" + "live_", "AK" + "IA", "api" + "Key=")
        scanned = 0
        for path in ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in {".git", "__pycache__", ".venv"} for part in path.parts):
                continue
            if path.suffix.lower() not in {".py", ".yml", ".yaml", ".md", ".json", ".sh", ".txt", ".example"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            scanned += 1
            for token in forbidden:
                self.assertNotIn(token, text, msg=str(path))
        self.assertGreater(scanned, 20)


if __name__ == "__main__":
    unittest.main()
