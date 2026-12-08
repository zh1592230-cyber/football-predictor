"""Quota headers, fatal odds errors, inactive skips, and auto fallback.

HTTP is mocked. The placeholder key must not show up in logs, meta, or reports.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

from src.data.odds_collector import (
    DEFAULT_SPORT_KEYS,
    LEAGUE_TO_SPORT,
    OddsCollector,
    OddsSourceError,
    quota_cost,
    redact_secrets,
)
from src.pipeline import run_pipeline
from src.runtime_config import (
    FOOTBALL_DATA_KEY_ENV,
    ODDS_API_KEY_ENV,
    ODDS_API_MARKETS_ENV,
    ODDS_API_REGIONS_ENV,
    ODDS_API_SPORTS_ENV,
    load_project_config,
)

ROOT = Path(__file__).resolve().parents[1]
CALCULATOR = json.loads(
    (ROOT / "tests" / "fixtures" / "public" / "sporttery_calculator.json").read_text(encoding="utf-8")
)
KEY = "odds-test-key-9f3c"
DAY = "2026-06-19"
COMMENCE = "2026-06-19T12:00:00Z"
_QUERY_NAME = "api" + "Key"


def _headers(remaining="480", used="20", last="0"):
    return {
        "x-requests-remaining": remaining,
        "x-requests-used": used,
        "x-requests-last": last,
    }


class _Resp:
    def __init__(self, payload, headers, status=200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = headers
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _http_error(url, code, error_code, message, headers):
    body = json.dumps({"error_code": error_code, "message": message}).encode("utf-8")
    raise urllib.error.HTTPError(url, code, "error", headers, io.BytesIO(body))


def _sports(flags):
    return [{"key": key, "active": active, "group": "Soccer"} for key, active in flags.items()]


def _events(commence=COMMENCE):
    return [
        {
            "id": "evt-1",
            "commence_time": commence,
            "home_team": "Coventry City",
            "away_team": "Hull City",
        }
    ]


def _odds(sport_key="soccer_epl"):
    home, away = "Coventry City", "Hull City"
    return [
        {
            "id": "evt-1",
            "sport_key": sport_key,
            "commence_time": COMMENCE,
            "home_team": home,
            "away_team": away,
            "bookmakers": [
                {
                    "key": "pinnacle",
                    "markets": [
                        {
                            "key": "h2h",
                            "outcomes": [
                                {"name": home, "price": 2.1},
                                {"name": away, "price": 3.4},
                                {"name": "Draw", "price": 3.3},
                            ],
                        },
                        {
                            "key": "totals",
                            "outcomes": [
                                {"name": "Over", "price": 1.91},
                                {"name": "Under", "price": 1.91},
                            ],
                        },
                    ],
                }
            ],
        }
    ]


def _request_url(req):
    if isinstance(req, urllib.request.Request):
        return req.full_url
    return req


class OddsQuotaTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        names = (
            "FOOTBALL_DATA_ROOT",
            "DATA_SOURCE",
            ODDS_API_KEY_ENV,
            FOOTBALL_DATA_KEY_ENV,
            ODDS_API_REGIONS_ENV,
            ODDS_API_MARKETS_ENV,
            ODDS_API_SPORTS_ENV,
        )
        self._env = {name: os.environ.get(name) for name in names}
        os.environ["FOOTBALL_DATA_ROOT"] = self._tmp.name
        for name in names:
            if name != "FOOTBALL_DATA_ROOT":
                os.environ.pop(name, None)
        self.public_calls = 0

    def tearDown(self) -> None:
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def _collector(self, sports):
        os.environ[ODDS_API_KEY_ENV] = KEY
        config = load_project_config()
        odds = config["api"]["the_odds_api"]
        odds["key"] = KEY
        odds["sports"] = list(sports)
        odds["pause_seconds"] = 0
        odds["regions"] = "eu"
        odds["markets"] = "h2h,totals"
        return OddsCollector(config)

    def _run(self, collector, urlopen, sports=None):
        buffer = io.StringIO()
        with redirect_stdout(buffer), patch("urllib.request.urlopen", side_effect=urlopen):
            data = collector.collect_today_major(sport_keys=sports, target_date=DAY)
        log = buffer.getvalue()
        self.assertNotIn(KEY, log)
        self.assertNotIn(_QUERY_NAME + "=" + KEY, log)
        return data, log

    def test_default_budget_fits_free_tier_and_maps_new_leagues(self) -> None:
        config = load_project_config()
        odds = config["api"]["the_odds_api"]
        self.assertEqual(odds["regions"], "eu")
        self.assertEqual(odds["markets"], "h2h,totals")
        self.assertEqual(odds["sports"], DEFAULT_SPORT_KEYS)
        self.assertIn("soccer_efl_champ", odds["sports"])
        self.assertNotIn("soccer_japan_j_league", odds["sports"])
        self.assertEqual(LEAGUE_TO_SPORT["ELC"], "soccer_efl_champ")
        self.assertEqual(LEAGUE_TO_SPORT["J1"], "soccer_japan_j_league")
        per_call = quota_cost(odds["regions"], odds["markets"])
        self.assertEqual(per_call, 2)
        self.assertEqual(per_call * len(odds["sports"]), 16)
        self.assertLessEqual(16 * 30, 500)
        self.assertGreater(18 * 30, 500)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("480", readme)
        self.assertIn("soccer_efl_champ", readme)
        self.assertIn("soccer_japan_j_league", readme)
        self.assertIn("odds_route", readme)

    def test_env_overrides_regions_markets_and_sports(self) -> None:
        os.environ[ODDS_API_REGIONS_ENV] = "eu,uk"
        os.environ[ODDS_API_MARKETS_ENV] = "h2h"
        os.environ[ODDS_API_SPORTS_ENV] = "soccer_japan_j_league,soccer_epl"
        config = load_project_config()
        odds = config["api"]["the_odds_api"]
        self.assertEqual(odds["regions"], "eu,uk")
        self.assertEqual(odds["markets"], "h2h")
        self.assertEqual(odds["sports"], ["soccer_japan_j_league", "soccer_epl"])
        self.assertEqual(quota_cost(odds["regions"], odds["markets"]), 2)

    def test_redact_removes_key_and_query(self) -> None:
        url = "https://api.the-odds-api.com/v4/sports?" + _QUERY_NAME + "=" + KEY + "&regions=eu"
        text = redact_secrets("boom " + url, KEY)
        self.assertNotIn(KEY, text)
        self.assertIn("[REDACTED]", text)

    def test_200_records_quota_headers_and_parses_totals(self) -> None:
        collector = self._collector(["soccer_epl"])
        paths = []

        def urlopen(req, timeout=15):
            url = _request_url(req)
            parsed = urllib.parse.urlparse(url)
            paths.append(parsed.path)
            query = urllib.parse.parse_qs(parsed.query)
            self.assertEqual(query.get(_QUERY_NAME), [KEY])
            if parsed.path == "/v4/sports":
                self.assertEqual(query.get("all"), ["true"])
                return _Resp(_sports({"soccer_epl": True}), _headers("500", "0", "0"))
            if parsed.path.endswith("/events"):
                return _Resp(_events(), _headers("500", "0", "0"))
            if parsed.path.endswith("/odds"):
                return _Resp(_odds(), _headers("498", "2", "2"))
            raise AssertionError(parsed.path)

        data, log = self._run(collector, urlopen, ["soccer_epl"])
        self.assertIn("remaining=498", log)
        self.assertIn("used=2", log)
        self.assertIn("last=2", log)
        self.assertEqual(len(data["matches"]), 1)
        self.assertEqual(data["matches"][0]["league"], "PL")
        self.assertIsNotNone(data["matches"][0]["totals"]["over_implied"])
        self.assertTrue(data["meta"]["usable"])
        self.assertEqual(data["meta"]["odds_calls"], 1)
        self.assertEqual(data["meta"]["quota"]["requests_remaining"], "498")
        self.assertEqual(data["meta"]["quota"]["requests_used"], "2")
        self.assertEqual(data["meta"]["quota"]["requests_last"], "2")
        meta_path = collector.save_meta(data, DAY)
        stored = Path(meta_path).read_text(encoding="utf-8")
        self.assertNotIn(KEY, stored)
        self.assertIn("498", stored)
        self.assertTrue(any(path.endswith("/odds") for path in paths))

    def _fatal_router(self, error_code, status, message):
        paths = []

        def urlopen(req, timeout=15):
            url = _request_url(req)
            parsed = urllib.parse.urlparse(url)
            paths.append(parsed.path)
            if parsed.path == "/v4/sports":
                return _Resp(
                    _sports({"soccer_epl": True, "soccer_efl_champ": True}),
                    _headers("20", "480", "0"),
                )
            if parsed.path.endswith("/events"):
                return _Resp(_events(), _headers("20", "480", "0"))
            if parsed.path.endswith("/odds"):
                if "soccer_epl" in parsed.path:
                    _http_error(url, status, error_code, message, _headers("20", "480", "0"))
                return _Resp(_odds("soccer_efl_champ"), _headers("18", "482", "2"))
            raise AssertionError(parsed.path)

        return urlopen, paths

    def test_401_invalid_key_stops_later_leagues(self) -> None:
        self._assert_fatal_stop(401, "INVALID_KEY", "rejected " + KEY, "invalid")

    def test_401_missing_key_stops_later_leagues(self) -> None:
        self._assert_fatal_stop(401, "MISSING_KEY", "parameter missing", "missing")

    def test_out_of_usage_credits_stops_later_leagues(self) -> None:
        self._assert_fatal_stop(401, "OUT_OF_USAGE_CREDITS", "quota reached", "exhausted")

    def _assert_fatal_stop(self, status, error_code, message, hint) -> None:
        collector = self._collector(["soccer_epl", "soccer_efl_champ"])
        urlopen, paths = self._fatal_router(error_code, status, message)
        data, log = self._run(collector, urlopen, ["soccer_epl", "soccer_efl_champ"])
        self.assertIn(error_code, log)
        self.assertIn(hint, log)
        self.assertIn("Stopping further league calls", log)
        self.assertFalse(any("soccer_efl_champ" in path for path in paths))
        self.assertFalse(data["meta"]["usable"])
        self.assertEqual(data["meta"]["unusable_reason"], error_code)
        self.assertEqual(data["meta"]["stopped_reason"], error_code)
        self.assertEqual(data["matches"], [])

    def test_429_is_logged_and_does_not_stop_the_next_league(self) -> None:
        collector = self._collector(["soccer_epl", "soccer_efl_champ"])
        paths = []

        def urlopen(req, timeout=15):
            url = _request_url(req)
            parsed = urllib.parse.urlparse(url)
            paths.append(parsed.path)
            if parsed.path == "/v4/sports":
                return _Resp(
                    _sports({"soccer_epl": True, "soccer_efl_champ": True}),
                    _headers(),
                )
            if parsed.path.endswith("/events"):
                return _Resp(_events(), _headers())
            if parsed.path.endswith("/odds") and "soccer_epl" in parsed.path:
                _http_error(url, 429, "EXCEEDED_FREQ_LIMIT", "slow down", _headers("480", "20", "0"))
            if parsed.path.endswith("/odds"):
                return _Resp(_odds("soccer_efl_champ"), _headers("478", "22", "2"))
            raise AssertionError(parsed.path)

        data, log = self._run(collector, urlopen, ["soccer_epl", "soccer_efl_champ"])
        self.assertIn("rate limited", log)
        self.assertNotIn("Stopping further league calls", log)
        self.assertTrue(any("soccer_efl_champ/odds" in path for path in paths))
        self.assertTrue(data["meta"]["usable"])
        self.assertEqual(len(data["matches"]), 1)
        self.assertEqual(data["matches"][0]["league"], "ELC")

    def test_inactive_league_skips_events_and_odds(self) -> None:
        collector = self._collector(["soccer_epl", "soccer_efl_champ"])
        paths = []

        def urlopen(req, timeout=15):
            parsed = urllib.parse.urlparse(_request_url(req))
            paths.append(parsed.path)
            if parsed.path == "/v4/sports":
                return _Resp(
                    _sports({"soccer_epl": True, "soccer_efl_champ": False}),
                    _headers("500", "0", "0"),
                )
            if parsed.path.endswith("/events"):
                return _Resp(_events(), _headers("500", "0", "0"))
            if parsed.path.endswith("/odds"):
                return _Resp(_odds(), _headers("498", "2", "2"))
            raise AssertionError(parsed.path)

        data, log = self._run(collector, urlopen, ["soccer_epl", "soccer_efl_champ"])
        self.assertIn("inactive", log)
        self.assertFalse(any("soccer_efl_champ" in path for path in paths))
        self.assertEqual(data["meta"]["skipped_inactive"], ["soccer_efl_champ"])
        self.assertEqual(data["meta"]["odds_calls"], 1)
        self.assertTrue(data["meta"]["usable"])

    def test_no_events_on_target_date_skips_odds(self) -> None:
        collector = self._collector(["soccer_epl"])
        paths = []

        def urlopen(req, timeout=15):
            parsed = urllib.parse.urlparse(_request_url(req))
            paths.append(parsed.path)
            if parsed.path == "/v4/sports":
                return _Resp(_sports({"soccer_epl": True}), _headers())
            if parsed.path.endswith("/events"):
                return _Resp(_events("2026-07-01T12:00:00Z"), _headers())
            if parsed.path.endswith("/odds"):
                return _Resp(_odds(), _headers("498", "2", "2"))
            raise AssertionError(parsed.path)

        data, log = self._run(collector, urlopen, ["soccer_epl"])
        self.assertIn("no events", log)
        self.assertFalse(any(path.endswith("/odds") for path in paths))
        self.assertEqual(data["meta"]["skipped_no_events"], ["soccer_epl"])
        self.assertEqual(data["meta"]["unusable_reason"], "no_events")
        self.assertEqual(data["meta"]["odds_calls"], 0)

    def test_url_error_log_does_not_contain_the_key(self) -> None:
        collector = self._collector(["soccer_epl"])

        def urlopen(req, timeout=15):
            raise urllib.error.URLError("failed " + _request_url(req))

        _data, log = self._run(collector, urlopen, ["soccer_epl"])
        self.assertIn("[REDACTED]", log)
        self.assertNotIn("Stopping further league calls", log)

    def _pipeline_router(self, odds_mode):
        paths = []
        hosts = []

        def urlopen(req, timeout=15):
            url = _request_url(req)
            parsed = urllib.parse.urlparse(url)
            hosts.append(parsed.netloc)
            paths.append(parsed.path)
            if parsed.netloc != "api.the-odds-api.com":
                return _Resp({"matches": []}, {})
            if odds_mode == "invalid" and parsed.path == "/v4/sports":
                _http_error(url, 401, "INVALID_KEY", "nope " + KEY, _headers("0", "0", "0"))
            quota = _headers("0", "500", "0") if odds_mode == "no_events" else _headers("500", "0", "0")
            if parsed.path == "/v4/sports":
                return _Resp(_sports({"soccer_epl": True}), quota)
            if parsed.path.endswith("/events"):
                if odds_mode == "no_events":
                    return _Resp([], quota)
                return _Resp(_events(), _headers("500", "0", "0"))
            if parsed.path.endswith("/odds"):
                if odds_mode == "empty":
                    return _Resp([], _headers("498", "2", "2"))
                return _Resp(_odds(), _headers("498", "2", "2"))
            raise AssertionError(parsed.path)

        return urlopen, paths, hosts

    def _run_pipeline(self, source, odds_mode):
        os.environ["DATA_SOURCE"] = source
        os.environ[ODDS_API_KEY_ENV] = KEY
        os.environ[FOOTBALL_DATA_KEY_ENV] = "football-test-key-placeholder"
        os.environ[ODDS_API_SPORTS_ENV] = "soccer_epl"
        urlopen, paths, hosts = self._pipeline_router(odds_mode)
        self.public_calls = 0

        def transport(url, **_kwargs):
            self.public_calls += 1
            if "getMatchCalculator" not in url:
                raise AssertionError(url.split("?", 1)[0])
            return json.dumps(CALCULATOR)

        def history(**_kwargs):
            return {"source": "missing", "matches": [], "match_count": 0, "leagues": [], "errors": []}

        buffer = io.StringIO()
        with redirect_stdout(buffer), patch("urllib.request.urlopen", side_effect=urlopen), patch(
            "src.data.odds_collector.time.sleep"
        ), patch("src.data.public_sporttery.fetch_text", side_effect=transport), patch(
            "src.data.public_history.load_historical_matches",
            side_effect=history,
        ):
            try:
                report = run_pipeline(DAY)
            except OddsSourceError as exc:
                log = buffer.getvalue()
                self.assertNotIn(KEY, log)
                self.assertNotIn(KEY, str(exc))
                return None, log, paths, hosts, exc
        log = buffer.getvalue()
        self.assertNotIn(KEY, log)
        return report, log, paths, hosts, None

    def test_auto_empty_odds_falls_back_to_public(self) -> None:
        report, log, paths, hosts, exc = self._run_pipeline("auto", "empty")
        self.assertIsNone(exc)
        assert report is not None
        self.assertIn("密钥路径没有可用赔率", log)
        self.assertIn("zero_odds", log)
        self.assertEqual(report["data_source"], "public")
        self.assertEqual(report["odds_route"]["used"], "sporttery.cn")
        self.assertEqual(report["odds_route"]["requested"], "the-odds-api")
        self.assertTrue(report["odds_route"]["fallback"])
        self.assertEqual(report["odds_route"]["reason"], "zero_odds")
        self.assertEqual(report["sources"]["odds"], "sporttery.cn")
        self.assertEqual(report["sources"]["odds_quota"]["unusable_reason"], "zero_odds")
        self.assertEqual(report["predictions_count"], 1)
        self.assertGreater(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)
        self.assertTrue(any(path.endswith("/odds") for path in paths))
        meta = Path(self._tmp.name, "raw", DAY, "odds_meta.json").read_text(encoding="utf-8")
        self.assertNotIn(KEY, meta)
        markdown = Path(self._tmp.name, "reports", f"report_{DAY}.md").read_text(encoding="utf-8")
        self.assertIn("zero_odds", markdown)
        self.assertNotIn(KEY, markdown)
        self.assertNotIn(KEY, json.dumps(report))

    def test_auto_invalid_key_falls_back_to_public(self) -> None:
        report, log, _paths, hosts, exc = self._run_pipeline("auto", "invalid")
        self.assertIsNone(exc)
        assert report is not None
        self.assertEqual(report["odds_route"]["reason"], "INVALID_KEY")
        self.assertTrue(report["odds_route"]["fallback"])
        self.assertEqual(report["data_source"], "public")
        self.assertIn("Stopping further league calls", log)
        self.assertGreater(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)

    def test_keys_mode_empty_odds_does_not_fall_back(self) -> None:
        report, log, _paths, hosts, exc = self._run_pipeline("keys", "empty")
        self.assertIsNone(report)
        self.assertIsInstance(exc, OddsSourceError)
        self.assertIn("zero_odds", str(exc))
        self.assertIn("DATA_SOURCE=keys", str(exc))
        self.assertEqual(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)
        self.assertNotIn("公开来源", log)
        meta = json.loads(Path(self._tmp.name, "raw", DAY, "odds_meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["unusable_reason"], "zero_odds")
        self.assertNotIn(KEY, json.dumps(meta))

    def test_keys_mode_no_events_exits_cleanly(self) -> None:
        report, log, paths, hosts, exc = self._run_pipeline("keys", "no_events")
        self.assertIsNone(exc)
        assert report is not None
        self.assertEqual(report["status"], "no_events")
        self.assertEqual(report["data_source"], "keys")
        self.assertEqual(report["predictions_count"], 0)
        self.assertFalse(report["odds_route"]["fallback"])
        self.assertEqual(report["odds_route"]["used"], "the-odds-api")
        self.assertEqual(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)
        self.assertFalse(any(path.endswith("/odds") for path in paths))
        self.assertIn("no_events", log)
        self.assertIn("Clean exit", log)
        self.assertIn("does not fall back", log)
        self.assertIn("remaining=0", log)
        self.assertIn("used=500", log)
        self.assertNotIn("公开来源", log)
        self.assertFalse((Path(self._tmp.name) / "reports" / f"report_{DAY}.json").is_file())
        self.assertNotIn(KEY, log)
        self.assertNotIn(KEY, json.dumps(report))

    def test_auto_no_events_still_falls_back_to_public(self) -> None:
        report, log, _paths, hosts, exc = self._run_pipeline("auto", "no_events")
        self.assertIsNone(exc)
        assert report is not None
        self.assertEqual(report["odds_route"]["reason"], "no_events")
        self.assertTrue(report["odds_route"]["fallback"])
        self.assertEqual(report["data_source"], "public")
        self.assertGreater(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)
        self.assertIn("公开来源", log)

    def test_keys_mode_invalid_key_does_not_fall_back(self) -> None:
        report, _log, paths, hosts, exc = self._run_pipeline("keys", "invalid")
        self.assertIsNone(report)
        self.assertIsInstance(exc, OddsSourceError)
        self.assertIn("INVALID_KEY", str(exc))
        self.assertEqual(self.public_calls, 0)
        self.assertNotIn("api.football-data.org", hosts)
        self.assertEqual(paths, ["/v4/sports"])

    def test_workflow_keeps_public_auto_and_strict_keys(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "daily_jingcai.yml").read_text(encoding="utf-8")
        self.assertIn("data_source=keys", workflow)
        self.assertIn("data_source=auto", workflow)
        self.assertIn("data_source=public", workflow)
        self.assertIn("Using public sources instead of skipping.", workflow)
        self.assertIn("mode=skip", workflow)
        self.assertEqual(workflow.count("secrets."), 5)
        automation = (ROOT / "AUTOMATION.md").read_text(encoding="utf-8")
        self.assertIn("odds_route", automation)
        self.assertIn("480", automation)


if __name__ == "__main__":
    unittest.main()
