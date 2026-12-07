"""Keyless public sources. No network.

The calculator JSON is a trimmed sporttery.cn payload recorded on 2026-06-19.
The results JSON follows that API's field names; this VM received HTTP 567
instead of a live results body, so postponed and cancelled rows are a schema
fixture rather than a downloaded page. The CSV row is a recorded football-data.co.uk line.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from src.data.public_history import (
    de_vig,
    download_csv,
    elo_ratings,
    estimate_rho,
    load_historical_matches,
    lookup_elo,
    parse_csv,
    season_code,
)
from src.data.public_http import PublicSourceError, fetch_text
from src.data.public_sporttery import (
    collect_slate,
    load_calculator,
    map_calculator,
    map_results,
)
from src.data.results_collector import collect_results, is_final, load_results
from src.data.source_select import (
    configured_data_source,
    resolve_pipeline_source,
    resolve_results_source,
)
from src.pipeline import run_pipeline
from src.runtime_config import FOOTBALL_DATA_KEY_ENV, MissingApiCredentials, ODDS_API_KEY_ENV

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "public"
CALCULATOR = json.loads((FIXTURES / "sporttery_calculator.json").read_text(encoding="utf-8"))
RESULTS = json.loads((FIXTURES / "sporttery_results.json").read_text(encoding="utf-8"))
WAF_HTML = (FIXTURES / "sporttery_waf.html").read_text(encoding="utf-8")
E0_CSV = (FIXTURES / "e0_sample.csv").read_text(encoding="utf-8")


class PublicSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = {
            "FOOTBALL_DATA_ROOT": os.environ.get("FOOTBALL_DATA_ROOT"),
            "DATA_SOURCE": os.environ.get("DATA_SOURCE"),
            ODDS_API_KEY_ENV: os.environ.get(ODDS_API_KEY_ENV),
            FOOTBALL_DATA_KEY_ENV: os.environ.get(FOOTBALL_DATA_KEY_ENV),
        }
        os.environ["FOOTBALL_DATA_ROOT"] = self._tmp.name
        os.environ.pop("DATA_SOURCE", None)
        os.environ.pop(ODDS_API_KEY_ENV, None)
        os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)

    def tearDown(self) -> None:
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def test_recorded_calculator_maps_sp_and_leaves_gaps(self) -> None:
        fixtures, odds = map_calculator(CALCULATOR, "2026-06-19")
        self.assertEqual(fixtures["source"], "sporttery.cn")
        self.assertEqual(fixtures["count"], 2)
        by_home = {row["home_team"]: row for row in odds["matches"]}
        usa = by_home["美国"]
        self.assertEqual(usa["source"], "sporttery.cn")
        self.assertAlmostEqual(usa["avg_odds"]["home"], 1.44)
        self.assertAlmostEqual(usa["avg_odds"]["draw"], 3.9)
        self.assertAlmostEqual(usa["avg_odds"]["away"], 5.6)
        self.assertAlmostEqual(sum(usa["implied_probs"].values()), 1.0, places=3)
        self.assertIsNotNone(usa["totals"]["over_implied"])
        self.assertIsNone(usa["totals"]["over_avg"])
        self.assertNotIn("totals_prices", usa["missing"])
        self.assertEqual(usa["commence_time"], "2026-06-19T19:00:00Z")
        self.assertEqual(usa["sp"]["hhad"]["goal_line"], "-1")
        self.assertNotEqual(usa["avg_odds"]["home"], usa["sp"]["hhad"]["home"])

        brazil = by_home["巴西"]
        self.assertEqual(brazil["implied_probs"], {})
        self.assertIsNone(brazil["avg_odds"]["home"])
        self.assertIn("had", brazil["missing"])
        self.assertEqual(brazil["sp"]["hhad"]["home"], 1.6)
        self.assertNotEqual(brazil["avg_odds"]["home"], 1.6)
        other_day = map_calculator(CALCULATOR, "2026-06-18")[0]
        self.assertEqual(other_day["count"], 0)

    def test_waf_page_is_not_parsed_as_matches(self) -> None:
        calls = {"n": 0}

        def transport(url, headers, timeout):
            calls["n"] += 1
            return 567, WAF_HTML

        with self.assertRaises(PublicSourceError) as caught:
            fetch_text("https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry", transport=transport)
        self.assertIn("HTTP 567", str(caught.exception))
        self.assertNotIn("安全策略", str(caught.exception))
        self.assertEqual(calls["n"], 1)
        with self.assertRaises(PublicSourceError):
            load_calculator("2026-06-19", transport=transport, use_cache=False)

        def html_ok(url, headers, timeout):
            return 200, WAF_HTML

        with self.assertRaises(PublicSourceError) as caught_html:
            load_calculator("2026-06-19", transport=html_ok, use_cache=False)
        self.assertIn("non-JSON", str(caught_html.exception))

    def test_calculator_cache_avoids_a_second_request(self) -> None:
        calls = {"n": 0}
        body = json.dumps(CALCULATOR)

        def transport(url, headers, timeout):
            calls["n"] += 1
            return 200, body

        first = collect_slate("2026-06-19", transport=transport)
        second = collect_slate("2026-06-19", transport=transport)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(first["freshness"], "fresh")
        self.assertEqual(second["freshness"], "cache")
        self.assertEqual(second["fixtures"]["count"], 2)

    def test_results_schema_excludes_postponed_and_cancelled(self) -> None:
        records = map_results(RESULTS, "2026-12-06")
        by_id = {row["match_id"]: row for row in records}
        self.assertEqual(by_id["9001"]["score"], "2-1")
        self.assertEqual(by_id["9001"]["status"], "FINISHED")
        self.assertEqual(by_id["9001"]["source"], "sporttery.cn")
        self.assertTrue(is_final(by_id["9001"]))
        self.assertEqual(by_id["9002"]["status"], "POSTPONED")
        self.assertFalse(is_final(by_id["9002"]))
        self.assertEqual(by_id["9002"]["score"], "")
        self.assertEqual(by_id["9003"]["status"], "CANCELLED")
        self.assertFalse(is_final(by_id["9003"]))
        self.assertEqual(by_id["9004"]["status"], "NO_RESULT_YET")
        self.assertFalse(is_final(by_id["9004"]))

    def test_override_beats_sporttery_and_public_ignores_the_api_key(self) -> None:
        day = "2026-12-06"
        raw = Path(self._tmp.name) / "raw" / day
        raw.mkdir(parents=True)
        (raw / "results_override.json").write_text(
            json.dumps({"matches": [{"home": "阿森纳", "away": "切尔西", "score": "1-0", "competition": "PL"}]}),
            encoding="utf-8",
        )
        os.environ["DATA_SOURCE"] = "public"
        os.environ[FOOTBALL_DATA_KEY_ENV] = "present-not-a-real-secret"
        body = json.dumps(RESULTS)

        def transport(url, **kwargs):
            self.assertNotIn("apiKey", url)
            self.assertNotIn("football-data.org", url)
            return body

        with patch("src.data.public_sporttery.fetch_text", side_effect=transport), patch(
            "src.data.results_collector._api_records",
            side_effect=AssertionError("football-data.org must not be called"),
        ):
            collected = collect_results(day, network=True)
        self.assertEqual(collected["api_status"], "fetched_public")
        stored = {row["match_id"]: row for row in load_results(day)["matches"]}
        arsenal = next(row for row in stored.values() if row["home"] == "阿森纳")
        self.assertEqual(arsenal["score"], "1-0")
        self.assertEqual(arsenal["source"], "override")
        self.assertFalse(is_final(stored["9002"]))
        self.assertFalse(is_final(stored["9003"]))

    def test_public_failure_keeps_stored_scores(self) -> None:
        os.environ["DATA_SOURCE"] = "public"

        def transport(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        with patch("src.data.public_sporttery.fetch_text", side_effect=transport):
            collected = collect_results("2026-12-07", network=True)
        self.assertEqual(collected["api_status"], "public_unavailable")
        self.assertEqual(load_results("2026-12-07")["matches"], [])

    def test_source_switch(self) -> None:
        self.assertEqual(configured_data_source({"data_source": "auto"}), "auto")
        os.environ["DATA_SOURCE"] = "public"
        os.environ[ODDS_API_KEY_ENV] = "present"
        os.environ[FOOTBALL_DATA_KEY_ENV] = "present"
        self.assertEqual(resolve_pipeline_source(), "public")
        self.assertEqual(resolve_results_source(), "public")
        os.environ["DATA_SOURCE"] = "keys"
        self.assertEqual(resolve_pipeline_source(), "keys")
        os.environ.pop(ODDS_API_KEY_ENV, None)
        os.environ.pop(FOOTBALL_DATA_KEY_ENV, None)
        self.assertEqual(resolve_results_source(), "keys")
        os.environ["DATA_SOURCE"] = "auto"
        self.assertEqual(resolve_pipeline_source(), "public")
        self.assertEqual(resolve_results_source(), "public")
        os.environ[FOOTBALL_DATA_KEY_ENV] = "present"
        self.assertEqual(resolve_results_source(), "keys")
        self.assertEqual(resolve_pipeline_source(), "public")
        os.environ[ODDS_API_KEY_ENV] = "present"
        self.assertEqual(resolve_pipeline_source(), "keys")
        os.environ["DATA_SOURCE"] = "nope"
        with self.assertRaises(ValueError):
            configured_data_source()

    def test_recorded_csv_closing_odds_and_elo(self) -> None:
        rows = parse_csv(E0_CSV, league="PL", division="E0")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["date"], "2026-08-21")
        self.assertEqual((row["home"], row["away"], row["home_goals"], row["away_goals"]), ("Arsenal", "Coventry", 3, 0))
        self.assertEqual(row["closing_odds_source"], "AvgC")
        self.assertEqual(row["missing"], [])
        probs = de_vig(row["closing_odds"])
        self.assertIsNotNone(probs)
        assert probs is not None
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)
        incomplete = parse_csv(
            "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA\n"
            "E0,02/01/2026,Home FC,Away FC,1,0,,,\n",
            league="PL",
            division="E0",
        )
        self.assertEqual(incomplete[0]["closing_odds"], None)
        self.assertEqual(incomplete[0]["missing"], ["closing_odds"])
        self.assertIsNone(de_vig(incomplete[0]["closing_odds"]))
        table = elo_ratings(rows)
        self.assertGreater(table["Arsenal"]["rating"], table["Coventry"]["rating"])
        self.assertEqual(lookup_elo("阿森纳", table), table["Arsenal"]["rating"])
        self.assertIsNone(lookup_elo("不存在的队", table))
        self.assertIsNone(estimate_rho(rows)["rho"])
        synthetic = [{"home_goals": 0, "away_goals": 0} for _ in range(30)]
        synthetic += [{"home_goals": 1, "away_goals": 0} for _ in range(5)]
        synthetic += [{"home_goals": 0, "away_goals": 1} for _ in range(5)]
        synthetic += [{"home_goals": 2, "away_goals": 2} for _ in range(20)]
        fitted = estimate_rho(synthetic)
        self.assertIsNotNone(fitted["rho"])
        self.assertLess(fitted["rho"], 0)
        self.assertFalse(fitted["applied"])
        self.assertEqual(season_code(date(2026, 12, 7)), "2627")
        self.assertEqual(season_code(date(2026, 7, 1)), "2526")

    def test_csv_cache_and_stale_fallback(self) -> None:
        calls = {"n": 0}

        def transport(url, headers, timeout):
            calls["n"] += 1
            return 200, E0_CSV

        text, freshness = download_csv("E0", "2627", transport=transport, ttl_seconds=3600)
        self.assertEqual(freshness, "fresh")
        self.assertIn("Arsenal", text)
        again, again_fresh = download_csv("E0", "2627", transport=transport, ttl_seconds=3600)
        self.assertEqual(again_fresh, "cache")
        self.assertEqual(calls["n"], 1)

        def blocked(url, headers, timeout):
            calls["n"] += 1
            return 567, WAF_HTML

        stale, stale_fresh = download_csv("E0", "2627", transport=blocked, ttl_seconds=-1)
        self.assertEqual(stale_fresh, "stale_cache")
        self.assertIn("Arsenal", stale)
        loaded = load_historical_matches(
            leagues=(("PL", "E0"),),
            seasons=("2627",),
            transport=transport,
            pause_seconds=0,
            ttl_seconds=3600,
        )
        self.assertEqual(loaded["match_count"], 1)
        self.assertEqual(loaded["source"], "football-data.co.uk")

    def test_pipeline_public_records_source_without_network(self) -> None:
        os.environ["DATA_SOURCE"] = "public"
        body = json.dumps(CALCULATOR)

        def transport(url, **kwargs):
            if "getMatchCalculator" not in url:
                raise AssertionError(url)
            return body

        def history(**kwargs):
            return {"source": "missing", "matches": [], "match_count": 0, "leagues": [], "errors": []}

        with patch("src.data.public_sporttery.fetch_text", side_effect=transport), patch(
            "src.data.public_history.load_historical_matches",
            side_effect=history,
        ), patch("urllib.request.urlopen") as urlopen:
            report = run_pipeline("2026-06-19")
            urlopen.assert_not_called()
        self.assertEqual(report["data_source"], "public")
        self.assertEqual(report["sources"]["schedule"], "sporttery.cn")
        self.assertEqual(report["sources"]["odds"], "sporttery.cn")
        self.assertEqual(report["sources"]["form"], "missing")
        self.assertEqual(report["sources"]["history"], "missing")
        self.assertFalse(report["sources"]["dixon_coles_rho_applied"])
        self.assertEqual(report["predictions_count"], 1)
        self.assertEqual(report["predictions"][0]["match"], "美国 vs 澳大利亚")
        self.assertEqual(report["predictions"][0]["odds_source"], "sporttery.cn")
        self.assertEqual(report["predictions"][0]["elo"]["source"], "missing")
        self.assertEqual(report["predictions"][0]["elo"]["blend"], "skipped")
        self.assertEqual(report["predictions"][0]["elo"]["reason"], "missing_elo")
        self.assertEqual(report["predictions"][0]["prediction"]["elo_blend"], "skipped")
        self.assertEqual(report["predictions"][0]["form"]["home"], "")
        text = Path(self._tmp.name, "reports", "report_2026-06-19.md").read_text(encoding="utf-8")
        self.assertIn("sporttery.cn", text)
        self.assertNotIn("投注", text)
        self.assertNotIn("主推", text)

    def test_keys_mode_still_requires_credentials(self) -> None:
        os.environ["DATA_SOURCE"] = "keys"
        from src.data.odds_collector import OddsCollector

        with self.assertRaises(MissingApiCredentials):
            OddsCollector().collect_today_major()
        with self.assertRaises(MissingApiCredentials):
            run_pipeline("2026-12-08")

    def test_workflow_runs_public_sources_when_keys_are_absent(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertIn("mode=public", workflow)
        self.assertIn("DATA_SOURCE:", workflow)
        self.assertIn("mode=skip", workflow)
        self.assertEqual(workflow.count("secrets."), 5)
        script = (ROOT / "run_daily.sh").read_text(encoding="utf-8")
        self.assertIn("using public sources", script)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        automation = (ROOT / "AUTOMATION.md").read_text(encoding="utf-8")
        self.assertIn("DATA_SOURCE", readme)
        self.assertIn("sporttery.cn", automation)
        self.assertNotIn("FOOTBALL_SCHEDULE_URL", readme)
        for text in (readme, automation):
            self.assertNotIn("主推", text)


if __name__ == "__main__":
    unittest.main()
