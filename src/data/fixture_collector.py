#!/usr/bin/env python3
"""
赛程采集模块 (football-data.org v4)

v4 dateTo is exclusive: a range includes matches from dateFrom until, but
not on, dateTo. dateFrom == dateTo is an empty window and the API rejects
it with HTTP 400. Callers pass inclusive dates; this module sends
dateTo = inclusive_end + 1 day.

https://docs.football-data.org/general/v4/index.html
https://docs.football-data.org/general/v4/match.html
"""

import os
import re
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Any
from urllib.parse import urlencode
import urllib.request
import urllib.error

from src.runtime_config import FOOTBALL_DATA_KEY_ENV, MissingApiCredentials, load_project_config
from src.utils import ensure_dir, get_data_dir

# Free-plan clients reject a dateFrom/dateTo span above 10 days with HTTP 400.
# One inclusive chunk of this length sends dateTo = start + 10 days.
MAX_RANGE_DAYS = 10

# Match-list `status` is one enum value. LIVE is the only documented alias
# (IN_PLAY + PAUSED). A comma-separated list is not a valid enum and 400s.
STATUS_ENUM = {
    "SCHEDULED",
    "TIMED",
    "IN_PLAY",
    "PAUSED",
    "FINISHED",
    "SUSPENDED",
    "POSTPONED",
    "CANCELLED",
    "AWARDED",
    "LIVE",
}

_TOKEN_HEADER = re.compile(r"(X-Auth-Token\s*[:=]\s*)(\S+)", re.IGNORECASE)


class FixtureHttpError(Exception):
    """A football-data.org call failed. ``message`` never contains the token."""

    def __init__(self, http_status: Optional[int], message: str):
        self.http_status = http_status
        self.message = message
        super().__init__(message)


def redact_token(text: str, token: str = "") -> str:
    """Remove the API token and any X-Auth-Token value from text that may be logged."""
    cleaned = text or ""
    if token:
        cleaned = cleaned.replace(token, "[redacted]")
    return _TOKEN_HEADER.sub(r"\1[redacted]", cleaned)


def inclusive_chunks(
    date_from: str,
    date_to: Optional[str] = None,
    size: int = MAX_RANGE_DAYS,
) -> Iterable[tuple]:
    """Yield inclusive ``(start, end)`` windows of at most ``size`` days."""
    if size < 1:
        raise ValueError("range size must be at least 1 day")
    start = datetime.strptime(date_from, "%Y-%m-%d").date()
    end = datetime.strptime(date_to or date_from, "%Y-%m-%d").date()
    if end < start:
        raise ValueError(f"date_to {end.isoformat()} is before date_from {start.isoformat()}")
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + timedelta(days=size - 1))
        yield cursor.isoformat(), chunk_end.isoformat()
        cursor = chunk_end + timedelta(days=1)


def api_range_params(date_from: str, date_to: str) -> Dict[str, str]:
    """Inclusive dates to v4 query params. ``dateTo`` is the day after ``date_to``."""
    start = datetime.strptime(date_from, "%Y-%m-%d").date()
    end = datetime.strptime(date_to, "%Y-%m-%d").date()
    if end < start:
        raise ValueError(f"date_to {end.isoformat()} is before date_from {start.isoformat()}")
    exclusive = end + timedelta(days=1)
    return {"dateFrom": start.isoformat(), "dateTo": exclusive.isoformat()}


def _status_query(status: Optional[str]) -> tuple:
    """Return ``(api_value, local_filter)``.

    A single documented enum is sent to the API. Several values are filtered
    locally, because ``status`` does not accept a comma-separated list.
    """
    if not status:
        return None, None
    parts = [part.strip().upper() for part in str(status).split(",") if part.strip()]
    if not parts:
        return None, None
    if len(parts) == 1 and parts[0] in STATUS_ENUM:
        return parts[0], None
    return None, set(parts)


def _competition_codes(competitions: Optional[str]) -> Optional[set]:
    """Competition codes are not a filter on ``GET /v4/matches``.

    The parameter exists on ``/v4/trends``. Unknown filters are HTTP 400, and
    a competition outside the plan is HTTP 403 on the competition resource.
    Filter the match list locally instead of sending the parameter.
    """
    if not competitions:
        return None
    codes = {part.strip().upper() for part in str(competitions).split(",") if part.strip()}
    return codes or None


