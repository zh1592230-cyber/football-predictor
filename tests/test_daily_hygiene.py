"""Schedule date, report overwrite guards, local config, and retired adapter."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.backtest.runner import update_weekly_summary, write_backtest
from src.config import DEFAULT_PARAMS, load_params, save_params
from src.daily_slot import intended_daily_date, keep_existing_run, main as slot_main, parse_run_started
from src.data.results_collector import save_results
from src.pipeline import run_pipeline
from src.runtime_config import load_project_config


ROOT = Path(__file__).resolve().parents[1]
BEIJING = timezone(timedelta(hours=8))


class DailySlotTests(unittest.TestCase):
    def test_schedule_uses_the_queued_beijing_date(self) -> None:
        late_clock = datetime(2026, 12, 8, 1, 30, tzinfo=BEIJING)
        queued = datetime(2026, 12, 7, 0, 5, tzinfo=timezone.utc)
        self.assertEqual(
            intended_daily_date(late_clock, event="schedule", scheduled_at=queued),
            "2026-12-07",
        )

    def test_schedule_without_a_queue_time_uses_the_0800_slot(self) -> None:
        before_slot = datetime(2026, 12, 8, 1, 30, tzinfo=BEIJING)
        after_slot = datetime(2026, 12, 8, 9, 0, tzinfo=BEIJING)
        self.assertEqual(intended_daily_date(before_slot, event="schedule"), "2026-12-07")
        self.assertEqual(intended_daily_date(after_slot, event="schedule"), "2026-12-08")

    def test_manual_run_uses_the_beijing_calendar_day(self) -> None:
        early = datetime(2026, 12, 8, 1, 30, tzinfo=BEIJING)
        self.assertEqual(intended_daily_date(early, event="manual"), "2026-12-08")
        self.assertEqual(intended_daily_date(early, event="workflow_dispatch"), "2026-12-08")

    def test_explicit_date_wins(self) -> None:
        early = datetime(2026, 12, 8, 1, 30, tzinfo=BEIJING)
        self.assertEqual(
            intended_daily_date(early, event="schedule", explicit="2026-11-02"),
            "2026-11-02",
        )

    def test_cli_prints_the_queued_date(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = slot_main(["--event", "schedule", "--scheduled-at", "2026-12-07T00:05:00Z"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().strip(), "2026-12-07")
        self.assertEqual(slot_main(["--date", "not-a-date"]), 2)

    def test_keep_existing_run_only_when_the_stored_stamp_is_later(self) -> None:
        older = parse_run_started("2026-12-08T07:00:00Z")
        newer = parse_run_started("2026-12-08T08:00:00Z")
        self.assertTrue(keep_existing_run(newer, older))
        self.assertFalse(keep_existing_run(older, newer))
        self.assertFalse(keep_existing_run(None, newer))
        self.assertFalse(keep_existing_run(newer, None))


class ReportGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._previous_root = os.environ.get("FOOTBALL_DATA_ROOT")
        self._previous_started = os.environ.get("DAILY_RUN_STARTED_AT")
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.root)

    def tearDown(self) -> None:
        if self._previous_root is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous_root
        if self._previous_started is None:
            os.environ.pop("DAILY_RUN_STARTED_AT", None)
        else:
            os.environ["DAILY_RUN_STARTED_AT"] = self._previous_started
        self._tmp.cleanup()

    def test_older_backtest_write_keeps_the_date_stamped_file(self) -> None:
        path = self.root / "reports" / "backtest_2026-12-08.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "date": "2026-12-08",
                    "run_started_at": "2026-12-08T12:00:00+00:00",
                    "evaluated": 3,
                    "marker": "newer",
                }
            ),
            encoding="utf-8",
        )
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-08T09:00:00Z"
        write_backtest({"date": "2026-12-08", "evaluated": 1, "marker": "older"})
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["marker"], "newer")
        self.assertEqual(list(path.parent.glob("backtest_2026-12-08*.json")), [path])
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-08T13:00:00Z"
        write_backtest({"date": "2026-12-08", "evaluated": 4, "marker": "replaced"})
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["marker"], "replaced")
        self.assertEqual(stored["run_started_at"][:13], "2026-12-08T13")

    def test_older_results_write_keeps_the_newer_file(self) -> None:
        path = self.root / "results" / "2026-12-08.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "date": "2026-12-08",
                    "run_started_at": "2026-12-08T12:00:00+00:00",
                    "matches": [{"score": "2-0"}],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-08T07:00:00Z"
        save_results("2026-12-08", [{"score": "0-1"}])
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["matches"][0]["score"], "2-0")

    def test_older_weekly_summary_is_not_rewritten(self) -> None:
        path = self.root / "reports" / "weekly_summary_2026-W50.md"
        path.parent.mkdir(parents=True)
        text = "# 周度回测 2026-W50\n\nrun_started_at: 2026-12-08T12:00:00+00:00\nmarker: keep\n"
        path.write_text(text, encoding="utf-8")
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-08T01:00:00Z"
        update_weekly_summary("2026-W50")
        self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_pipeline_keeps_a_newer_date_stamped_report(self) -> None:
        day = "2026-12-06"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "fixtures.json").write_text(
            json.dumps(
                {
                    "target_date": day,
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
            ),
            encoding="utf-8",
        )
        (raw / "odds.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home_team": "Arsenal",
                            "away_team": "Liverpool",
                            "implied_probs": {"home": 0.45, "draw": 0.27, "away": 0.28},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        report_path = self.root / "reports" / f"report_{day}.json"
        report_path.parent.mkdir(parents=True)
        original = {
            "date": day,
            "run_started_at": "2026-12-06T12:00:00+00:00",
            "marker": "newer",
            "predictions": [{"match": "Arsenal vs Liverpool"}],
        }
        report_path.write_text(json.dumps(original), encoding="utf-8")
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-06T08:00:00Z"
        with patch("urllib.request.urlopen") as urlopen:
            returned = run_pipeline(day, save_report=True, offline=True)
            urlopen.assert_not_called()
        self.assertEqual(returned["marker"], "newer")
        self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["marker"], "newer")
        self.assertFalse(list((self.root / "reports").glob(f"report_{day}_*.json")))
        os.environ["DAILY_RUN_STARTED_AT"] = "2026-12-06T13:00:00Z"
        with patch("urllib.request.urlopen") as urlopen:
            replaced = run_pipeline(day, save_report=True, offline=True)
            urlopen.assert_not_called()
        self.assertEqual(replaced["model_version"], "0.9.8")
        stored = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["model_version"], "0.9.8")
        self.assertEqual(report_path.name, f"report_{day}.json")
        self.assertFalse(list((self.root / "reports").glob(f"report_{day}_*.json")))


class LocalConfigAndLegacyTests(unittest.TestCase):
    def test_local_config_overrides_non_secrets_and_is_gitignored(self) -> None:
        planted = "super-" + "secret-value"
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory) / "config.local.yaml"
            local.write_text(
                "data_source: public\n"
                "pipeline:\n"
                "  max_fixtures: 2\n"
                "api:\n"
                "  the_odds_api:\n"
                f"    key: {planted}\n",
                encoding="utf-8",
            )
            loaded = load_project_config(ROOT / "config" / "config.yaml", local)
        self.assertEqual(loaded["data_source"], "public")
        self.assertEqual(loaded["pipeline"]["max_fixtures"], 2)
        self.assertNotIn(planted, json.dumps(loaded))
        self.assertNotEqual(loaded["api"]["the_odds_api"]["key"], planted)
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", "config/config.local.yaml"],
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(ignored.returncode, 0)
        workflow = (ROOT / ".github" / "workflows" / "daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "0 0 * * *"', workflow)
        self.assertIn("cancel-in-progress: true", workflow)
        self.assertIn("python -m src.daily_slot", workflow)
        self.assertIn("report_${DAY}.json", workflow)

    def test_retired_parameter_file_is_not_the_live_model(self) -> None:
        path = ROOT / "configs" / "params_v0941.json"
        self.assertFalse(path.exists())
        path.write_text(json.dumps({"lambda_shrink": 0.1}), encoding="utf-8")
        try:
            params = load_params()
            self.assertEqual(params["lambda_shrink"], 0.81)
            self.assertEqual(params["lambda_shrink"], DEFAULT_PARAMS["lambda_shrink"])
            with self.assertRaises(ValueError):
                save_params({"lambda_shrink": 0.2})
            self.assertIn("0.1", path.read_text(encoding="utf-8"))
            self.assertFalse((ROOT / "configs" / "params_v0941.json").read_text(encoding="utf-8").find('"lambda_shrink": 0.2') >= 0)
        finally:
            path.unlink(missing_ok=True)
        self.assertFalse(path.exists())

    def test_retired_adapter_is_not_a_daily_entry(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "src.model.predict"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("src.pipeline", proc.stderr)
        schedule = (ROOT / "src" / "data" / "schedule.py").read_text(encoding="utf-8")
        self.assertNotIn("0.9.41", schedule)
        config = (ROOT / "config" / "config.yaml").read_text(encoding="utf-8")
        self.assertNotIn("daily_run_hour", config)
        self.assertIn("Asia/Shanghai", config)


if __name__ == "__main__":
    unittest.main()
