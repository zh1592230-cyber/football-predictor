"""Snapshot refresh, manual import, injury provenance, and research-only reports."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from src.data.manual_import import load_manual_day, load_manual_slate
from src.data.public_http import PublicSourceError
from src.data.public_sporttery import body_sha256, load_calculator, snapshot_path, write_snapshot
from src.pipeline import run_pipeline
from src.runtime_config import RELEASE_VERSION, git_short_sha, warn_if_code_older_than_config
from src.utils import utc_now

ROOT = Path(__file__).resolve().parents[1]
CALCULATOR = json.loads(
    (ROOT / "tests" / "fixtures" / "public" / "sporttery_calculator.json").read_text(encoding="utf-8")
)
BANNED = ("推荐", "主推", "串关", "建议投注", "置信度", "投注")
_CONFIDENCE = re.compile(r"confidence", re.IGNORECASE)
_LEVEL = re.compile(r"\b(High|Medium|Low)\b")


def _load_refresh_script():
    path = ROOT / "scripts" / "refresh_jingcai_snapshot.py"
    spec = importlib.util.spec_from_file_location("refresh_jingcai_snapshot", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load refresh script")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _assert_research_only(text: str) -> None:
    for word in BANNED:
        if word in text:
            raise AssertionError(word)
    if _CONFIDENCE.search(text):
        raise AssertionError("confidence")
    if _LEVEL.search(text):
        raise AssertionError(_LEVEL.search(text).group(0))


class SnapshotRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._previous = os.environ.get("FOOTBALL_DATA_ROOT")
        os.environ["FOOTBALL_DATA_ROOT"] = self._tmp.name

    def tearDown(self) -> None:
        if self._previous is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous
        self._tmp.cleanup()

    def _transport(self, url, headers, timeout):
        self.assertIn("getMatchCalculator", url)
        return 200, json.dumps(CALCULATOR)

    def test_write_snapshot_records_time_url_and_hash(self) -> None:
        info = write_snapshot(transport=self._transport)
        document = json.loads(Path(info["path"]).read_text(encoding="utf-8"))
        self.assertEqual(document["source_url"], info["source_url"])
        self.assertIn("sporttery.cn", document["source_url"])
        self.assertTrue(document["fetched_at_utc"].endswith("Z"))
        self.assertIn("+08:00", document["fetched_at_beijing"])
        self.assertEqual(document["sha256"], body_sha256(document["body"]))
        self.assertEqual(info["sha256"], document["sha256"])

    def test_pipeline_reader_accepts_the_script_snapshot_inside_36h(self) -> None:
        write_snapshot(transport=self._transport)
        saved = json.loads(snapshot_path().read_text(encoding="utf-8"))
        saved["fetched_at"] = (utc_now() - timedelta(hours=30)).isoformat()
        snapshot_path().write_text(json.dumps(saved), encoding="utf-8")

        def blocked(url, headers, timeout):
            return 567, "<html>blocked</html>"

        payload, freshness = load_calculator("2026-06-19", transport=blocked, use_cache=False)
        self.assertEqual(freshness, "committed_snapshot")
        self.assertEqual(payload["errorCode"], "0")

    def test_bad_hash_is_not_a_usable_snapshot(self) -> None:
        write_snapshot(transport=self._transport)
        saved = json.loads(snapshot_path().read_text(encoding="utf-8"))
        saved["sha256"] = "0" * 64
        snapshot_path().write_text(json.dumps(saved), encoding="utf-8")

        def blocked(url, headers, timeout):
            return 567, "<html>blocked</html>"

        with self.assertRaises(PublicSourceError) as caught:
            load_calculator("2026-06-19", transport=blocked, use_cache=False)
        self.assertIn("no in-TTL jingcai snapshot", str(caught.exception))

    def test_script_uses_the_same_writer(self) -> None:
        module = _load_refresh_script()
        code = module.refresh(transport=self._transport, commit=False)
        self.assertEqual(code, 0)
        document = json.loads(snapshot_path().read_text(encoding="utf-8"))
        self.assertEqual(document["sha256"], body_sha256(CALCULATOR))
        workflow = (ROOT / ".github" / "workflows" / "refresh_jingcai_snapshot.yml").read_text(encoding="utf-8")
        script = (ROOT / "scripts" / "refresh_jingcai_snapshot.py").read_text(encoding="utf-8")
        self.assertIn("scripts/refresh_jingcai_snapshot.py", workflow)
        self.assertIn("write_snapshot", script)

    def test_commit_skips_a_file_that_assigns_a_credential(self) -> None:
        module = _load_refresh_script()
        repo = Path(self._tmp.name) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        target = repo / "jingcai_calculator.json"
        name = "THE_ODDS_API_KEY"
        target.write_text(json.dumps({name: "not-a-real-token"}), encoding="utf-8")
        code = module.commit_snapshot(repo, target, push=False)
        self.assertEqual(code, 2)
        log = subprocess.run(["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True)
        self.assertNotIn("snapshot", log.stdout)


class ManualAndReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env = {
            "FOOTBALL_DATA_ROOT": os.environ.get("FOOTBALL_DATA_ROOT"),
            "DATA_SOURCE": os.environ.get("DATA_SOURCE"),
        }
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.root)
        os.environ.pop("DATA_SOURCE", None)

    def tearDown(self) -> None:
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def _write_manual(self, day: str, *, market: str = "1x2", extra_odds: str = "", injury: bool = False, bad_row: bool = False) -> None:
        directory = self.root / "manual" / day
        directory.mkdir(parents=True)
        fixtures = (
            "home,away,utc_date,competition,status,source,captured_at\n"
            "Arsenal,Chelsea,2026-12-08T19:45:00Z,PL,TIMED,https://example.com/fix,2026-12-08T10:00:00+08:00\n"
        )
        if bad_row:
            fixtures += "OnlyHome,,,,,,\n"
        (directory / "fixtures.csv").write_text(fixtures, encoding="utf-8")
        odds = (
            "home,away,market,bookmaker,home_odds,draw_odds,away_odds,line,source,captured_at\n"
            f"Arsenal,Chelsea,{market},ExampleBook,1.90,3.40,4.10,,https://example.com/odds,2026-12-08T10:05:00+08:00\n"
        )
        if extra_odds:
            odds += extra_odds
        (directory / "odds.csv").write_text(odds, encoding="utf-8")
        if injury:
            payload = {
                "matches": [
                    {
                        "home": "Arsenal",
                        "away": "Chelsea",
                        "source": "https://example.com/news",
                        "captured_at": "2026-12-08T09:00:00+08:00",
                        "lambda_adjustment": {"home": -0.55, "away": 0.0},
                    }
                ]
            }
            (directory / "injuries.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_rows_without_provenance_are_rejected(self) -> None:
        day = "2026-12-08"
        self._write_manual(day, bad_row=True)
        directory = self.root / "manual" / day
        odds = (directory / "odds.csv").read_text(encoding="utf-8")
        odds += "Arsenal,Chelsea,1x2,ExampleBook,1.9,3.4,4.1,, ,2026-12-08T10:00:00+08:00\n"
        (directory / "odds.csv").write_text(odds, encoding="utf-8")
        loaded = load_manual_day(day)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        reasons = " ".join(issue.reason for issue in loaded.issues)
        self.assertIn("home and away", reasons)
        self.assertIn("source", reasons)
        self.assertEqual(len(loaded.fixtures), 1)

    def test_manual_source_labels_non_jingcai_odds_and_archives_them(self) -> None:
        day = "2026-12-08"
        self._write_manual(day, market="1x2", injury=True)
        os.environ["DATA_SOURCE"] = "manual"
        with patch("urllib.request.urlopen") as urlopen:
            report = run_pipeline(day, save_report=True)
            urlopen.assert_not_called()
        self.assertEqual(report["data_source"], "manual")
        self.assertEqual(report["predictions_count"], 1)
        item = report["predictions"][0]
        self.assertFalse(item["provenance"]["jingcai_odds"])
        self.assertEqual(item["provenance"]["odds_type"], "international_1x2")
        self.assertIn("不是竞彩SP", item["provenance"]["odds_label"])
        self.assertEqual(item["provenance"]["fixture_source"], "https://example.com/fix")
        self.assertEqual(item["provenance"]["bookmaker"], "ExampleBook")
        self.assertTrue(item["data_coverage"]["odds_present"])
        self.assertFalse(item["data_coverage"]["form_present"])
        self.assertFalse(item["data_coverage"]["history_present"])
        self.assertNotIn("confidence", item["prediction"])
        note = item["lambda_adjustment"]
        self.assertTrue(note["capped"])
        self.assertAlmostEqual(note["applied_delta"]["home"], -0.4)
        self.assertAlmostEqual(note["requested"]["home"], -0.55)
        self.assertEqual(note["source"], "https://example.com/news")
        archived = json.loads((self.root / "raw" / day / "manual_used.json").read_text(encoding="utf-8"))
        self.assertEqual(archived["fixtures"][0]["source"], "https://example.com/fix")
        self.assertTrue((self.root / "raw" / day / "fixtures.json").is_file())
        self.assertTrue((self.root / "raw" / day / "odds.json").is_file())
        markdown = (self.root / "reports" / f"report_{day}.md").read_text(encoding="utf-8")
        pushed = (self.root / "reports" / f"push_{day}.txt").read_text(encoding="utf-8")
        stored = (self.root / "reports" / f"report_{day}.json").read_text(encoding="utf-8")
        for text in (markdown, pushed, stored):
            _assert_research_only(text)
        self.assertIn("数据完整度", markdown)
        self.assertIn("非竞彩国际胜平负", markdown)
        self.assertIn("调整出处", markdown)
        self.assertIn("200", markdown)
        self.assertIn("https://example.com/news", markdown)
        self.assertEqual(report["pipeline_version"], RELEASE_VERSION)
        self.assertEqual(report["model_version"], RELEASE_VERSION)
        self.assertEqual(report["versions"]["source"], "src.runtime_config.RELEASE_VERSION")
        self.assertTrue(report["versions"]["aligned_with_config"])
        if git_short_sha():
            self.assertEqual(report["git_commit"], git_short_sha())
            self.assertIn(report["git_commit"], markdown)

    def test_jingcai_had_is_labeled_and_handicap_does_not_fill_1x2(self) -> None:
        day = "2026-12-09"
        directory = self.root / "manual" / day
        directory.mkdir(parents=True)
        (directory / "fixtures.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Arsenal",
                            "away": "Chelsea",
                            "source": "竞彩网",
                            "captured_at": "2026-12-09T08:00:00+08:00",
                            "competition": "PL",
                        },
                        {
                            "home": "Liverpool",
                            "away": "Everton",
                            "source": "竞彩网",
                            "captured_at": "2026-12-09T08:00:00+08:00",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        (directory / "odds.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Arsenal",
                            "away": "Chelsea",
                            "market": "had",
                            "bookmaker": "竞彩",
                            "home_odds": 1.80,
                            "draw_odds": 3.40,
                            "away_odds": 4.20,
                            "source": "https://www.sporttery.cn/",
                            "captured_at": "2026-12-09T08:05:00+08:00",
                        },
                        {
                            "home": "Liverpool",
                            "away": "Everton",
                            "market": "亚盘",
                            "bookmaker": "ExampleBook",
                            "home_odds": 1.90,
                            "away_odds": 1.95,
                            "line": "-0.5",
                            "source": "https://example.com/ah",
                            "captured_at": "2026-12-09T08:05:00+08:00",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        os.environ["DATA_SOURCE"] = "manual"
        report = run_pipeline(day, save_report=True)
        self.assertEqual(report["predictions_count"], 1)
        self.assertEqual(report["predictions"][0]["match"], "Arsenal vs Chelsea")
        self.assertTrue(report["predictions"][0]["provenance"]["jingcai_odds"])
        self.assertEqual(report["predictions"][0]["provenance"]["odds_type"], "jingcai_had")
        reasons = {row["match"]: row["reason"] for row in report["insufficient_data"]}
        self.assertEqual(reasons["Liverpool vs Everton"], "only_handicap_no_1x2")
        markdown = (self.root / "reports" / f"report_{day}.md").read_text(encoding="utf-8")
        self.assertIn("数据不足，不输出概率", markdown)
        self.assertIn("only_handicap_no_1x2", markdown)
        self.assertNotIn("Liverpool vs Everton", markdown.split("## Arsenal")[0].split("数据不足")[0])
        _assert_research_only(markdown)

    def test_auto_keeps_higher_priority_odds_and_fills_gaps(self) -> None:
        day = "2026-06-19"
        self._write_manual(day, market="1x2")
        # Rename the manual pair so it does not collide with the recorded calculator match.
        odds_path = self.root / "manual" / day / "odds.csv"
        fixture_path = self.root / "manual" / day / "fixtures.csv"
        odds_path.write_text(
            odds_path.read_text(encoding="utf-8").replace("Arsenal", "Ipswich").replace("Chelsea", "Hull"),
            encoding="utf-8",
        )
        fixture_path.write_text(
            fixture_path.read_text(encoding="utf-8").replace("Arsenal", "Ipswich").replace("Chelsea", "Hull"),
            encoding="utf-8",
        )
        os.environ["DATA_SOURCE"] = "auto"

        def transport(url, **kwargs):
            if "getMatchCalculator" not in url:
                raise AssertionError(url)
            return json.dumps(CALCULATOR)

        def history(**kwargs):
            return {"source": "missing", "matches": [], "match_count": 0, "leagues": [], "errors": []}

        with patch("src.data.public_sporttery.fetch_text", side_effect=transport), patch(
            "src.data.public_history.load_historical_matches",
            side_effect=history,
        ):
            report = run_pipeline(day)
        names = {item["match"] for item in report["predictions"]}
        self.assertIn("美国 vs 澳大利亚", names)
        self.assertNotIn("Ipswich vs Hull", names)
        by_name = {item["match"]: item for item in report["predictions"]}
        self.assertEqual(by_name["美国 vs 澳大利亚"]["odds_source"], "sporttery.cn")
        self.assertTrue(by_name["美国 vs 澳大利亚"]["provenance"]["jingcai_odds"])
        self.assertEqual(report["manual_import"]["added_fixtures"], 0)
        self.assertTrue(report["jingcai_only"])
        self.assertEqual(report["jingcai_scope"]["fixture_scope"], "jingcai")

    def test_override_without_provenance_is_rejected(self) -> None:
        day = "2026-12-10"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        fixtures = {
            "target_date": day,
            "count": 1,
            "matches": [
                {
                    "id": 1,
                    "utcDate": "2026-12-10T15:00:00Z",
                    "status": "TIMED",
                    "competition": {"code": "PL"},
                    "homeTeam": {"id": 1, "name": "Arsenal", "shortName": "Arsenal"},
                    "awayTeam": {"id": 2, "name": "Chelsea", "shortName": "Chelsea"},
                }
            ],
        }
        odds = {
            "matches": [
                {
                    "home_team": "Arsenal",
                    "away_team": "Chelsea",
                    "sport_key": "soccer_epl",
                    "implied_probs": {"home": 0.46, "draw": 0.27, "away": 0.27},
                    "bookmaker_count": 8,
                }
            ]
        }
        (raw / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")
        (raw / "odds.json").write_text(json.dumps(odds), encoding="utf-8")
        (raw / "injury_override_Arsenal_vs_Chelsea.json").write_text(
            json.dumps(
                {
                    "status": "override",
                    "home": {"out": [], "key_absences": ["A", "B"]},
                    "away": {"out": [], "key_absences": []},
                    "lambda_adjustment": {"home": -0.25, "away": 0},
                }
            ),
            encoding="utf-8",
        )
        report = run_pipeline(day, save_report=True, offline=True)
        item = report["predictions"][0]
        self.assertNotEqual(item["stakes"], "weakened")
        self.assertIsNone(item["lambda_adjustment"])
        self.assertIn("source", item["injury"]["rejected_override"])
        markdown = (self.root / "reports" / f"report_{day}.md").read_text(encoding="utf-8")
        self.assertIn("未采用", markdown)
        self.assertIn("国际胜平负", markdown)
        _assert_research_only(markdown)
        _assert_research_only((self.root / "reports" / f"push_{day}.txt").read_text(encoding="utf-8"))

    def test_zero_match_report_explains_the_local_script(self) -> None:
        os.environ["DATA_SOURCE"] = "public"

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "urllib.request.urlopen"
        ) as urlopen:
            report = run_pipeline("2026-12-08")
            urlopen.assert_not_called()
        self.assertEqual(report["predictions_count"], 0)
        text = (self.root / "reports" / "report_2026-12-08.md").read_text(encoding="utf-8")
        self.assertIn("没有未过期的竞彩快照", text)
        self.assertIn("scripts/refresh_jingcai_snapshot.py", text)
        self.assertIn("HTTP 567", text)
        _assert_research_only(text)
        _assert_research_only((self.root / "reports" / "push_2026-12-08.txt").read_text(encoding="utf-8"))

    def test_code_version_warning(self) -> None:
        self.assertIsNone(warn_if_code_older_than_config({"project": {"version": RELEASE_VERSION}}))
        self.assertIsNone(warn_if_code_older_than_config({"project": {"version": "0.9.7"}}))
        message = warn_if_code_older_than_config({"project": {"version": "0.9.9"}})
        self.assertIsNotNone(message)
        assert message is not None
        self.assertIn(RELEASE_VERSION, message)
        self.assertIn("0.9.9", message)

    def test_loader_does_not_treat_the_example_directory_as_a_day(self) -> None:
        with self.assertRaises(ValueError):
            load_manual_slate("example")


if __name__ == "__main__":
    unittest.main()
