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
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from src.data.public_history import (
    EXTRA_LEAGUES,
    LEAGUES,
    csv_url,
    de_vig,
    download_csv,
    elo_ratings,
    estimate_rho,
    load_historical_matches,
    lookup_elo,
    parse_csv,
    recent_form,
    season_code,
)
from src.data.public_http import PublicSourceError, fetch_text
from src.data.public_sporttery import (
    collect_slate,
    load_calculator,
    map_calculator,
    map_results,
    snapshot_path,
    write_snapshot,
)
from src.utils import save_json, utc_now
from src.data.results_collector import collect_results, is_final, load_results
from src.data.source_select import (
    configured_data_source,
    resolve_pipeline_source,
    resolve_results_source,
)
from src.pipeline import estimate_lambda, run_pipeline
from src.runtime_config import FOOTBALL_DATA_KEY_ENV, MissingApiCredentials, ODDS_API_KEY_ENV

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "public"
CALCULATOR = json.loads((FIXTURES / "sporttery_calculator.json").read_text(encoding="utf-8"))
RESULTS = json.loads((FIXTURES / "sporttery_results.json").read_text(encoding="utf-8"))
WAF_HTML = (FIXTURES / "sporttery_waf.html").read_text(encoding="utf-8")
E0_CSV = (FIXTURES / "e0_sample.csv").read_text(encoding="utf-8")
EXTRA_CSV = (FIXTURES / "extra_league_sample.csv").read_text(encoding="utf-8")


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
        kickoff_day = map_calculator(CALCULATOR, "2026-06-20")[0]
        self.assertEqual(kickoff_day["count"], 0)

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
        self.assertEqual(report["sources"]["live_fetch"], "ok")
        self.assertNotIn("schedule_fallback", report["sources"])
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
        self.assertIn("jingcai_calculator.json", readme)
        self.assertIn("committed_snapshot", readme)
        self.assertIn("jingcai_calculator.json", automation)
        refresh = (ROOT / ".github" / "workflows" / "refresh_jingcai_snapshot.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch", refresh)
        self.assertIn("scripts/refresh_jingcai_snapshot.py", refresh)
        self.assertIn("jingcai_calculator.json", refresh)
        script_text = (ROOT / "scripts" / "refresh_jingcai_snapshot.py").read_text(encoding="utf-8")
        self.assertIn("write_snapshot", script_text)
        self.assertNotIn("--force", refresh)
        self.assertNotIn("THE_ODDS_API_KEY", refresh)
        self.assertNotIn("FOOTBALL_DATA_API_KEY", refresh)
        self.assertNotIn("FOOTBALL_SCHEDULE_URL", readme)
        for text in (readme, automation):
            self.assertNotIn("主推", text)

    def test_extra_league_csv_parses_jpn_and_the_shared_format(self) -> None:
        rows = parse_csv(EXTRA_CSV, league="J1", division="JPN")
        by_home = {row["home"]: row for row in rows}
        self.assertNotIn("Yokohama FC", by_home)
        urawa = by_home["Urawa Reds"]
        self.assertEqual(urawa["league"], "J1")
        self.assertEqual(urawa["division"], "JPN")
        self.assertEqual(urawa["date"], "2026-08-21")
        self.assertEqual((urawa["home_goals"], urawa["away_goals"]), (2, 1))
        self.assertEqual(urawa["closing_odds_source"], "AvgC")
        self.assertEqual(urawa["calendar_season"], "2026/2027")
        self.assertEqual(by_home["FC Tokyo"]["closing_odds_source"], "PSC")
        self.assertAlmostEqual(by_home["FC Tokyo"]["closing_odds"]["home"], 2.5)
        self.assertEqual(by_home["Kawasaki Frontale"]["closing_odds_source"], "BFE")
        mexico = by_home["Club America"]
        self.assertEqual(mexico["league"], "MEX")
        self.assertIsNone(mexico["closing_odds"])
        self.assertEqual(mexico["missing"], ["closing_odds"])
        self.assertEqual(by_home["Gamba Osaka"]["date"], "2012-03-10")
        with self.assertRaises(PublicSourceError):
            parse_csv("Date,Home,Away\n01/01/2026,A,B\n", league="J1", division="JPN")

        def transport(url, headers, timeout):
            self.assertTrue(url.endswith("/new/JPN.csv"), url)
            self.assertNotIn("mmz4281", url)
            return 200, EXTRA_CSV

        current = load_historical_matches(
            leagues=(("J1", "JPN"),),
            seasons=("2627",),
            transport=transport,
            pause_seconds=0,
        )
        homes = {row["home"] for row in current["matches"]}
        self.assertIn("Urawa Reds", homes)
        self.assertIn("Club America", homes)
        self.assertNotIn("Gamba Osaka", homes)
        self.assertTrue(all(row["season"] == "2627" for row in current["matches"]))
        self.assertEqual(current["errors"], [])

        previous = load_historical_matches(
            leagues=(("J1", "JPN"),),
            seasons=("1112",),
            transport=transport,
            pause_seconds=0,
            use_cache=False,
        )
        self.assertEqual([row["home"] for row in previous["matches"]], ["Gamba Osaka"])
        self.assertEqual(csv_url("JPN", "2627"), "https://www.football-data.co.uk/new/JPN.csv")
        self.assertEqual(csv_url("E0", "2627"), "https://www.football-data.co.uk/mmz4281/2627/E0.csv")
        self.assertIn(("J1", "JPN"), EXTRA_LEAGUES)
        self.assertIn(("AUT", "AUT"), EXTRA_LEAGUES)
        self.assertIn(("NOR", "NOR"), EXTRA_LEAGUES)
        self.assertIn(("POL", "POL"), EXTRA_LEAGUES)
        self.assertNotIn("CZE", {code for _league, code in EXTRA_LEAGUES})
        self.assertEqual(
            [code for _league, code in LEAGUES],
            ["E0", "E1", "SP1", "I1", "D1", "F1", "N1", "P1", "T1", "B1", "G1"],
        )
        self.assertEqual(csv_url("T1", "2627"), "https://www.football-data.co.uk/mmz4281/2627/T1.csv")
        self.assertEqual(csv_url("B1", "2627"), "https://www.football-data.co.uk/mmz4281/2627/B1.csv")
        self.assertEqual(csv_url("G1", "2627"), "https://www.football-data.co.uk/mmz4281/2627/G1.csv")
        self.assertEqual(csv_url("AUT", "2627"), "https://www.football-data.co.uk/new/AUT.csv")
        self.assertEqual(csv_url("NOR", "2627"), "https://www.football-data.co.uk/new/NOR.csv")
        self.assertEqual(csv_url("POL", "2627"), "https://www.football-data.co.uk/new/POL.csv")

    def test_default_history_requests_extra_files_without_dropping_main_ones(self) -> None:
        seen: list[str] = []

        def transport(url, headers, timeout):
            seen.append(url)
            if "/new/" in url:
                return 200, EXTRA_CSV
            if url.endswith("/E0.csv"):
                return 200, E0_CSV
            return 200, "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"

        loaded = load_historical_matches(seasons=("2627",), transport=transport, pause_seconds=0)
        self.assertTrue(any(url.endswith("/new/JPN.csv") for url in seen))
        self.assertTrue(any(url.endswith("/mmz4281/2627/E0.csv") for url in seen))
        self.assertEqual(loaded["errors"], [])
        leagues = {row["league"] for row in loaded["matches"]}
        self.assertIn("PL", leagues)
        self.assertIn("J1", leagues)
        self.assertNotIn("Gamba Osaka", {row["home"] for row in loaded["matches"]})

    def test_blocked_calculator_uses_an_in_ttl_snapshot_and_flags_the_report(self) -> None:
        save_json(
            {"fetched_at": utc_now().isoformat(), "source": "sporttery.cn", "body": CALCULATOR},
            snapshot_path(),
        )
        calls = {"n": 0}

        def transport(url, headers, timeout):
            calls["n"] += 1
            return 567, WAF_HTML

        slate = collect_slate("2026-06-19", transport=transport, use_cache=False)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(slate["freshness"], "committed_snapshot")
        self.assertEqual(slate["schedule_fallback"], "committed_snapshot")
        self.assertEqual(slate["live_fetch"], "blocked")
        self.assertIn("HTTP 567", slate["live_error"])
        self.assertEqual(slate["fixtures"]["count"], 2)

        os.environ["DATA_SOURCE"] = "public"

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        def history(**kwargs):
            return {"source": "missing", "matches": [], "match_count": 0, "leagues": [], "errors": []}

        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "src.data.public_history.load_historical_matches",
            side_effect=history,
        ), patch("urllib.request.urlopen") as urlopen:
            report = run_pipeline("2026-06-19")
            urlopen.assert_not_called()
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["data_source"], "public")
        self.assertEqual(report["sources"]["schedule_fallback"], "committed_snapshot")
        self.assertEqual(report["sources"]["live_fetch"], "blocked")
        self.assertEqual(report["predictions_count"], 1)
        text = Path(self._tmp.name, "reports", "report_2026-06-19.md").read_text(encoding="utf-8")
        self.assertIn("committed_snapshot", text)
        self.assertIn("HTTP 567", text)
        self.assertNotIn("投注", text)
        self.assertNotIn("主推", text)

    def test_expired_snapshot_does_not_invent_matches(self) -> None:
        stale_at = (utc_now() - timedelta(hours=40)).isoformat()
        save_json(
            {"fetched_at": stale_at, "source": "sporttery.cn", "body": CALCULATOR},
            snapshot_path(),
        )

        def transport(url, headers, timeout):
            return 567, WAF_HTML

        with self.assertRaises(PublicSourceError) as caught:
            load_calculator("2026-06-19", transport=transport, use_cache=False)
        self.assertIn("HTTP 567", str(caught.exception))
        self.assertIn("no in-TTL jingcai snapshot", str(caught.exception))
        self.assertNotIn("<html", str(caught.exception).lower())

        os.environ["DATA_SOURCE"] = "public"

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "urllib.request.urlopen"
        ) as urlopen:
            report = run_pipeline("2026-06-19")
            urlopen.assert_not_called()
        self.assertEqual(report["status"], "skipped_public_unavailable")
        self.assertEqual(report["predictions_count"], 0)
        self.assertNotIn("schedule_fallback", report["sources"])
        self.assertEqual(report["sources"]["live_fetch"], "blocked")
        text = Path(self._tmp.name, "reports", "report_2026-06-19.md").read_text(encoding="utf-8")
        self.assertIn("没有未过期的竞彩快照", text)

    def test_zero_snapshot_ttl_and_failed_write_leave_no_file(self) -> None:
        save_json(
            {"fetched_at": utc_now().isoformat(), "source": "sporttery.cn", "body": CALCULATOR},
            snapshot_path(),
        )

        def transport(url, headers, timeout):
            return 567, WAF_HTML

        with self.assertRaises(PublicSourceError):
            load_calculator(
                "2026-06-19",
                transport=transport,
                use_cache=False,
                snapshot_ttl=0,
            )
        snapshot_path().unlink()

        def blocked_write(url, headers, timeout):
            return 567, WAF_HTML

        with self.assertRaises(PublicSourceError):
            write_snapshot(transport=blocked_write)
        self.assertFalse(snapshot_path().exists())

    def test_sales_day_keeps_each_match_on_one_date(self) -> None:
        document = json.loads((ROOT / "data" / "public" / "jingcai_calculator.json").read_text(encoding="utf-8"))
        body = document["body"]
        day9, _odds9 = map_calculator(body, "2026-12-09")
        day10, odds10 = map_calculator(body, "2026-12-10")
        day11, _odds11 = map_calculator(body, "2026-12-11")
        ids9 = {row["id"] for row in day9["matches"]}
        ids10 = {row["id"] for row in day10["matches"]}
        self.assertEqual(len(ids9), 10)
        self.assertEqual(len(ids10), 8)
        self.assertEqual(ids9 & ids10, set())
        self.assertEqual(day11["count"], 0)
        homes9 = {row["homeTeam"]["shortName"] for row in day9["matches"]}
        homes10 = {row["homeTeam"]["shortName"] for row in day10["matches"]}
        self.assertIn("帕梅拉斯", homes9)
        self.assertNotIn("伯恩茅斯", homes9)
        self.assertIn("伯恩茅斯", homes10)
        self.assertNotIn("帕梅拉斯", homes10)
        bournemouth = next(row for row in odds10["matches"] if row["home_team"] == "伯恩茅斯")
        self.assertEqual(bournemouth["away_team"], "比尔森")
        self.assertEqual(bournemouth["implied_probs"], {})
        self.assertIsNone(bournemouth["avg_odds"]["home"])
        self.assertIsNone(bournemouth["sp"]["had"])
        self.assertIn("had", bournemouth["missing"])
        self.assertEqual(bournemouth["sp"]["hhad"]["goal_line"], "-2")
        self.assertNotEqual(bournemouth["avg_odds"]["home"], bournemouth["sp"]["hhad"]["home"])

        bare = {
            "success": True,
            "errorCode": "0",
            "value": {
                "matchInfoList": [
                    {
                        "subMatchList": [
                            {
                                "matchId": 1,
                                "matchDate": "2026-12-10",
                                "matchTime": "20:00:00",
                                "homeTeamAbbName": "主队",
                                "homeTeamAllName": "主队",
                                "awayTeamAbbName": "客队",
                                "awayTeamAllName": "客队",
                                "leagueAbbName": "英超",
                                "had": {"h": "2.00", "d": "3.00", "a": "4.00"},
                            }
                        ]
                    }
                ]
            },
        }
        self.assertEqual(map_calculator(bare, "2026-12-10")[0]["count"], 1)
        self.assertEqual(map_calculator(bare, "2026-12-09")[0]["count"], 0)
        bare["value"]["matchInfoList"][0]["businessDate"] = "2026-12-09"
        bare["value"]["matchInfoList"][0]["subMatchList"][0]["businessDate"] = "2026-12-09"
        self.assertEqual(map_calculator(bare, "2026-12-09")[0]["count"], 1)
        self.assertEqual(map_calculator(bare, "2026-12-10")[0]["count"], 0)

    def test_recent_form_uses_earlier_scores_only(self) -> None:
        rows = [
            {"date": "2026-12-01", "home": "Southampton", "away": "QPR", "home_goals": 2, "away_goals": 0},
            {"date": "2026-12-03", "home": "Hull", "away": "Southampton", "home_goals": 1, "away_goals": 1},
            {"date": "2026-12-05", "home": "Southampton", "away": "Stoke", "home_goals": 0, "away_goals": 1},
            {"date": "2026-11-01", "home": "Southampton", "away": "Old", "home_goals": 1, "away_goals": 0},
            {"date": "2026-11-08", "home": "Old", "away": "Southampton", "home_goals": 0, "away_goals": 2},
            {"date": "2026-11-15", "home": "Southampton", "away": "Older", "home_goals": 0, "away_goals": 0},
            {"date": "2026-12-10", "home": "Southampton", "away": "Burnley", "home_goals": 5, "away_goals": 0},
            {"date": "2026-12-01", "home": "LASK", "away": "Salzburg", "home_goals": 1, "away_goals": 0},
        ]
        found = recent_form(rows, "南安普敦", before="2026-12-10")
        self.assertEqual(found["form_string"], "WDWDL")
        self.assertEqual(found["source"], "football-data.co.uk")
        self.assertEqual(found["recent"][0]["date"], "2026-11-08")
        self.assertNotIn("2026-12-10", {row["date"] for row in found["recent"]})
        self.assertEqual(recent_form(rows, "南安普敦", before="2026-12-10", limit=5)["played"], 5)
        lask = recent_form(rows, "LASK林茨", before="2026-12-10")
        self.assertEqual(lask["form_string"], "W")
        self.assertEqual(lask["source"], "football-data.co.uk")
        self.assertEqual(lask["recent"][0]["score"], "1-0")
        self.assertIsNone(recent_form(rows, "费内巴切", before="2026-12-10")["source"])
        self.assertEqual(recent_form(rows, "博德闪耀", before="2026-12-10")["played"], 0)
        self.assertEqual(recent_form(rows, "Southampton", before="2026-12-01")["form_string"], "WWD")

    def test_form_cutoff_leaves_out_the_match_on_its_local_date(self) -> None:
        from src.pipeline import _public_form

        rows = [
            {"date": "2026-12-05", "home": "Southampton", "away": "QPR", "home_goals": 1, "away_goals": 0},
            {"date": "2026-12-08", "home": "Preston", "away": "Southampton", "home_goals": 0, "away_goals": 0},
            {"date": "2026-12-09", "home": "Southampton", "away": "Burnley", "home_goals": 5, "away_goals": 0},
            {"date": "2026-12-09", "home": "Wolves", "away": "Southampton", "home_goals": 0, "away_goals": 1},
            {"date": "2026-12-08", "home": "Toluca", "away": "Atlas", "home_goals": 2, "away_goals": 1},
            {"date": "2026-12-09", "home": "Palmeiras", "away": "Toluca", "home_goals": 3, "away_goals": 0},
            {"date": "2026-11-20", "home": "Palmeiras", "away": "Toluca", "home_goals": 1, "away_goals": 1},
        ]
        # 2026-12-09 20:00Z is 2026-12-10 04:00 in Beijing. The CSV date is still Dec 9.
        europe = _public_form(
            rows, "南安普敦", "南安普敦", "伯恩利", "伯恩利", "2026-12-09T20:00:00Z", "2026-12-09"
        )
        self.assertEqual(europe["home"]["form_string"], "WD")
        self.assertNotIn("5-0", [item["score"] for item in europe["home"]["recent"]])
        # 2026-12-10 03:00Z is still 2026-12-09 evening in Mexico. That pairing is this match.
        americas = _public_form(
            rows, "帕尔梅拉斯", "帕梅拉斯", "托卢卡", "托卢卡", "2026-12-10T03:00:00Z", "2026-12-10"
        )
        self.assertEqual(americas["home"]["form_string"], "D")
        self.assertEqual(americas["away"]["form_string"], "DW")
        self.assertNotIn("3-0", [item["score"] for item in americas["home"]["recent"] + americas["away"]["recent"]])

    def test_public_form_changes_lambda_and_missing_had_is_not_scored(self) -> None:
        document = json.loads((ROOT / "data" / "public" / "jingcai_calculator.json").read_text(encoding="utf-8"))
        save_json(
            {"fetched_at": utc_now().isoformat(), "source": "sporttery.cn", "body": document["body"]},
            snapshot_path(),
        )
        os.environ["DATA_SOURCE"] = "public"
        rows = [
            {"date": "2026-12-01", "home": "Southampton", "away": "QPR", "home_goals": 2, "away_goals": 0},
            {"date": "2026-12-05", "home": "Preston", "away": "Southampton", "home_goals": 1, "away_goals": 1},
            {"date": "2026-12-09", "home": "Wolves", "away": "Southampton", "home_goals": 0, "away_goals": 1},
            {"date": "2026-12-10", "home": "Southampton", "away": "Burnley", "home_goals": 5, "away_goals": 0},
            {"date": "2026-12-02", "home": "Burnley", "away": "Hull", "home_goals": 0, "away_goals": 1},
            {"date": "2026-11-20", "home": "Palmeiras", "away": "Santos", "home_goals": 3, "away_goals": 1},
            {"date": "2026-11-28", "home": "Flamengo", "away": "Palmeiras", "home_goals": 1, "away_goals": 0},
            {"date": "2026-11-20", "home": "Toluca", "away": "Atlas", "home_goals": 1, "away_goals": 1},
            {"date": "2026-12-01", "home": "Lens", "away": "Lille", "home_goals": 1, "away_goals": 0},
            {"date": "2026-12-01", "home": "LASK", "away": "Sturm Graz", "home_goals": 1, "away_goals": 0},
            {"date": "2026-12-05", "home": "Salzburg", "away": "LASK", "home_goals": 1, "away_goals": 1},
            {"date": "2026-12-09", "home": "LASK", "away": "Fenerbahce", "home_goals": 5, "away_goals": 0},
            {"date": "2026-11-20", "home": "Fenerbahce", "away": "Besiktas", "home_goals": 2, "away_goals": 0},
            {"date": "2026-12-01", "home": "Besiktas", "away": "Fenerbahce", "home_goals": 0, "away_goals": 1},
            {"date": "2026-11-28", "home": "Bodo/Glimt", "away": "Brann", "home_goals": 3, "away_goals": 1},
        ]

        def history(**kwargs):
            return {
                "source": "football-data.co.uk",
                "matches": rows,
                "match_count": len(rows),
                "leagues": ["ELC:2627", "BRA:2627"],
                "errors": [],
            }

        def blocked(url, **kwargs):
            raise PublicSourceError("HTTP 567")

        banned = ("推荐", "主推", "串关", "建议投注", "置信度", "投注")
        with patch("src.data.public_sporttery.fetch_text", side_effect=blocked), patch(
            "src.data.public_history.load_historical_matches",
            side_effect=history,
        ), patch("urllib.request.urlopen") as urlopen:
            report9 = run_pipeline("2026-12-09")
            report10 = run_pipeline("2026-12-10")
            urlopen.assert_not_called()

        self.assertEqual(report9["fixtures_count"], 10)
        self.assertEqual(report9["predictions_count"], 10)
        self.assertEqual(report9["skipped_count"], 0)
        self.assertEqual(report9["sources"]["form"], "football-data.co.uk")
        self.assertEqual(report9["sources"]["history"], "football-data.co.uk")
        by_match = {item["match"]: item for item in report9["predictions"]}
        southampton = by_match["南安普敦 vs 伯恩利"]
        self.assertEqual(southampton["form"]["home"], "WD")
        self.assertEqual(southampton["form"]["away"], "L")
        self.assertEqual(southampton["form"]["source"], "football-data.co.uk")
        self.assertTrue(southampton["data_coverage"]["form_present"])
        self.assertTrue(southampton["data_coverage"]["history_present"])
        self.assertEqual(southampton["elo"]["blend"], "applied")
        expected = estimate_lambda(southampton["market_probs"], "WD", "L")
        self.assertEqual((southampton["lambda"]["home"], southampton["lambda"]["away"]), expected)
        bare = estimate_lambda(southampton["market_probs"], "", "")
        self.assertNotEqual(expected, bare)
        palms = by_match["帕梅拉斯 vs 托卢卡"]
        self.assertEqual(palms["form"]["home"], "WL")
        self.assertEqual(palms["form"]["away"], "D")
        self.assertEqual(palms["elo"]["blend"], "applied")
        self.assertEqual(palms["elo"]["source"], "football-data.co.uk")
        lask = by_match["LASK林茨 vs 费内巴切"]
        self.assertEqual(lask["form"]["home"], "WD")
        self.assertEqual(lask["form"]["away"], "WW")
        self.assertEqual(lask["form"]["source"], "football-data.co.uk")
        self.assertTrue(lask["data_coverage"]["form_present"])
        self.assertTrue(lask["data_coverage"]["history_present"])
        self.assertEqual(lask["elo"]["blend"], "applied")
        self.assertEqual(lask["elo"]["source"], "football-data.co.uk")
        self.assertIsNotNone(lask["elo"]["home"])
        self.assertIsNotNone(lask["elo"]["away"])
        lens = by_match["朗斯 vs 博德闪耀"]
        self.assertEqual(lens["form"]["home"], "W")
        self.assertEqual(lens["form"]["away"], "W")
        self.assertTrue(lens["data_coverage"]["form_present"])
        self.assertTrue(lens["data_coverage"]["history_present"])
        self.assertEqual(lens["elo"]["blend"], "applied")
        self.assertIsNotNone(lens["elo"]["home"])
        self.assertIsNotNone(lens["elo"]["away"])

        self.assertEqual(report10["fixtures_count"], 8)
        self.assertEqual(report10["predictions_count"], 7)
        self.assertEqual(report10["skipped_count"], 1)
        skipped = report10["skipped_fixtures"][0]
        self.assertEqual(skipped["match"], "伯恩茅斯 vs 比尔森")
        self.assertEqual(skipped["reason"], "no_odds")
        self.assertNotIn("伯恩茅斯 vs 比尔森", {item["match"] for item in report10["predictions"]})

        for day in ("2026-12-09", "2026-12-10"):
            markdown = Path(self._tmp.name, "reports", f"report_{day}.md").read_text(encoding="utf-8")
            stored = Path(self._tmp.name, "reports", f"report_{day}.json").read_text(encoding="utf-8")
            pushed = Path(self._tmp.name, "reports", f"push_{day}.txt").read_text(encoding="utf-8")
            self.assertIn("战绩 `football-data.co.uk`", markdown)
            self.assertIn("（football-data.co.uk）", markdown)
            for text in (markdown, stored, pushed):
                for word in banned:
                    self.assertNotIn(word, text)
        tenth = Path(self._tmp.name, "reports", "report_2026-12-10.md").read_text(encoding="utf-8")
        self.assertIn("数据不足，不输出概率", tenth)
        self.assertIn("伯恩茅斯 vs 比尔森: no_odds", tenth)
        self.assertNotIn("## 伯恩茅斯 vs 比尔森", tenth)

    def test_new_league_files_feed_elo_and_form_when_one_download_fails(self) -> None:
        from src.pipeline import _public_form

        turkey = (
            "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA\n"
            "T1,14/08/2026,19:00,Fenerbahce,Besiktas,2,1,1.80,3.40,4.50\n"
            "T1,22/08/2026,19:00,Galatasaray,Fenerbahce,1,1,2.10,3.30,3.40\n"
        )
        belgium = (
            "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"
            "B1,29/11/2026,Anderlecht,St. Gilloise,1,2\n"
        )
        extra = (
            "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,AvgCH,AvgCD,AvgCA\n"
            "Austria,Bundesliga,2026/2027,21/11/2026,17:00,LASK,Sturm Graz,2,1,H,1.90,3.40,4.00\n"
            "Austria,Bundesliga,2026/2027,29/11/2026,17:00,Sturm Graz,LASK,0,0,D,2.20,3.20,3.30\n"
            "Austria,Bundesliga,2026/2027,05/12/2026,17:00,Salzburg,LASK,1,1,D,1.70,3.80,4.60\n"
            "Austria,Bundesliga,2012/2013,01/08/2012,17:00,LASK,Salzburg,9,0,H,1.50,4.00,6.00\n"
            "Norway,Eliteserien,2026,28/11/2026,18:00,Bodo/Glimt,Brann,3,1,H,1.50,4.00,6.00\n"
            "Norway,Eliteserien,2026,05/12/2026,18:00,Aalesund,Bodo/Glimt,1,4,A,4.50,3.80,1.70\n"
            "Poland,Ekstraklasa,2026/2027,29/11/2026,18:00,Jagiellonia,Legia,1,0,H,2.00,3.20,3.80\n"
            "Poland,Ekstraklasa,2026/2027,06/12/2026,18:00,Piast Gliwice,Jagiellonia,0,1,A,2.40,3.20,2.90\n"
        )
        parsed_turkey = parse_csv(turkey, league="T1", division="T1")
        self.assertEqual(parsed_turkey[0]["closing_odds_source"], "AvgC")
        self.assertEqual(parsed_turkey[0]["league"], "T1")
        parsed_extra = parse_csv(extra, league="AUT", division="AUT")
        by_pair = {(row["date"], row["home"]) for row in parsed_extra}
        self.assertIn(("2012-08-01", "LASK"), by_pair)
        self.assertEqual({row["league"] for row in parsed_extra if row["home"] == "LASK" or row["away"] == "LASK"}, {"AUT"})
        self.assertIn("NOR", {row["league"] for row in parsed_extra})
        self.assertIn("POL", {row["league"] for row in parsed_extra})

        def transport(url, headers, timeout):
            if url.endswith("/T1.csv"):
                return 404, "missing"
            if url.endswith("/new/AUT.csv"):
                return 200, extra
            if url.endswith("/E0.csv"):
                return 200, E0_CSV
            if url.endswith("/B1.csv"):
                return 200, belgium
            return 200, "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG\n"

        loaded = load_historical_matches(
            leagues=(("PL", "E0"), ("T1", "T1"), ("B1", "B1"), ("AUT", "AUT")),
            seasons=("2627",),
            transport=transport,
            pause_seconds=0,
        )
        self.assertTrue(any(item["division"] == "T1" for item in loaded["errors"]))
        self.assertGreater(loaded["match_count"], 0)
        homes = {row["home"] for row in loaded["matches"]}
        self.assertIn("Arsenal", homes)
        self.assertIn("LASK", homes)
        self.assertIn("Anderlecht", homes)
        self.assertNotIn("Fenerbahce", homes)
        lask_days = [row["date"] for row in loaded["matches"] if row["home"] == "LASK" or row["away"] == "LASK"]
        self.assertNotIn("2012-08-01", lask_days)
        rows = [*parsed_turkey, *parse_csv(belgium, league="B1", division="B1"), *parsed_extra]
        rows = [row for row in rows if row["date"] >= "2026-08-01"]
        table = elo_ratings(rows)
        self.assertEqual(lookup_elo("费内巴切", table), table["Fenerbahce"]["rating"])
        self.assertEqual(lookup_elo("贝西克塔", table), table["Besiktas"]["rating"])
        self.assertEqual(lookup_elo("博德闪耀", table), table["Bodo/Glimt"]["rating"])
        self.assertEqual(lookup_elo("LASK林茨", table), table["LASK"]["rating"])
        self.assertEqual(lookup_elo("格风暴", table), table["Sturm Graz"]["rating"])
        self.assertEqual(lookup_elo("安德莱赫特", table), table["Anderlecht"]["rating"])
        self.assertEqual(lookup_elo("圣吉联合", table), table["St. Gilloise"]["rating"])
        self.assertEqual(lookup_elo("比亚韦", table), table["Jagiellonia"]["rating"])
        self.assertNotEqual(lookup_elo("费内巴切", table), lookup_elo("贝西克塔", table))
        self.assertEqual(recent_form(rows, "LASK林茨", before="2026-12-10")["form_string"], "WDD")
        self.assertEqual(recent_form(rows, "费内巴切", before="2026-12-10")["form_string"], "WD")
        self.assertEqual(recent_form(rows, "博德闪耀", before="2026-12-10")["form_string"], "WW")
        self.assertEqual(recent_form(rows, "比亚韦斯托克", before="2026-12-10")["form_string"], "WW")
        self.assertEqual(recent_form(rows, "安德莱", before="2026-12-10")["form_string"], "L")
        self.assertEqual(recent_form(rows, "圣吉尔联合", before="2026-12-10")["form_string"], "W")
        same_day = rows + [
            {"date": "2026-12-09", "home": "LASK", "away": "Fenerbahce", "home_goals": 5, "away_goals": 0}
        ]
        formed = _public_form(
            same_day,
            "LASK",
            "LASK林茨",
            "Fenerbahce",
            "费内巴切",
            "2026-12-09T20:00:00Z",
            "2026-12-09",
        )
        self.assertEqual(formed["home"]["form_string"], "WDD")
        self.assertEqual(formed["away"]["form_string"], "WD")
        self.assertNotIn("5-0", [item["score"] for item in formed["home"]["recent"] + formed["away"]["recent"]])


if __name__ == "__main__":
    unittest.main()
