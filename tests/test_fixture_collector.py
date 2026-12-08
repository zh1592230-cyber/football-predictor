"""football-data.org v4 match queries and visible HTTP failures.

HTTP is mocked. The placeholder token must not appear in logs or saved status.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from src.backtest.runner import main, sync_dates
from src.data.fixture_collector import (
    MAX_RANGE_DAYS,
    FixtureCollector,
    api_range_params,
)
from src.data.results_collector import collect_results
from src.runtime_config import FOOTBALL_DATA_KEY_ENV

TOKEN = "football-data-test-token"
DAY = "2026-12-01"
LAST = "2026-12-07"


class _Resp:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _match(day: str, *, status: str = "FINISHED", code: str = "PL", match_id: int = 1) -> dict:
    return {
        "id": match_id,
        "utcDate": f"{day}T15:00:00Z",
        "status": status,
        "competition": {"code": code, "name": code},
        "homeTeam": {"id": 10, "name": "Arsenal FC", "shortName": "Arsenal"},
        "awayTeam": {"id": 11, "name": "Liverpool FC", "shortName": "Liverpool"},
        "score": {"fullTime": {"home": 2, "away": 0}},
    }


def _queries(urls: list[str]) -> list[dict[str, list[str]]]:
    parsed = []
    for url in urls:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        parsed.append(query)
    return parsed


class FixtureDateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = {
            "FOOTBALL_DATA_ROOT": os.environ.get("FOOTBALL_DATA_ROOT"),
            "DATA_SOURCE": os.environ.get("DATA_SOURCE"),
            FOOTBALL_DATA_KEY_ENV: os.environ.get(FOOTBALL_DATA_KEY_ENV),
        }
        os.environ["FOOTBALL_DATA_ROOT"] = self._tmp.name
        os.environ["DATA_SOURCE"] = "keys"
        os.environ[FOOTBALL_DATA_KEY_ENV] = TOKEN
        self.urls: list[str] = []
        self.headers: list[dict] = []

    def tearDown(self) -> None:
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def _urlopen(self, payload):
        def urlopen(req, timeout=15):
            self.urls.append(req.full_url)
            self.headers.append(dict(req.header_items()))
            if isinstance(payload, Exception):
                raise payload
            body = payload(req) if callable(payload) else payload
            return _Resp(body)

        return urlopen

    def test_single_day_uses_exclusive_date_to(self) -> None:
        self.assertEqual(
            api_range_params(DAY, DAY),
            {"dateFrom": DAY, "dateTo": "2026-12-02"},
        )
        with patch("urllib.request.urlopen", side_effect=self._urlopen({"matches": [_match(DAY)]})):
            matches = FixtureCollector().get_matches(DAY, DAY, status="FINISHED")
        self.assertEqual(len(self.urls), 1)
        query = _queries(self.urls)[0]
        self.assertEqual(query["dateFrom"], [DAY])
        self.assertEqual(query["dateTo"], ["2026-12-02"])
        self.assertEqual(query["status"], ["FINISHED"])
        self.assertNotIn("competitions", query)
        self.assertNotIn(DAY + "&dateTo=" + DAY, self.urls[0])
        self.assertEqual(matches[0]["id"], 1)
        joined = " ".join(str(item) for item in self.headers)
        self.assertIn(TOKEN, joined)
        self.assertNotIn(TOKEN, self.urls[0])

    def test_week_is_one_ranged_request_and_a_200_splits_by_day(self) -> None:
        body = {
            "matches": [
                _match("2026-12-01", match_id=1),
                _match("2026-12-07", match_id=7),
                _match("2026-12-08", match_id=8),
            ]
        }
        dates = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", LAST]
        with patch("urllib.request.urlopen", side_effect=self._urlopen(body)):
            payload = sync_dates(dates, network=True)
        self.assertEqual(len(self.urls), 1)
        query = _queries(self.urls)[0]
        self.assertEqual(query["dateFrom"], ["2026-12-01"])
        self.assertEqual(query["dateTo"], ["2026-12-08"])
        self.assertEqual(query["status"], ["FINISHED"])
        self.assertNotIn("competitions", query)
        by_day = {item["date"]: item for item in payload["collections"]}
        self.assertEqual(by_day[DAY]["api_status"], "fetched")
        self.assertEqual(by_day[DAY]["final_count"], 1)
        self.assertEqual(by_day[DAY]["http_status"], None)
        self.assertEqual(by_day["2026-12-03"]["api_status"], "fetched")
        self.assertEqual(by_day["2026-12-03"]["final_count"], 0)
        self.assertEqual(by_day[LAST]["final_count"], 1)
        stored = json.loads((Path(self._tmp.name) / "results" / f"{DAY}.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["matches"][0]["score"], "2-0")
        self.assertEqual(stored["matches"][0]["source"], "football-data.org")

    def test_range_longer_than_ten_days_is_two_requests(self) -> None:
        with patch("urllib.request.urlopen", side_effect=self._urlopen({"matches": []})):
            FixtureCollector().get_matches("2026-12-01", "2026-12-11", status="FINISHED")
        self.assertEqual(len(self.urls), 2)
        queries = _queries(self.urls)
        self.assertEqual(queries[0]["dateFrom"], ["2026-12-01"])
        self.assertEqual(queries[0]["dateTo"], ["2026-12-11"])
        self.assertEqual(queries[1]["dateFrom"], ["2026-12-11"])
        self.assertEqual(queries[1]["dateTo"], ["2026-12-12"])
        self.assertEqual(MAX_RANGE_DAYS, 10)

    def test_scheduled_status_list_and_competition_codes_stay_off_the_query(self) -> None:
        body = {
            "matches": [
                _match("2026-12-08", status="TIMED", code="PL", match_id=1),
                _match("2026-12-08", status="FINISHED", code="PL", match_id=2),
                _match("2026-12-09", status="SCHEDULED", code="XX", match_id=3),
                _match("2026-12-09", status="SCHEDULED", code="PD", match_id=4),
            ]
        }
        with patch("urllib.request.urlopen", side_effect=self._urlopen(body)):
            today = FixtureCollector().collect_today("2026-12-08")
            narrowed = FixtureCollector().get_matches(
                "2026-12-08",
                "2026-12-09",
                status="TIMED,SCHEDULED",
                competitions="PL,PD",
            )
        self.assertEqual(len(self.urls), 2)
        for query in _queries(self.urls):
            self.assertNotIn("status", query)
            self.assertNotIn("competitions", query)
            self.assertEqual(query["dateFrom"], ["2026-12-08"])
            self.assertEqual(query["dateTo"], ["2026-12-10"])
        self.assertEqual(sorted(item["id"] for item in today["matches"]), [1, 3, 4])
        self.assertNotIn("api_status", today)
        self.assertEqual(sorted(item["id"] for item in narrowed), [1, 4])

    def test_http_400_records_error_redacts_token_and_exits_zero(self) -> None:
        message = "range must not be empty " + TOKEN

        def urlopen(req, timeout=15):
            self.urls.append(req.full_url)
            self.headers.append(dict(req.header_items()))
            body = json.dumps({"message": message, "errorCode": 400}).encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "",
                {},
                io.BytesIO(body),
            )

        buffer = io.StringIO()
        dates = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", LAST]
        with redirect_stdout(buffer), patch("urllib.request.urlopen", side_effect=urlopen):
            collected = collect_results(DAY, network=True)
            payload = sync_dates(dates, network=True)
            code = main(["--sync", "--date", DAY])
        text = buffer.getvalue()
        self.assertEqual(collected["api_status"], "error")
        self.assertEqual(collected["http_status"], 400)
        self.assertIn("range must not be empty", collected["error"] or "")
        self.assertNotIn(TOKEN, collected["error"] or "")
        self.assertIn("[redacted]", collected["error"] or "")
        self.assertTrue(all(item["api_status"] == "error" for item in payload["collections"]))
        self.assertTrue(all(item["http_status"] == 400 for item in payload["collections"]))
        self.assertEqual(code, 0)
        self.assertIn("HTTP Error 400: range must not be empty [redacted]", text)
        self.assertIn('"api_status": "error"', text)
        self.assertIn('"http_status": 400', text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("X-Auth-Token", text)
        self.assertEqual(collected["final_count"], 0)
        # Direct day, the 7-day sync, and --sync each send one ranged request.
        self.assertEqual(len(self.urls), 3)
        queries = _queries(self.urls)
        self.assertNotEqual(queries[0]["dateFrom"], queries[0]["dateTo"])
        self.assertEqual(queries[1]["dateFrom"], ["2026-12-01"])
        self.assertEqual(queries[1]["dateTo"], ["2026-12-08"])
        self.assertEqual(queries[2]["dateFrom"], [DAY])
        self.assertEqual(queries[2]["dateTo"], ["2026-12-02"])

    def test_network_failure_stays_unavailable_and_does_not_crash(self) -> None:
        buffer = io.StringIO()
        with redirect_stdout(buffer), patch(
            "urllib.request.urlopen",
            side_effect=self._urlopen(urllib.error.URLError("timed out " + TOKEN)),
        ):
            collected = collect_results(DAY, network=True)
        text = buffer.getvalue()
        self.assertEqual(collected["api_status"], "unavailable")
        self.assertIsNone(collected["http_status"])
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(TOKEN, collected["error"] or "")
        self.assertIn("[redacted]", text)


if __name__ == "__main__":
    unittest.main()
