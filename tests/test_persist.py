"""Daily outputs survive the Actions runner and stay visible to the next run."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

from src.backtest.runner import iso_week_id, main as runner_main, run_backtest_for_date, sync_dates
from src.persist import (
    BOT_EMAIL,
    MAX_BYTES,
    PersistError,
    build_push_args,
    commit_outputs,
    flatten_report_handoff,
    is_allowed_relative,
    main,
    secret_label,
)
from src.persist import _push_head
from src.runtime_config import FOOTBALL_DATA_KEY_ENV

ROOT = Path(__file__).resolve().parents[1]
SECRET_VALUE = "not-a-real-credential"


class PersistTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        self._previous_root = os.environ.get("FOOTBALL_DATA_ROOT")
        self._previous_key = os.environ.get(FOOTBALL_DATA_KEY_ENV)
        self._previous_event = os.environ.get("GITHUB_EVENT_NAME")
        self._previous_source = os.environ.get("DATA_SOURCE")
        os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        os.environ.pop("GITHUB_EVENT_NAME", None)
        os.environ["DATA_SOURCE"] = "keys"
        self._git("init", "-b", "main")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        self._git("commit", "--allow-empty", "-m", "init")

    def tearDown(self) -> None:
        if self._previous_root is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous_root
        if self._previous_key is None:
            os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        else:
            os.environ[FOOTBALL_DATA_KEY_ENV] = self._previous_key
        if self._previous_event is None:
            os.environ.pop("GITHUB_EVENT_NAME", None)
        else:
            os.environ["GITHUB_EVENT_NAME"] = self._previous_event
        if self._previous_source is None:
            os.environ.pop("DATA_SOURCE", None)
        else:
            os.environ["DATA_SOURCE"] = self._previous_source
        self._tmp.cleanup()

    def test_allowlist_is_only_result_report_and_backtest_files(self) -> None:
        self.assertTrue(is_allowed_relative("data/results/2026-12-06.json"))
        self.assertTrue(is_allowed_relative("data/reports/report_2026-12-06.json"))
        self.assertTrue(is_allowed_relative("data/reports/report_2026-12-06.md"))
        self.assertTrue(is_allowed_relative("data/reports/push_2026-12-06.txt"))
        self.assertTrue(is_allowed_relative("data/reports/backtest_2026-12-06.json"))
        self.assertTrue(is_allowed_relative("data/reports/weekly_summary_2026-W49.md"))
        self.assertTrue(is_allowed_relative("data/raw/2026-12-06/results_override.json"))
        self.assertTrue(is_allowed_relative("data/raw/2026-12-06/injury_override_Arsenal_vs_Liverpool.json"))
        self.assertTrue(is_allowed_relative("data/raw/2026-12-06/injury_override_阿尔韦斯_vs_西班牙人.json"))
        self.assertFalse(is_allowed_relative("data/reports/report_2026-12-06_rerun.json"))
        self.assertFalse(is_allowed_relative("data/reports/backtest_summary_2026-12-06.md"))
        self.assertFalse(is_allowed_relative("data/reports/review_2026-12-06_two_month_proxy.md"))
        self.assertFalse(is_allowed_relative("data/raw/2026-12-06/odds.json"))
        self.assertFalse(is_allowed_relative("data/raw/2026-12-06/fixtures.json"))
        self.assertFalse(is_allowed_relative("data/raw/2026-12-06/injury_Arsenal_vs_Liverpool.json"))
        self.assertFalse(is_allowed_relative("data/raw/2026-12-06/extra/results_override.json"))
        self.assertFalse(is_allowed_relative("config/config.local.yaml"))
        self.assertFalse(is_allowed_relative("config/config.yaml"))
        self.assertFalse(is_allowed_relative("data/logs/pipeline_2026-12-06.log"))
        self.assertFalse(is_allowed_relative(".env"))
        self.assertFalse(is_allowed_relative("handoff/report_2026-12-06.json"))

    def test_tracked_daily_outputs_do_not_assign_secrets(self) -> None:
        for path in (ROOT / "data" / "results").glob("*.json"):
            rel = f"data/results/{path.name}"
            if is_allowed_relative(rel):
                self.assertIsNone(secret_label(path.read_text(encoding="utf-8")))
        reports = ROOT / "data" / "reports"
        for path in reports.iterdir():
            rel = f"data/reports/{path.name}"
            if path.is_file() and is_allowed_relative(rel):
                self.assertIsNone(secret_label(path.read_text(encoding="utf-8")), rel)

    def test_push_args_are_not_a_force_push(self) -> None:
        args = build_push_args("main")
        self.assertEqual(args, ["git", "push", "origin", "HEAD:main"])
        self.assertNotIn("--force", args)
        self.assertNotIn("-f", args)
        self.assertFalse(any(part.startswith("+") for part in args))
        for unsafe in ("--force", "+main", "main --force", "HEAD:main", "../main", "-main"):
            with self.assertRaises(PersistError):
                build_push_args(unsafe)
        source = (ROOT / "src" / "persist.py").read_text(encoding="utf-8")
        self.assertNotIn("git push --force", source)
        self.assertNotIn('push", "--force"', source)
        self.assertNotIn("+HEAD", source)
        self.assertNotIn("git add .", source)
        self.assertNotIn("git add -A", source)

    def test_push_failure_does_not_echo_credentials(self) -> None:
        calls: list[list[str]] = []

        def fake_git(repo, args, check=True):
            del repo, check
            calls.append(list(args))
            stderr = (
                "failed to push some refs to "
                f"'https://x-access-token:{SECRET_VALUE}@github.com/example/repo.git'"
            )
            return subprocess.CompletedProcess(args, 1, "", stderr)

        with patch("src.persist._git", side_effect=fake_git):
            with self.assertRaises(PersistError) as caught:
                _push_head(self.repo, "main")
        message = str(caught.exception)
        self.assertNotIn(SECRET_VALUE, message)
        self.assertIn("rebase failed", message)
        self.assertIn(["pull", "--rebase", "--autostash", "origin", "main"], calls)
        self.assertNotIn("--force", str(calls))

    def test_timestamp_only_refresh_is_not_committed(self) -> None:
        original = {
            "date": "2026-12-08",
            "updated_at": "2026-12-08T00:00:00+00:00",
            "matches": [{"score": "1-0"}],
        }
        self._write("data/results/2026-12-08.json", json.dumps(original))
        weekly = "# 周度回测 2026-W50\n\n生成时间: 2026-12-08T00:00:00+00:00\n终场样本: n=1\n"
        self._write("data/reports/weekly_summary_2026-W50.md", weekly)
        backtest = {"date": "2026-12-08", "generated_at": "2026-12-08T00:00:00+00:00", "evaluated": 1}
        self._write("data/reports/backtest_2026-12-08.json", json.dumps(backtest))
        self._git("add", "--", "data/results/2026-12-08.json", "data/reports/weekly_summary_2026-W50.md", "data/reports/backtest_2026-12-08.json")
        self._git("commit", "-m", "seed")
        original["updated_at"] = "2026-12-09T01:02:03+00:00"
        backtest["generated_at"] = "2026-12-09T01:02:03+00:00"
        self._write("data/results/2026-12-08.json", json.dumps(original))
        self._write("data/reports/backtest_2026-12-08.json", json.dumps(backtest))
        self._write(
            "data/reports/weekly_summary_2026-W50.md",
            weekly.replace("2026-12-08T00:00:00+00:00", "2026-12-09T01:02:03+00:00"),
        )
        result = commit_outputs(self.repo, day="2026-12-09")
        self.assertFalse(result.committed)
        self.assertFalse(result.pushed)
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "2")
        stored = json.loads((self.repo / "data/results/2026-12-08.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["updated_at"], "2026-12-08T00:00:00+00:00")

    def test_real_change_commits_only_allowlisted_paths(self) -> None:
        self._write(
            "data/results/2026-12-08.json",
            json.dumps({"date": "2026-12-08", "updated_at": "t1", "matches": [{"score": "1-0"}]}),
        )
        self._write(".env", f"THE_ODDS_API_KEY={SECRET_VALUE}\n")
        self._write("data/logs/pipeline_2026-12-08.log", "pipeline log")
        self._write("data/raw/2026-12-08/odds.json", "{}")
        self._write("data/reports/report_2026-12-08_rerun.json", "{}")
        self._write("src/notes.py", "x = 1\n")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["commit", "--repo", str(self.repo), "--day", "2026-12-08"])
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(code, 0)
        self.assertNotIn(SECRET_VALUE, combined)
        self.assertIn("data/results/2026-12-08.json", combined)
        names = self._git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD")
        self.assertEqual(names.split(), ["data/results/2026-12-08.json"])
        self.assertIn("Day: 2026-12-08", self._git("log", "-1", "--format=%B"))
        self.assertEqual(self._git("log", "-1", "--format=%ae").strip(), BOT_EMAIL)
        self.assertNotIn(".env", names)

    def test_secret_label_reports_the_name_only(self) -> None:
        self.assertEqual(secret_label(f"THE_ODDS_API_KEY={SECRET_VALUE}"), "THE_ODDS_API_KEY")
        self.assertEqual(
            secret_label(json.dumps({"FOOTBALL_DATA_API_KEY": SECRET_VALUE})),
            "FOOTBALL_DATA_API_KEY",
        )
        self.assertIsNone(secret_label("Set THE_ODDS_API_KEY in the environment"))
        self.assertIsNone(secret_label('{"THE_ODDS_API_KEY": null}'))
        self.assertEqual(secret_label(f"X-Auth-Token: {SECRET_VALUE}"), "X-Auth-Token")

    def test_secret_assignment_refuses_the_commit_without_printing_the_value(self) -> None:
        self._write(
            "data/results/2026-12-08.json",
            json.dumps({"THE_ODDS_API_KEY": SECRET_VALUE, "matches": []}),
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["commit", "--repo", str(self.repo)])
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(code, 1)
        self.assertNotIn(SECRET_VALUE, combined)
        self.assertIn("THE_ODDS_API_KEY", combined)
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "1")
        query_name = "api" + "Key"
        self._write(
            "data/reports/report_2026-12-08.md",
            f"Request failed: https://example.test/odds?{query_name}={SECRET_VALUE}\n",
        )
        self._write("data/results/2026-12-08.json", json.dumps({"date": "2026-12-08", "matches": []}))
        self._write("data/reports/push_2026-12-08.txt", "local copy\n")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["commit", "--repo", str(self.repo)])
        self.assertEqual(code, 1)
        self.assertNotIn(SECRET_VALUE, stderr.getvalue())
        self.assertIn("apiKey", stderr.getvalue())
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "1")

    def test_oversized_allowlisted_file_is_refused(self) -> None:
        self._write("data/reports/push_2026-12-08.txt", "x" * (MAX_BYTES + 1))
        with self.assertRaises(PersistError) as caught:
            commit_outputs(self.repo)
        self.assertNotIn("x" * 40, str(caught.exception))
        self.assertIn("exceeds", str(caught.exception))
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "1")

    def test_same_run_report_is_scored_and_visible_to_the_next_checkout(self) -> None:
        day = "2026-12-08"
        week = iso_week_id(date.fromisoformat(day))
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.repo / "data")
        self._write(
            f"data/reports/report_{day}.json",
            json.dumps(
                {
                    "date": day,
                    "generated_at": "2026-12-08T00:00:00+00:00",
                    "predictions": [
                        {
                            "match": "Arsenal vs Liverpool",
                            "prediction": {
                                "outcomes": {"home": 0.2, "draw": 0.2, "away": 0.6},
                                "top_scores": [["0-1", 0.1]],
                            },
                        }
                    ],
                }
            ),
        )
        self._write(
            f"data/raw/{day}/results_override.json",
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Arsenal",
                            "away": "Liverpool",
                            "score": "0-1",
                            "competition": "PL",
                        }
                    ]
                }
            ),
        )
        bare = self._bare_origin()
        with patch("urllib.request.urlopen") as urlopen:
            payload = sync_dates([day], network=True)
            urlopen.assert_not_called()
        self.assertTrue(payload["api_skipped"])
        scored = next(item for item in payload["backtests"] if item["date"] == day)
        self.assertEqual(scored["evaluated"], 1)
        self.assertEqual(scored["hit_1x2"], 1)
        result = commit_outputs(self.repo, push_ref="main", day=day)
        self.assertTrue(result.committed)
        self.assertTrue(result.pushed)
        self.assertIn(f"data/reports/report_{day}.json", result.paths)
        self.assertIn(f"data/results/{day}.json", result.paths)
        self.assertIn(f"data/reports/backtest_{day}.json", result.paths)
        self.assertIn(f"data/reports/weekly_summary_{week}.md", result.paths)
        self.assertIn(f"data/raw/{day}/results_override.json", result.paths)
        self.assertFalse(any(path.endswith("/odds.json") or path.endswith("/fixtures.json") for path in result.paths))
        clone = Path(self._tmp.name) / "next-day"
        self._git("clone", str(bare), str(clone), cwd=Path(self._tmp.name))
        os.environ["FOOTBALL_DATA_ROOT"] = str(clone / "data")
        visible = run_backtest_for_date(day)
        self.assertEqual(visible["evaluated"], 1)
        self.assertEqual(visible["hit_1x2"], 1)
        self.assertEqual(visible["evaluations"][0]["actual_score"], "0-1")

    def test_skipped_analyze_still_persists_a_results_refresh(self) -> None:
        day = "2026-12-08"
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.repo / "data")
        self._write(
            f"data/reports/report_{day}.json",
            json.dumps(
                {
                    "predictions": [
                        {
                            "match": "Arsenal vs Liverpool",
                            "prediction": {
                                "outcomes": {"home": 0.7, "draw": 0.2, "away": 0.1},
                                "top_scores": [["1-0", 0.2]],
                            },
                        }
                    ]
                }
            ),
        )
        self._git("add", "--", f"data/reports/report_{day}.json")
        self._git("commit", "-m", "existing report")
        self._write(
            f"data/raw/{day}/results_override.json",
            json.dumps(
                {"matches": [{"home": "Arsenal", "away": "Liverpool", "score": "1-0", "competition": "PL"}]}
            ),
        )
        bare = self._bare_origin()
        with patch("urllib.request.urlopen") as urlopen:
            code = runner_main(["--sync", "--date", day])
            urlopen.assert_not_called()
        self.assertEqual(code, 0)
        result = commit_outputs(self.repo, push_ref="main", day=day)
        self.assertTrue(result.pushed)
        self.assertIn(f"data/results/{day}.json", result.paths)
        self.assertIn(f"data/reports/backtest_{day}.json", result.paths)
        self.assertNotIn(f"data/reports/report_{day}.json", result.paths)
        self.assertIn(f"data/raw/{day}/results_override.json", result.paths)
        self.assertFalse(any(path.endswith("/odds.json") for path in result.paths))
        clone = Path(self._tmp.name) / "next-day"
        self._git("clone", str(bare), str(clone), cwd=Path(self._tmp.name))
        stored = json.loads((clone / "data" / "results" / f"{day}.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["matches"][0]["score"], "1-0")
        with patch("urllib.request.urlopen") as urlopen:
            again = commit_outputs(self.repo, push_ref="main")
            urlopen.assert_not_called()
        self.assertFalse(again.committed)

    def test_non_fast_forward_retries_with_rebase_and_without_force(self) -> None:
        bare = self._bare_origin()
        other = Path(self._tmp.name) / "other"
        self._git("clone", str(bare), str(other), cwd=Path(self._tmp.name))
        self._git("config", "user.email", "test@example.com", cwd=other)
        self._git("config", "user.name", "Test", cwd=other)
        self._write(
            "data/results/2026-12-08.json",
            json.dumps({"date": "2026-12-08", "updated_at": "t1", "matches": [{"score": "1-0"}]}),
        )
        first = commit_outputs(self.repo, push_ref="main")
        self.assertTrue(first.pushed)
        target = other / "data/results/2026-12-09.json"
        target.parent.mkdir(parents=True)
        target.write_text(
            json.dumps({"date": "2026-12-09", "updated_at": "t1", "matches": [{"score": "0-2"}]}),
            encoding="utf-8",
        )
        second = commit_outputs(other, push_ref="main")
        self.assertTrue(second.pushed)
        self.assertEqual(second.paths, ("data/results/2026-12-09.json",))
        check = Path(self._tmp.name) / "check"
        self._git("clone", str(bare), str(check), cwd=Path(self._tmp.name))
        self.assertTrue((check / "data/results/2026-12-08.json").is_file())
        self.assertTrue((check / "data/results/2026-12-09.json").is_file())

    def test_cli_refuses_to_push_from_a_pull_request_event(self) -> None:
        self._write(
            "data/results/2026-12-08.json",
            json.dumps({"date": "2026-12-08", "matches": [{"score": "1-0"}]}),
        )
        os.environ["GITHUB_EVENT_NAME"] = "pull_request"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["commit", "--repo", str(self.repo), "--push-ref", "main"])
        self.assertEqual(code, 1)
        self.assertIn("pull_request", stderr.getvalue())
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "1")

    def test_flatten_handoff_promotes_report_files_only(self) -> None:
        nested = self.repo / "data" / "reports" / "handoff"
        nested.mkdir(parents=True)
        (nested / "report_2026-12-08.json").write_text("{}\n", encoding="utf-8")
        (nested / "push_2026-12-08.txt").write_text("copy\n", encoding="utf-8")
        moved = flatten_report_handoff(self.repo)
        self.assertEqual(
            moved,
            ["data/reports/push_2026-12-08.txt", "data/reports/report_2026-12-08.json"],
        )
        self.assertFalse(nested.exists())
        self.assertEqual((self.repo / "data/reports/report_2026-12-08.json").read_text(encoding="utf-8"), "{}\n")
        self.assertEqual(flatten_report_handoff(self.repo), [])
        nested.mkdir()
        (nested / "odds.json").write_text("{}\n", encoding="utf-8")
        with self.assertRaises(PersistError):
            flatten_report_handoff(self.repo)
        self.assertTrue((nested / "odds.json").is_file())

    def test_workflow_hands_reports_to_results_and_commits_them(self) -> None:
        text = (ROOT / ".github/workflows/daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertNotIn("--force", text)
        self.assertIn("contents: write", text)
        self.assertIn("cancel-in-progress: true", text)
        self.assertNotIn("cancel-in-progress: false", text)
        self.assertIn("python -m src.daily_slot", text)
        analyze, results = text.split("\n  results:\n", 1)
        self.assertIn("needs: analyze", results)
        self.assertIn("!cancelled()", results)
        self.assertIn("actions/download-artifact@v4", results)
        self.assertIn("python -m src.persist flatten-handoff", results)
        self.assertIn("python -m src.backtest.runner", results)
        self.assertIn("python -m src.persist commit", results)
        collect = results.split("- name: Collect final scores", 1)[1].split("\n      - name:", 1)[0]
        persist = results.split("- name: Persist results", 1)[1].split("\n      - name:", 1)[0]
        self.assertNotIn("if:", collect)
        self.assertNotIn("mode != 'skip'", persist)
        self.assertIn("mode != 'skip'", analyze)
        self.assertLess(analyze.find("python -m src.pipeline"), analyze.find("Stage report handoff"))
        self.assertLess(results.find("Download same-run reports"), results.find("python -m src.backtest.runner"))
        self.assertLess(results.find("python -m src.backtest.runner"), results.find("python -m src.persist commit"))
        script = (ROOT / "run_daily.sh").read_text(encoding="utf-8")
        self.assertLess(script.find("python -m src.pipeline"), script.find("python -m src.backtest.runner"))
        self.assertLess(
            script.find("python -m src.backtest.runner"),
            script.rfind("python -m src.persist commit"),
        )
        self.assertNotIn("--push-ref", script)

    def test_overrides_commit_and_local_config_does_not(self) -> None:
        self._write(
            "data/raw/2026-12-08/results_override.json",
            json.dumps({"matches": [{"home": "A", "away": "B", "score": "1-0"}]}),
        )
        self._write(
            "data/raw/2026-12-08/injury_override_A_vs_B.json",
            json.dumps({"status": "override", "home": {}, "away": {}}),
        )
        self._write("data/raw/2026-12-08/odds.json", "{}")
        self._write("config/config.local.yaml", "data_source: public\n")
        code = main(["commit", "--repo", str(self.repo), "--day", "2026-12-08"])
        self.assertEqual(code, 0)
        names = self._git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split()
        self.assertEqual(
            sorted(names),
            [
                "data/raw/2026-12-08/injury_override_A_vs_B.json",
                "data/raw/2026-12-08/results_override.json",
            ],
        )

    def test_secret_in_an_override_file_is_refused(self) -> None:
        self._write(
            "data/raw/2026-12-08/results_override.json",
            json.dumps({"THE_ODDS_API_KEY": SECRET_VALUE, "matches": []}),
        )
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["commit", "--repo", str(self.repo)])
        self.assertEqual(code, 1)
        self.assertNotIn(SECRET_VALUE, stderr.getvalue())
        self.assertIn("THE_ODDS_API_KEY", stderr.getvalue())
        self.assertEqual(self._git("rev-list", "--count", "HEAD").strip(), "1")

    def test_older_pushed_run_does_not_replace_a_newer_report(self) -> None:
        day = "2026-12-08"
        rel = f"data/reports/report_{day}.json"
        bare = self._bare_origin()
        other = Path(self._tmp.name) / "older"
        self._git("clone", str(bare), str(other), cwd=Path(self._tmp.name))
        self._git("config", "user.email", "test@example.com", cwd=other)
        self._git("config", "user.name", "Test", cwd=other)
        self._write(
            rel,
            json.dumps(
                {
                    "date": day,
                    "run_started_at": "2026-12-08T08:00:00+00:00",
                    "marker": "newer",
                    "predictions": [{"match": "Arsenal vs Liverpool"}],
                }
            ),
        )
        first = commit_outputs(self.repo, push_ref="main", day=day)
        self.assertTrue(first.pushed)
        older = other / rel
        older.parent.mkdir(parents=True, exist_ok=True)
        older.write_text(
            json.dumps(
                {
                    "date": day,
                    "run_started_at": "2026-12-08T07:00:00+00:00",
                    "marker": "older",
                    "predictions": [],
                }
            ),
            encoding="utf-8",
        )
        second = commit_outputs(other, push_ref="main", day=day)
        self.assertFalse(second.committed)
        check = Path(self._tmp.name) / "after-newer"
        self._git("clone", str(bare), str(check), cwd=Path(self._tmp.name))
        stored = json.loads((check / rel).read_text(encoding="utf-8"))
        self.assertEqual(stored["marker"], "newer")

    def test_newer_pushed_run_still_replaces_an_older_report(self) -> None:
        day = "2026-12-08"
        rel = f"data/reports/report_{day}.json"
        bare = self._bare_origin()
        other = Path(self._tmp.name) / "newer"
        self._git("clone", str(bare), str(other), cwd=Path(self._tmp.name))
        self._git("config", "user.email", "test@example.com", cwd=other)
        self._git("config", "user.name", "Test", cwd=other)
        self._write(
            rel,
            json.dumps(
                {
                    "date": day,
                    "run_started_at": "2026-12-08T07:00:00+00:00",
                    "marker": "older",
                    "predictions": [],
                }
            ),
        )
        first = commit_outputs(self.repo, push_ref="main", day=day)
        self.assertTrue(first.pushed)
        newer = other / rel
        newer.parent.mkdir(parents=True, exist_ok=True)
        newer.write_text(
            json.dumps(
                {
                    "date": day,
                    "run_started_at": "2026-12-08T08:00:00+00:00",
                    "marker": "newer",
                    "predictions": [{"match": "Arsenal vs Liverpool"}],
                }
            ),
            encoding="utf-8",
        )
        second = commit_outputs(other, push_ref="main", day=day)
        self.assertTrue(second.pushed)
        self.assertEqual(second.paths, (rel,))
        check = Path(self._tmp.name) / "after-replaced"
        self._git("clone", str(bare), str(check), cwd=Path(self._tmp.name))
        stored = json.loads((check / rel).read_text(encoding="utf-8"))
        self.assertEqual(stored["marker"], "newer")

    def _write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise AssertionError(f"git {args[0]} failed\n{proc.stderr}\n{proc.stdout}")
        return proc.stdout

    def _bare_origin(self) -> Path:
        bare = Path(self._tmp.name) / "origin.git"
        init = subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(bare)],
            check=False,
            capture_output=True,
            text=True,
        )
        if init.returncode != 0:
            raise AssertionError(init.stderr)
        self._git("remote", "add", "origin", str(bare))
        self._git("push", "origin", "HEAD:main")
        return bare


if __name__ == "__main__":
    unittest.main()
