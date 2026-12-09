"""The daily backtest and the ISO weekly summary share one results store."""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from src.backtest.runner import main, run_backtest_for_date, sync_dates, update_weekly_summary
from src.backtest.settle import settle_predictions
from src.data.public_http import PublicSourceError
from src.data.results_collector import (
    _record,
    collect_results,
    find_result,
    is_final,
    load_results,
    select_history_score,
    to_settlement_results,
)
from src.runtime_config import FOOTBALL_DATA_KEY_ENV

ROOT = Path(__file__).resolve().parents[1]


class ResultsLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._previous_root = os.environ.get("FOOTBALL_DATA_ROOT")
        self._previous_key = os.environ.get(FOOTBALL_DATA_KEY_ENV)
        self._previous_source = os.environ.get("DATA_SOURCE")
        os.environ["FOOTBALL_DATA_ROOT"] = str(self.root)
        os.environ["DATA_SOURCE"] = "keys"
        os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)

    def tearDown(self) -> None:
        if self._previous_root is None:
            os.environ.pop("FOOTBALL_DATA_ROOT", None)
        else:
            os.environ["FOOTBALL_DATA_ROOT"] = self._previous_root
        if self._previous_key is None:
            os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        else:
            os.environ[FOOTBALL_DATA_KEY_ENV] = self._previous_key
        if self._previous_source is None:
            os.environ.pop("DATA_SOURCE", None)
        else:
            os.environ["DATA_SOURCE"] = self._previous_source
        self._tmp.cleanup()

    def _copy_december_inputs(self) -> None:
        for day in ("2026-12-01", "2026-12-02", "2026-12-04", "2026-12-05", "2026-12-06"):
            source = ROOT / "data" / "reports" / f"report_{day}.json"
            target = self.root / "reports" / f"report_{day}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
        for day in ("2026-12-01", "2026-12-02", "2026-12-05", "2026-12-06"):
            source = ROOT / "data" / "raw" / day / "results_override.json"
            target = self.root / "raw" / day / "results_override.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)

    def test_weekly_totals_match_each_daily_backtest(self) -> None:
        self._copy_december_inputs()
        with patch("urllib.request.urlopen") as urlopen:
            payload = sync_dates(
                ["2026-12-01", "2026-12-02", "2026-12-04", "2026-12-05", "2026-12-06"],
                network=True,
            )
            urlopen.assert_not_called()
        self.assertTrue(payload["api_skipped"])
        weekly = next(item for item in payload["weeks"] if item["week_id"] == "2026-W49")
        by_day = {item["date"]: item for item in weekly["days"]}
        self.assertEqual(by_day["2026-12-06"]["evaluated"], 11)
        self.assertEqual(by_day["2026-12-06"]["hit_1x2"], 5)
        self.assertEqual(by_day["2026-12-04"]["evaluated"], 0)
        self.assertEqual(by_day["2026-12-04"]["total_predictions"], 5)
        evaluated = 0
        hits = 0
        for day, summary in by_day.items():
            stored = run_backtest_for_date(day)
            self.assertEqual(summary["evaluated"], stored["evaluated"])
            self.assertEqual(summary["hit_1x2"], stored["hit_1x2"])
            disk = json.loads((self.root / "reports" / f"backtest_{day}.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["evaluated"], stored["evaluated"])
            self.assertEqual(disk["hit_1x2"], stored["hit_1x2"])
            evaluated += stored["evaluated"]
            hits += stored["hit_1x2"]
        self.assertEqual(weekly["evaluated"], evaluated)
        self.assertEqual(weekly["hit_1x2"], hits)
        self.assertEqual((hits, evaluated), (13, 28))
        text = Path(weekly["path"]).read_text(encoding="utf-8")
        self.assertIn("2026-12-06", text)
        self.assertIn("5/11", text)
        self.assertNotIn("主推", text)
        self.assertNotIn("投注", text)
        postponed = next(
            item for item in by_day["2026-12-06"]["evaluations"] if item["match"] == "Den Haag vs Excelsior"
        )
        self.assertNotIn("hit_1x2", postponed)
        self.assertEqual(postponed["status"], "not_final")

    def test_similar_team_names_do_not_cross_match(self) -> None:
        records = [
            _record(
                home="Man United",
                away="Coventry City",
                home_goals=1,
                away_goals=0,
                status="FINISHED",
                source="override",
            ),
            _record(
                home="Newcastle",
                away="Man United",
                home_goals=2,
                away_goals=1,
                status="FINISHED",
                source="override",
            ),
        ]
        found = find_result("Newcastle vs Man United", records)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["score"], "2-1")

    def test_official_final_replaces_manual_score_and_survives_a_later_ingest(self) -> None:
        day = "2026-12-08"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "results_override.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "match": "Arsenal vs Liverpool",
                            "home": "Arsenal",
                            "away": "Liverpool",
                            "score": "1-0",
                            "competition": "PL",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        report_dir = self.root / "reports"
        report_dir.mkdir()
        (report_dir / f"report_{day}.json").write_text(
            json.dumps(
                {
                    "predictions": [
                        {
                            "match": "Arsenal vs Liverpool",
                            "prediction": {
                                "outcomes": {"home": 0.4, "draw": 0.3, "away": 0.3},
                                "top_scores": [["1-0", 0.12]],
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        official = _record(
            home="Arsenal",
            away="Liverpool",
            home_goals=2,
            away_goals=0,
            status="FINISHED",
            source="football-data.org",
            match_id=99,
        )
        os.environ[FOOTBALL_DATA_KEY_ENV] = "test-key-not-a-secret"
        try:
            with patch("src.data.results_collector._api_records", return_value=[official]):
                first = collect_results(day, network=True)
            self.assertEqual(first["api_status"], "fetched")
            self.assertEqual(load_results(day)["matches"][0]["score"], "2-0")
            self.assertEqual(load_results(day)["matches"][0]["source"], "football-data.org")
            second = collect_results(day, network=False)
            self.assertEqual(second["final_count"], 1)
            self.assertEqual(load_results(day)["matches"][0]["score"], "2-0")
            self.assertEqual(len(load_results(day)["matches"]), 1)
        finally:
            os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        backtest = run_backtest_for_date(day)
        self.assertEqual(backtest["evaluated"], 1)
        self.assertEqual(backtest["evaluations"][0]["actual_score"], "2-0")

    def test_missing_key_skips_http_and_command_exits_zero(self) -> None:
        with patch("urllib.request.urlopen") as urlopen:
            collected = collect_results("2026-12-04", network=True)
            code = main(["--sync", "--date", "2026-12-06", "--no-network"])
            urlopen.assert_not_called()
        self.assertEqual(collected["api_status"], "skipped_missing_key")
        self.assertEqual(code, 0)

    def test_v0941_settler_reads_final_rows_that_have_match_ids(self) -> None:
        day = "2026-12-09"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "fixtures.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "id": 99,
                            "homeTeam": {"shortName": "Arsenal", "name": "Arsenal FC"},
                            "awayTeam": {"shortName": "Liverpool", "name": "Liverpool FC"},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (raw / "results_override.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {"home": "Arsenal", "away": "Liverpool", "score": "1-0", "competition": "PL"}
                    ]
                }
            ),
            encoding="utf-8",
        )
        collect_results(day, network=False)
        rows = to_settlement_results(day)
        self.assertEqual(rows, [{"match_id": "99", "home_goals": 1, "away_goals": 0, "status": "finished"}])
        settled = settle_predictions(
            [
                {
                    "match_id": "99",
                    "status": "predicted",
                    "kickoff": "2026-12-09T15:00:00+00:00",
                    "generated_at": "2026-12-09T09:00:00+00:00",
                    "home_team": "Arsenal",
                    "away_team": "Liverpool",
                    "probabilities": {"home": 0.5, "draw": 0.25, "away": 0.25},
                }
            ],
            rows,
        )
        self.assertEqual(settled["metrics"]["count"], 1)
        self.assertEqual(settled["matches"][0]["actual_outcome"], "home")

    def test_week_rebuild_without_network_uses_the_store(self) -> None:
        self._copy_december_inputs()
        sync_dates(["2026-12-06"], network=False)
        with patch("urllib.request.urlopen") as urlopen:
            summary = update_weekly_summary("2026-W49")
            urlopen.assert_not_called()
        dec6 = next(item for item in summary["days"] if item["date"] == "2026-12-06")
        self.assertEqual((dec6["hit_1x2"], dec6["evaluated"]), (5, 11))
        self.assertEqual(summary["evaluated"], 28)

    def test_csv_history_settles_saved_fixtures_and_keeps_a_postponement(self) -> None:
        day = "2026-12-04"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "fixtures.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "id": 558812,
                            "utcDate": "2026-12-04T19:00:00Z",
                            "competition": {"code": "DED"},
                            "homeTeam": {"shortName": "Telstar", "name": "Telstar 1963"},
                            "awayTeam": {"shortName": "Groningen", "name": "FC Groningen"},
                        },
                        {
                            "id": 565882,
                            "utcDate": "2026-12-04T19:30:00Z",
                            "competition": {"code": "BL1"},
                            "homeTeam": {"shortName": "Bayern"},
                            "awayTeam": {"shortName": "SC Paderborn"},
                        },
                        {
                            "id": 10,
                            "utcDate": "2026-12-10T03:00:00Z",
                            "competition": {"code": "MEX"},
                            "homeTeam": {"shortName": "Club America"},
                            "awayTeam": {"shortName": "Chivas"},
                        },
                        {
                            "id": 558810,
                            "utcDate": "2026-12-04T13:30:00Z",
                            "competition": {"code": "DED"},
                            "homeTeam": {"shortName": "Den Haag"},
                            "awayTeam": {"shortName": "Excelsior"},
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        (raw / "results_override.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Den Haag",
                            "away": "Excelsior",
                            "score": "",
                            "status": "POSTPONED",
                            "competition": "DED",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (self.root / "reports").mkdir(parents=True)
        (self.root / "reports" / f"report_{day}.json").write_text(
            json.dumps(
                {
                    "model_version": "0.9.8",
                    "predictions": [
                        {
                            "match": "Telstar vs Groningen",
                            "prediction": {
                                "outcomes": {"home": 0.3, "draw": 0.3, "away": 0.4},
                                "top_scores": [["1-1", 0.14]],
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rows = [
            {
                "date": "2026-12-04",
                "league": "DED",
                "division": "N1",
                "season": "2627",
                "home": "Telstar",
                "away": "Groningen",
                "home_goals": 1,
                "away_goals": 1,
            },
            {
                "date": "2026-12-03",
                "league": "DED",
                "division": "N1",
                "season": "2627",
                "home": "Telstar",
                "away": "Groningen",
                "home_goals": 9,
                "away_goals": 9,
            },
            {
                "date": "2026-12-04",
                "league": "BL1",
                "division": "D1",
                "season": "2627",
                "home": "Bayern Munich",
                "away": "Paderborn",
                "home_goals": 1,
                "away_goals": 0,
            },
            {
                "date": "2026-12-09",
                "league": "MEX",
                "division": "MEX",
                "season": "2627",
                "home": "Club America",
                "away": "Chivas",
                "home_goals": 2,
                "away_goals": 1,
            },
        ]
        self.assertIsNone(
            select_history_score(
                "Telstar",
                "Groningen",
                "2026-12-05",
                [
                    rows[0],
                    {
                        "date": "2026-12-06",
                        "home": "Telstar",
                        "away": "Groningen",
                        "home_goals": 2,
                        "away_goals": 2,
                    },
                ],
            )
        )
        self.assertIsNone(
            select_history_score(
                "Groningen",
                "Telstar",
                "2026-12-04",
                rows[:1],
            )
        )
        os.environ["DATA_SOURCE"] = "public"

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "urllib.request.urlopen"
        ) as urlopen:
            collected = collect_results(day, network=True, history_rows=rows)
            urlopen.assert_not_called()
        self.assertEqual(collected["api_status"], "fetched_csv")
        stored = {item["match"]: item for item in load_results(day)["matches"]}
        self.assertEqual(stored["Telstar vs Groningen"]["score"], "1-1")
        self.assertEqual(stored["Telstar vs Groningen"]["source"], "football-data.co.uk")
        self.assertIn("/mmz4281/2627/N1.csv", stored["Telstar vs Groningen"]["source_url"])
        self.assertEqual(stored["Bayern vs SC Paderborn"]["score"], "1-0")
        self.assertEqual(stored["Club America vs Chivas"]["score"], "2-1")
        self.assertEqual(stored["Den Haag vs Excelsior"]["status"], "POSTPONED")
        self.assertFalse(is_final(stored["Den Haag vs Excelsior"]))
        again = collect_results(day, network=False)
        kept = {item["match"]: item for item in load_results(day)["matches"]}
        self.assertEqual(again["final_count"], 3)
        self.assertEqual(kept["Telstar vs Groningen"]["score"], "1-1")
        self.assertEqual(kept["Telstar vs Groningen"]["source"], "football-data.co.uk")
        self.assertEqual(kept["Den Haag vs Excelsior"]["status"], "POSTPONED")
        backtest = run_backtest_for_date(day)
        self.assertEqual(backtest["evaluated"], 1)
        self.assertEqual(backtest["evaluations"][0]["actual_score"], "1-1")

    def test_csv_score_does_not_replace_a_published_sporttery_final(self) -> None:
        day = "2026-12-04"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "fixtures.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "id": 558812,
                            "utcDate": "2026-12-04T19:00:00Z",
                            "competition": {"code": "DED"},
                            "homeTeam": {"shortName": "Telstar"},
                            "awayTeam": {"shortName": "Groningen"},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        published = {
            "success": True,
            "errorCode": "0",
            "value": {
                "pages": 1,
                "matchResult": [
                    {
                        "matchId": 558812,
                        "matchDate": day,
                        "homeTeam": "特尔斯达",
                        "awayTeam": "格罗宁根",
                        "sectionsNo999": "2:1",
                        "matchResultStatus": "2",
                    }
                ],
            },
        }
        adjacent = [
            {
                "date": "2026-12-03",
                "league": "DED",
                "division": "N1",
                "season": "2627",
                "home": "Telstar",
                "away": "Groningen",
                "home_goals": 9,
                "away_goals": 9,
            }
        ]
        os.environ["DATA_SOURCE"] = "public"

        def transport(url, **kwargs):
            return json.dumps(published)

        buffer = io.StringIO()
        with patch("src.data.public_sporttery.fetch_text", side_effect=transport), patch(
            "urllib.request.urlopen"
        ) as urlopen, redirect_stdout(buffer):
            collected = collect_results(day, network=True, history_rows=adjacent)
            urlopen.assert_not_called()
        self.assertEqual(collected["api_status"], "fetched_public")
        stored = load_results(day)["matches"]
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["score"], "2-1")
        self.assertEqual(stored[0]["source"], "sporttery.cn")
        self.assertTrue(is_final(stored[0]))
        log = buffer.getvalue()
        self.assertIn("keep sporttery.cn 2-1", log)
        self.assertIn("football-data.co.uk has 9-9", log)

    def test_csv_score_stays_when_a_later_override_is_reread(self) -> None:
        day = "2026-12-05"
        raw = self.root / "raw" / day
        raw.mkdir(parents=True)
        (raw / "fixtures.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "id": 1,
                            "utcDate": "2026-12-05T15:00:00Z",
                            "competition": {"code": "PL"},
                            "homeTeam": {"shortName": "Man United"},
                            "awayTeam": {"shortName": "Coventry City"},
                        },
                        {
                            "id": 2,
                            "utcDate": "2026-12-05T15:00:00Z",
                            "competition": {"code": "PL"},
                            "homeTeam": {"shortName": "Chelsea"},
                            "awayTeam": {"shortName": "Liverpool"},
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        (raw / "results_override.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Man United",
                            "away": "Coventry City",
                            "score": "",
                            "status": "NO_RESULT_YET",
                            "competition": "PL",
                        },
                        {
                            "home": "Chelsea",
                            "away": "Liverpool",
                            "score": "3-0",
                            "competition": "PL",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        rows = [
            {
                "date": day,
                "league": "PL",
                "division": "E0",
                "season": "2627",
                "home": "Man United",
                "away": "Coventry",
                "home_goals": 3,
                "away_goals": 1,
            },
            {
                "date": day,
                "league": "PL",
                "division": "E0",
                "season": "2627",
                "home": "Chelsea",
                "away": "Liverpool",
                "home_goals": 3,
                "away_goals": 0,
            },
        ]
        os.environ["DATA_SOURCE"] = "public"

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        buffer = io.StringIO()
        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "urllib.request.urlopen"
        ) as urlopen, redirect_stdout(buffer):
            collect_results(day, network=True, history_rows=rows)
            urlopen.assert_not_called()
        stored = {item["match"]: item for item in load_results(day)["matches"]}
        self.assertEqual(stored["Man United vs Coventry City"]["score"], "3-1")
        self.assertEqual(stored["Man United vs Coventry City"]["source"], "football-data.co.uk")
        self.assertIn("/mmz4281/2627/E0.csv", stored["Man United vs Coventry City"]["source_url"])
        chelsea = stored["Chelsea vs Liverpool"]
        self.assertEqual(chelsea["score"], "3-0")
        self.assertEqual(chelsea["source"], "football-data.co.uk")
        self.assertEqual(chelsea["kickoff"], "2026-12-05T15:00:00Z")
        self.assertIn("/mmz4281/2627/E0.csv", chelsea["source_url"])
        self.assertNotIn("keep override", buffer.getvalue())

        (raw / "results_override.json").write_text(
            json.dumps(
                {
                    "matches": [
                        {
                            "home": "Man United",
                            "away": "Coventry City",
                            "score": "3-1",
                            "competition": "PL",
                        },
                        {
                            "home": "Chelsea",
                            "away": "Liverpool",
                            "score": "9-9",
                            "competition": "PL",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        later = io.StringIO()
        with redirect_stdout(later):
            collect_results(day, network=False)
        kept = {item["match"]: item for item in load_results(day)["matches"]}
        self.assertEqual(kept["Man United vs Coventry City"]["source"], "football-data.co.uk")
        self.assertIn("/mmz4281/2627/E0.csv", kept["Man United vs Coventry City"]["source_url"])
        self.assertEqual(kept["Chelsea vs Liverpool"]["score"], "3-0")
        self.assertEqual(kept["Chelsea vs Liverpool"]["source"], "football-data.co.uk")
        self.assertEqual(kept["Chelsea vs Liverpool"]["kickoff"], "2026-12-05T15:00:00Z")
        self.assertIn("keep football-data.co.uk 3-0", later.getvalue())
        self.assertIn("override has 9-9", later.getvalue())


if __name__ == "__main__":
    unittest.main()