def _message_from_body(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(parsed, dict):
        for key in ("message", "error"):
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return text


class FixtureCollector:
    def __init__(self, config: Optional[Dict] = None):
        self.config = config or load_project_config()
        api_cfg = self.config["api"]["football_data"]
        self.api_key = api_cfg.get("key") or ""
        self.base_url = api_cfg["base_url"]
        self.headers = {"X-Auth-Token": self.api_key} if self.api_key else {}

    def _http_message(self, exc: urllib.error.HTTPError) -> str:
        raw = ""
        try:
            payload = exc.read()
            if isinstance(payload, bytes):
                raw = payload.decode("utf-8", "replace")
            elif payload:
                raw = str(payload)
        except Exception:
            raw = ""
        message = _message_from_body(raw) or str(exc.reason or "")
        message = redact_token(message, self.api_key).strip()
        if not message:
            message = "empty error body"
        return message[:500]

    def _request(self, endpoint: str, params: Optional[Dict] = None) -> Any:
        if not self.api_key:
            raise MissingApiCredentials(f"{FOOTBALL_DATA_KEY_ENV} is not set")
        query = urlencode([(key, value) for key, value in (params or {}).items()])
        url = f"{self.base_url}{endpoint}"
        if query:
            url += f"?{query}"
        # The token stays on the header. It is not written into the URL or logs.
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            message = self._http_message(exc)
            print(f"[FixtureCollector] HTTP Error {exc.code}: {message}")
            raise FixtureHttpError(exc.code, message) from exc
        except FixtureHttpError:
            raise
        except Exception as exc:
            message = redact_token(str(exc), self.api_key)
            print(f"[FixtureCollector] Request failed: {message}")
            raise FixtureHttpError(None, message) from exc

    def get_matches(
        self,
        date_from: str,
        date_to: str = None,
        status: str = "TIMED,SCHEDULED",
        competitions: str = None,
    ) -> List[Dict]:
        """Matches in an inclusive date range.

        A single day is ``dateFrom=day&dateTo=day+1``. Longer ranges are split
        into windows of ``MAX_RANGE_DAYS`` so a free-plan 10-day cap is one
        request per window instead of one request per day.
        """
        status_param, status_filter = _status_query(status)
        codes = _competition_codes(competitions)
        collected: List[Dict] = []
        for start, end in inclusive_chunks(date_from, date_to):
            params = api_range_params(start, end)
            if status_param:
                params["status"] = status_param
            data = self._request("/matches", params)
            raw_matches = data.get("matches") if isinstance(data, dict) else None
            matches = raw_matches if isinstance(raw_matches, list) else []
            for match in matches:
                if not isinstance(match, dict):
                    continue
                if status_filter is not None and str(match.get("status") or "").upper() not in status_filter:
                    continue
                if codes is not None:
                    code = str((match.get("competition") or {}).get("code") or "").upper()
                    if code not in codes:
                        continue
                collected.append(match)
        return collected

    def collect_today(self, target_date: str = None) -> Dict[str, Any]:
        """
        采集目标日（默认今天）的赛程。

        请求目标日和次日（UTC），覆盖北京时间跨日。``status=TIMED,SCHEDULED``
        在本地过滤：v4 的 status 只接受单个枚举值。
        """
        if target_date is None:
            now = datetime.now(timezone(timedelta(hours=8)))
            target_date = now.strftime("%Y-%m-%d")

        dt = datetime.strptime(target_date, "%Y-%m-%d")
        date_from = dt.strftime("%Y-%m-%d")
        date_to = (dt + timedelta(days=1)).strftime("%Y-%m-%d")
        failure: Optional[FixtureHttpError] = None
        try:
            matches = self.get_matches(date_from, date_to, status="TIMED,SCHEDULED")
        except FixtureHttpError as exc:
            matches = []
            failure = exc

        filtered = []
        next_day = (dt + timedelta(days=1)).strftime("%Y-%m-%d")
        for match in matches:
            utc = match.get("utcDate", "")
            if target_date in utc or next_day in utc:
                if match.get("status") in ("TIMED", "SCHEDULED"):
                    filtered.append(self._simplify(match))

        result = {
            "target_date": target_date,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "count": len(filtered),
            "matches": filtered,
        }
        if failure is not None:
            if failure.http_status is None:
                result["api_status"] = "unavailable"
            else:
                result["api_status"] = "error"
                result["http_status"] = failure.http_status
            result["error"] = failure.message
        return result

    def _simplify(self, m: Dict) -> Dict:
        """精简字段"""
        return {
            "id": m.get("id"),
            "utcDate": m.get("utcDate"),
            "status": m.get("status"),
            "matchday": m.get("matchday"),
            "competition": {
                "id": m.get("competition", {}).get("id"),
                "name": m.get("competition", {}).get("name"),
                "code": m.get("competition", {}).get("code"),
            },
            "homeTeam": {
                "id": m.get("homeTeam", {}).get("id"),
                "name": m.get("homeTeam", {}).get("name"),
                "shortName": m.get("homeTeam", {}).get("shortName"),
                "tla": m.get("homeTeam", {}).get("tla"),
            },
            "awayTeam": {
                "id": m.get("awayTeam", {}).get("id"),
                "name": m.get("awayTeam", {}).get("name"),
                "shortName": m.get("awayTeam", {}).get("shortName"),
                "tla": m.get("awayTeam", {}).get("tla"),
            },
        }

    def save(self, data: Dict, date_str: str = None) -> str:
        if date_str is None:
            date_str = data.get("target_date") or datetime.now().strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, "fixtures.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


if __name__ == "__main__":
    collector = FixtureCollector()
    data = collector.collect_today()
    if data.get("api_status") in ("error", "unavailable"):
        print(
            f"采集失败 status={data.get('api_status')} "
            f"HTTP {data.get('http_status')}: {data.get('error')}"
        )
    else:
        print(f"采集到 {data['count']} 场比赛")
    path = collector.save(data)
    print(f"已保存: {path}")
