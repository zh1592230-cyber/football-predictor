"""Daily predictions stay on the Jingcai sales day.

External league fixtures can enrich a matching Jingcai match. They are not
added when the names or kickoff window do not line up, and a missing slate
does not fall through to those leagues.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from src.data.jingcai_scope import (
    REASON_EMPTY,
    REASON_UNAVAILABLE,
    empty_jingcai_scope,
    jingcai_only_enabled,
    restrict_daily_fixtures,
)
from src.data.public_sporttery import snapshot_path
from src.pipeline import run_pipeline
from src.runtime_config import (
    FOOTBALL_DATA_KEY_ENV,
    ODDS_API_KEY_ENV,
    ODDS_API_SPORTS_ENV,
    RELEASE_VERSION,
    load_project_config,
)
from src.utils import utc_now

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-06-19"
NEAR = "2026-06-19T12:00:00Z"
FAR = "2026-06-21T12:00:00Z"
ODDS_KEY = "odds-test-key-9f3c"
FOOTBALL_KEY = "football-test-key-placeholder"


def _fixture(home: str, away: str, kickoff: str, *, home_id: int, away_id: int, code: str = "PL") -> dict:
    return {
        "id": home_id * 1000 + away_id,
        "utcDate": kickoff,
        "status": "TIMED",
        "competition": {"id": 2021, "name": code, "code": code},
        "homeTeam": {"id": home_id, "name": home, "shortName": home},
        "awayTeam": {"id": away_id, "name": away, "shortName": away},
        "source": "sporttery.cn",
    }


def _odds(home: str, away: str, kickoff: str, prices: tuple[float, float, float], sport: str = "soccer_epl") -> dict:
    home_price, draw_price, away_price = prices
    inverse = {"home": 1.0 / home_price, "draw": 1.0 / draw_price, "away": 1.0 / away_price}
    total = sum(inverse.values())
    return {
        "sport_key": sport,
        "home_team": home,
        "away_team": away,
        "commence_time": kickoff,
        "avg_odds": {"home": home_price, "draw": draw_price, "away": away_price},
        "implied_probs": {key: round(value / total, 4) for key, value in inverse.items()},
        "bookmaker_count": 4,
        "source": "the-odds-api",
    }


def _calculator(business_date: str = DAY) -> dict:
    def match(match_id: int, home: str, away: str, clock: str, prices: tuple[str, str, str]) -> dict:
        return {
            "matchId": match_id,
            "businessDate": business_date,
            "matchDate": business_date,
            "matchTime": clock,
            "matchStatus": "Selling",
            "leagueAbbName": "英超",
            "leagueAllName": "英格兰超级联赛",
            "homeTeamAllName": home,
            "homeTeamAbbName": home,
            "awayTeamAllName": away,
            "awayTeamAbbName": away,
            "had": {"h": prices[0], "d": prices[1], "a": prices[2]},
        }

    return {
        "success": True,
        "errorCode": "0",
        "value": {
            "matchInfoList": [
                {
                    "businessDate": business_date,
                    "subMatchList": [
                        match(1, "阿森纳", "切尔西", "20:00:00", ("1.80", "3.50", "5.00")),
                        match(2, "利物浦", "埃弗顿", "23:00:00", ("2.10", "3.40", "3.40")),
                    ],
                }
            ]
        },
    }


class _Resp:
    def __init__(self, payload, headers=None, status=200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = headers or {}
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _url(req) -> str:
    if isinstance(req, urllib.request.Request):
        return req.full_url
    return str(req)


class JingcaiScopeUnitTests(unittest.TestCase):
    def test_default_model_and_flag_stay_on_v098(self) -> None:
        config = load_project_config()
        self.assertEqual(RELEASE_VERSION, "0.9.8")
        self.assertEqual(config["project"]["version"], "0.9.8")
        self.assertEqual(config["model"]["settings_file"], "configs/MODEL_settings_v0.9.8.json")
        self.assertTrue(config["pipeline"]["jingcai_only"])
        self.assertTrue(jingcai_only_enabled(config))
        settings = json.loads((ROOT / "configs" / "MODEL_settings_v0.9.8.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["version"], "0.9.8")
        workflow = (ROOT / ".github" / "workflows" / "daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertIn('JINGCAI_ONLY: "true"', workflow)
        self.assertIn("jingcai_only: true", (ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        walkforward = (ROOT / "src" / "backtest" / "walkforward.py").read_text(encoding="utf-8")
        self.assertNotIn("jingcai_only", walkforward)

    def test_external_rows_enrich_only_inside_the_kickoff_window(self) -> None:
        jingcai_fixtures = {
            "target_date": DAY,
            "source": "sporttery.cn",
            "matches": [
                _fixture("阿森纳", "切尔西", NEAR, home_id=1, away_id=2),
            ],
        }
        jingcai_odds = {
            "source": "sporttery.cn",
            "matches": [
                {
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "commence_time": NEAR,
                    "implied_probs": {"home": 0.61, "draw": 0.22, "away": 0.17},
                    "source": "sporttery.cn",
                    "sport_key": "jingcai",
                }
            ],
        }
        api_fixtures = [
            _fixture("Arsenal FC", "Chelsea FC", NEAR, home_id=57, away_id=61),
            _fixture("Arsenal FC", "Chelsea FC", FAR, home_id=57, away_id=61),
            _fixture("Coventry City", "Hull City", NEAR, home_id=100, away_id=101),
        ]
        near = _odds("Arsenal", "Chelsea", NEAR, (2.5, 3.2, 2.8))
        far = _odds("Arsenal", "Chelsea", FAR, (9.0, 4.0, 1.3))
        other = _odds("Coventry City", "Hull City", NEAR, (1.7, 3.6, 4.8))
        swapped = _odds("Chelsea", "Arsenal", NEAR, (3.1, 3.3, 2.2))
        restricted = restrict_daily_fixtures(
            jingcai_fixtures,
            jingcai_odds,
            api_fixtures,
            [near, far, other, swapped],
        )
        self.assertEqual(restricted["fixtures"]["count"], 1)
        kept = restricted["fixtures"]["matches"][0]
        self.assertEqual(kept["homeTeam"]["name"], "阿森纳")
        self.assertEqual(kept["external_team_ids"]["home"], 57)
        self.assertEqual(kept["external_team_ids"]["away"], 61)
        self.assertEqual(kept["external_team_ids"]["source"], "football-data.org")
        priced = restricted["odds"]["matches"][0]
        self.assertEqual(priced["enriched_from"], "the-odds-api")
        self.assertEqual(priced["home_team"], "阿森纳")
        self.assertAlmostEqual(priced["implied_probs"]["home"], near["implied_probs"]["home"])
        self.assertNotAlmostEqual(priced["implied_probs"]["home"], 0.61)
        labels = {(row["match"], row["reason"], row["source"]) for row in restricted["excluded_non_jingcai"]}
        self.assertIn(("Coventry City vs Hull City", "not_on_jingcai_slate", "football-data.org"), labels)
        self.assertIn(("Coventry City vs Hull City", "not_on_jingcai_slate", "the-odds-api"), labels)
        self.assertIn(("Arsenal vs Chelsea", "kickoff_outside_window", "the-odds-api"), labels)
        self.assertIn(("Chelsea vs Arsenal", "not_on_jingcai_slate", "the-odds-api"), labels)
        self.assertTrue(restricted["enriched"][0]["odds"])
        self.assertTrue(restricted["enriched"][0]["form"])

    def test_empty_external_totals_keep_the_jingcai_goal_bucket(self) -> None:
        jingcai_fixtures = {
            "target_date": DAY,
            "source": "sporttery.cn",
            "matches": [_fixture("阿森纳", "切尔西", NEAR, home_id=1, away_id=2)],
        }
        jingcai_totals = {"over_avg": None, "under_avg": None, "over_implied": 0.55}
        jingcai_odds = {
            "source": "sporttery.cn",
            "matches": [
                {
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "commence_time": NEAR,
                    "implied_probs": {"home": 0.61, "draw": 0.22, "away": 0.17},
                    "totals": jingcai_totals,
                    "source": "sporttery.cn",
                    "sport_key": "jingcai",
                }
            ],
        }
        external = _odds("Arsenal", "Chelsea", NEAR, (2.5, 3.2, 2.8))
        external["totals"] = {"over_avg": None, "under_avg": None, "over_implied": None}
        kept = restrict_daily_fixtures(
            jingcai_fixtures,
            jingcai_odds,
            [_fixture("Arsenal FC", "Chelsea FC", NEAR, home_id=57, away_id=61)],
            [external],
        )["odds"]["matches"][0]
        self.assertEqual(kept["enriched_from"], "the-odds-api")
        self.assertEqual(kept["totals"], jingcai_totals)
        priced = _odds("Arsenal", "Chelsea", NEAR, (2.5, 3.2, 2.8))
        priced["totals"] = {"over_avg": 1.91, "under_avg": 1.91, "over_implied": 0.5}
        replaced = restrict_daily_fixtures(
            jingcai_fixtures,
            jingcai_odds,
            [],
            [priced],
        )["odds"]["matches"][0]
        self.assertEqual(replaced["totals"]["over_avg"], 1.91)

    def test_empty_slate_lists_external_rows_as_excluded(self) -> None:
        scope = empty_jingcai_scope(
            DAY,
            status="unavailable",
            reason=REASON_UNAVAILABLE,
            api_fixtures=[_fixture("Coventry City", "Hull City", NEAR, home_id=100, away_id=101)],
            api_odds=[_odds("Coventry City", "Hull City", NEAR, (1.7, 3.6, 4.8))],
        )
        self.assertEqual(scope["fixtures"]["count"], 0)
        self.assertEqual(scope["odds"]["matches"], [])
        self.assertTrue(scope["withhold_non_jingcai"])
        self.assertIn("Jingcai-only", scope["reason"])
        self.assertIn("fresh Jingcai slate", scope["reason"])
        names = {row["match"] for row in scope["excluded_non_jingcai"]}
        self.assertIn("Coventry City vs Hull City", names)


class JingcaiDailyPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        names = (
            "FOOTBALL_DATA_ROOT",
            "DATA_SOURCE",
            "JINGCAI_ONLY",
            ODDS_API_KEY_ENV,
            FOOTBALL_DATA_KEY_ENV,
            ODDS_API_SPORTS_ENV,
        )
        self._env = {name: os.environ.get(name) for name in names}
        os.environ["FOOTBALL_DATA_ROOT"] = self._tmp.name
        for name in names:
            if name != "FOOTBALL_DATA_ROOT":
                os.environ.pop(name, None)
        self.hosts: list[str] = []

    def tearDown(self) -> None:
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def _odds_payload(self):
        def event(home, away, commence):
            return {"id": f"{home}-{commence}", "home_team": home, "away_team": away, "commence_time": commence}

        def book(home, away, prices):
            return {
                "id": home,
                "sport_key": "soccer_epl",
                "commence_time": NEAR if home != "Arsenal-far" else FAR,
                "home_team": home,
                "away_team": away,
                "bookmakers": [
                    {
                        "key": "pinnacle",
                        "markets": [
                            {
                                "key": "h2h",
                                "outcomes": [
                                    {"name": home, "price": prices[0]},
                                    {"name": away, "price": prices[2]},
                                    {"name": "Draw", "price": prices[1]},
                                ],
                            }
                        ],
                    }
                ],
            }

        events = [
            event("Arsenal", "Chelsea", NEAR),
            event("Arsenal", "Chelsea", FAR),
            event("Coventry City", "Hull City", NEAR),
        ]
        odds = [
            book("Arsenal", "Chelsea", (2.5, 3.2, 2.8)),
            {
                **book("Arsenal", "Chelsea", (9.0, 4.0, 1.3)),
                "commence_time": FAR,
                "id": "far",
            },
            book("Coventry City", "Hull City", (1.7, 3.6, 4.8)),
        ]
        # The second Arsenal row must carry the later kickoff. book() stamps NEAR
        # whenever the home name is Arsenal, so set it again after spreading.
        odds[1]["commence_time"] = FAR
        return events, odds

    def _urlopen(self, req, timeout=15):
        url = _url(req)
        parsed = urllib.parse.urlparse(url)
        self.hosts.append(parsed.netloc)
        quota = {
            "x-requests-remaining": "490",
            "x-requests-used": "10",
            "x-requests-last": "2",
        }
        if parsed.netloc == "api.the-odds-api.com":
            events, odds = self._odds_payload()
            if parsed.path == "/v4/sports":
                return _Resp([{"key": "soccer_epl", "active": True, "group": "Soccer"}], quota)
            if parsed.path.endswith("/events"):
                return _Resp(events, quota)
            if parsed.path.endswith("/odds"):
                return _Resp(odds, quota)
            raise AssertionError(parsed.path)
        if parsed.netloc == "api.football-data.org":
            if parsed.path.endswith("/matches") and "/teams/" not in parsed.path:
                return _Resp(
                    {
                        "matches": [
                            _fixture("Arsenal FC", "Chelsea FC", NEAR, home_id=57, away_id=61),
                            _fixture("Coventry City", "Hull City", NEAR, home_id=100, away_id=101),
                            _fixture("Arsenal FC", "Chelsea FC", FAR, home_id=57, away_id=61),
                        ]
                    }
                )
            if parsed.path.startswith("/v4/teams/") and parsed.path.endswith("/matches"):
                team_id = int(parsed.path.split("/")[3])
                if team_id == 57:
                    score = {"home": 2, "away": 0}
                    home_id, away_id = 57, 61
                else:
                    score = {"home": 0, "away": 1}
                    home_id, away_id = 57, team_id
                return _Resp(
                    {
                        "matches": [
                            {
                                "utcDate": "2026-06-01T15:00:00Z",
                                "status": "FINISHED",
                                "homeTeam": {"id": home_id, "shortName": "Home"},
                                "awayTeam": {"id": away_id, "shortName": "Away"},
                                "score": {"fullTime": score},
                            }
                        ]
                    }
                )
            if parsed.path.endswith("/standings"):
                return _Resp({"standings": []})
            raise AssertionError(parsed.path)
        raise AssertionError(parsed.netloc)

    def _run(self, source: str, transport):
        os.environ["DATA_SOURCE"] = source
        os.environ[ODDS_API_KEY_ENV] = ODDS_KEY
        os.environ[FOOTBALL_DATA_KEY_ENV] = FOOTBALL_KEY
        os.environ[ODDS_API_SPORTS_ENV] = "soccer_epl"
        os.environ["JINGCAI_ONLY"] = "true"
        buffer = io.StringIO()
        with redirect_stdout(buffer), patch("urllib.request.urlopen", side_effect=self._urlopen), patch(
            "src.data.odds_collector.time.sleep"
        ), patch("src.data.public_sporttery.fetch_text", side_effect=transport):
            report = run_pipeline(DAY)
        log = buffer.getvalue()
        self.assertNotIn(ODDS_KEY, log)
        self.assertNotIn(ODDS_KEY, json.dumps(report))
        self.assertNotIn(FOOTBALL_KEY, log)
        return report, log

    def test_keys_and_auto_keep_jingcai_matches_and_drop_the_rest(self) -> None:
        for source in ("keys", "auto"):
            with self.subTest(source=source):
                self.hosts.clear()

                def transport(url, **_kwargs):
                    self.assertIn("getMatchCalculator", url)
                    return json.dumps(_calculator())

                report, log = self._run(source, transport)
                names = [item["match"] for item in report["predictions"]]
                self.assertEqual(names, ["阿森纳 vs 切尔西", "利物浦 vs 埃弗顿"])
                by_name = {item["match"]: item for item in report["predictions"]}
                arsenal = by_name["阿森纳 vs 切尔西"]
                liverpool = by_name["利物浦 vs 埃弗顿"]
                self.assertEqual(arsenal["provenance"]["enriched_from"], "the-odds-api")
                self.assertTrue(arsenal["provenance"]["jingcai_fixture"])
                self.assertFalse(arsenal["provenance"]["jingcai_odds"])
                self.assertEqual(arsenal["provenance"]["fixture_source"], "sporttery.cn")
                self.assertGreater(arsenal["market_probs"]["home"], 0.30)
                self.assertLess(arsenal["market_probs"]["home"], 0.50)
                self.assertEqual(arsenal["form"]["source"], "football-data.org")
                self.assertEqual(arsenal["form"]["home"], "W")
                self.assertEqual(arsenal["form"]["away"], "W")
                self.assertEqual(liverpool["odds_source"], "sporttery.cn")
                self.assertTrue(liverpool["provenance"]["jingcai_odds"])
                self.assertTrue(liverpool["provenance"]["jingcai_fixture"])
                self.assertNotIn("enriched_from", liverpool["provenance"])
                self.assertIsNone(liverpool["form"]["source"])
                self.assertNotIn("Coventry", " ".join(names))
                self.assertNotIn("Hull", " ".join(names))
                excluded = report["jingcai_scope"]["excluded_non_jingcai"]
                excluded_names = {row["match"] for row in excluded}
                self.assertIn("Coventry City vs Hull City", excluded_names)
                self.assertTrue(any(row["reason"] == "kickoff_outside_window" for row in excluded))
                self.assertEqual(report["model_version"], "0.9.8")
                self.assertEqual(report["sources"]["fixture_scope"], "jingcai")
                self.assertEqual(report["sources"]["schedule"], "sporttery.cn")
                self.assertEqual(report["sources"]["odds"], "sporttery.cn+the-odds-api")
                self.assertIn("api.football-data.org", self.hosts)
                self.assertIn("竞彩销售日", log)
                markdown = Path(self._tmp.name, "reports", f"report_{DAY}.md").read_text(encoding="utf-8")
                self.assertIn("赛程范围: 竞彩足球销售日", markdown)
                self.assertIn("Coventry City vs Hull City", markdown)
                self.assertNotIn("主推", markdown)
                self.assertNotIn("投注", markdown)

    def test_missing_slate_predicts_nothing_from_the_api_list(self) -> None:
        from src.data.public_http import PublicSourceError

        def blocked(url, **_kwargs):
            raise PublicSourceError("HTTP 567")

        report, log = self._run("keys", blocked)
        self.assertEqual(report["predictions_count"], 0)
        self.assertEqual(report["status"], "jingcai_slate_unavailable")
        self.assertIn("Jingcai-only", report["empty_reason"])
        self.assertIn("fresh Jingcai slate", report["empty_reason"])
        self.assertEqual(report["jingcai_scope"]["status"], "unavailable")
        excluded = {row["match"] for row in report["jingcai_scope"]["excluded_non_jingcai"]}
        self.assertIn("Coventry City vs Hull City", excluded)
        self.assertIn("Arsenal vs Chelsea", excluded)
        self.assertNotIn("api.football-data.org", self.hosts)
        saved = json.loads(Path(self._tmp.name, "raw", DAY, "fixtures.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["count"], 0)
        markdown = Path(self._tmp.name, "reports", f"report_{DAY}.md").read_text(encoding="utf-8")
        self.assertIn("Jingcai-only", markdown)
        self.assertIn("fresh Jingcai slate", markdown)
        self.assertIn("Coventry City vs Hull City", markdown)
        self.assertNotIn("api.football-data.org", log)
        self.assertIn(REASON_UNAVAILABLE, log)

    def test_stale_snapshot_is_not_a_fallback_into_other_leagues(self) -> None:
        from src.data.public_http import PublicSourceError

        stale = {
            "fetched_at": (utc_now() - timedelta(hours=40)).isoformat(),
            "source": "sporttery.cn",
            "body": _calculator(),
        }
        path = snapshot_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stale), encoding="utf-8")

        def blocked(url, **_kwargs):
            raise PublicSourceError("HTTP 567")

        report, _log = self._run("auto", blocked)
        self.assertEqual(report["predictions_count"], 0)
        self.assertEqual(report["status"], "jingcai_slate_unavailable")
        self.assertIn("fresh Jingcai slate", report["empty_reason"])
        self.assertNotIn("api.football-data.org", self.hosts)
        self.assertTrue(report["jingcai_scope"]["withhold_non_jingcai"])
        names = {row["match"] for row in report["jingcai_scope"]["excluded_non_jingcai"]}
        self.assertIn("Coventry City vs Hull City", names)

    def test_failed_slate_keeps_raw_files_when_the_report_already_has_probabilities(self) -> None:
        from src.data.public_http import PublicSourceError

        raw = Path(self._tmp.name) / "raw" / DAY
        reports = Path(self._tmp.name) / "reports"
        raw.mkdir(parents=True)
        reports.mkdir(parents=True)
        fixtures = {
            "target_date": DAY,
            "count": 1,
            "matches": [_fixture("阿森纳", "切尔西", NEAR, home_id=1, away_id=2)],
        }
        odds = {
            "matches": [
                {
                    "home_team": "阿森纳",
                    "away_team": "切尔西",
                    "implied_probs": {"home": 0.5, "draw": 0.25, "away": 0.25},
                    "totals": {"over_implied": 0.55},
                    "source": "sporttery.cn",
                }
            ]
        }
        (raw / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")
        (raw / "odds.json").write_text(json.dumps(odds), encoding="utf-8")
        (reports / f"report_{DAY}.json").write_text(
            json.dumps(
                {
                    "date": DAY,
                    "predictions": [{"match": "阿森纳 vs 切尔西"}],
                    "predictions_count": 1,
                    "marker": "kept-report",
                }
            ),
            encoding="utf-8",
        )

        def blocked(url, **_kwargs):
            raise PublicSourceError("HTTP 567")

        report, log = self._run("keys", blocked)
        self.assertEqual(report.get("marker"), "kept-report")
        self.assertEqual(report["predictions_count"], 1)
        self.assertIn("保留已有赛程和赔率", log)
        self.assertEqual(
            json.loads((raw / "fixtures.json").read_text(encoding="utf-8"))["count"],
            1,
        )
        self.assertEqual(
            json.loads((raw / "odds.json").read_text(encoding="utf-8"))["matches"][0]["totals"]["over_implied"],
            0.55,
        )

    def test_fresh_snapshot_can_enrich_when_the_live_page_is_blocked(self) -> None:
        from src.data.public_http import PublicSourceError
        from src.data.public_sporttery import body_sha256

        body = _calculator()
        saved = {
            "fetched_at": utc_now().isoformat(),
            "source": "sporttery.cn",
            "sha256": body_sha256(body),
            "body": body,
        }
        path = snapshot_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved), encoding="utf-8")

        def blocked(url, **_kwargs):
            raise PublicSourceError("HTTP 567")

        report, _log = self._run("keys", blocked)
        names = [item["match"] for item in report["predictions"]]
        self.assertEqual(names, ["阿森纳 vs 切尔西", "利物浦 vs 埃弗顿"])
        self.assertEqual(report["sources"]["schedule_fallback"], "committed_snapshot")
        self.assertEqual(report["predictions"][0]["form"]["home"], "W")
        self.assertNotIn("Coventry", " ".join(names))

    def test_zero_business_date_fixtures_do_not_leak_api_matches(self) -> None:
        def transport(url, **_kwargs):
            return json.dumps(_calculator("2026-01-01"))

        report, log = self._run("keys", transport)
        self.assertEqual(report["predictions_count"], 0)
        self.assertEqual(report["jingcai_scope"]["status"], "empty")
        self.assertIn("businessDate", report["empty_reason"])
        self.assertIn("Jingcai-only", report["empty_reason"])
        self.assertIn(REASON_EMPTY, log)
        self.assertNotIn("api.football-data.org", self.hosts)
        excluded = {row["match"] for row in report["jingcai_scope"]["excluded_non_jingcai"]}
        self.assertIn("Coventry City vs Hull City", excluded)
        self.assertIn("Arsenal vs Chelsea", excluded)


if __name__ == "__main__":
    unittest.main()
