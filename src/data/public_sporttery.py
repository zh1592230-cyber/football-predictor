"""Keyless Jingcai schedule, SP prices, and final scores from sporttery.cn.

The pages are the public JSON documents the China Sports Lottery site serves
to browsers. Fields that are absent stay missing. Handicap prices are not
copied into the 1X2 market, and no score is invented for a postponed,
cancelled, or unpublished match.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode

from src.data.public_http import PublicSourceError, fetch_text
from src.utils import get_data_dir, save_json, utc_now, validate_date

CALCULATOR_URL = (
    "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry"
    "?poolCode=hhad,had,ttg&channel=c"
)
RESULT_URL = "https://webapi.sporttery.cn/gateway/jc/football/getMatchResultV1.qry"
CALCULATOR_REFERER = "https://m.sporttery.cn/mjc/jsq/zqspf/"
RESULT_REFERER = "https://www.sporttery.cn/jc/zqsgkj/"
SOURCE = "sporttery.cn"
_BEIJING = timezone(timedelta(hours=8))
_MAX_RESULT_PAGES = 3

LEAGUE_CODES = {
    "英超": "PL",
    "西甲": "PD",
    "意甲": "SA",
    "德甲": "BL1",
    "法甲": "FL1",
    "荷甲": "DED",
    "葡超": "PPL",
    "英冠": "ELC",
    "英格兰超级联赛": "PL",
    "西班牙甲级联赛": "PD",
    "意大利甲级联赛": "SA",
    "德国甲级联赛": "BL1",
    "法国甲级联赛": "FL1",
    "荷兰甲级联赛": "DED",
    "葡萄牙超级联赛": "PPL",
    "英格兰冠军联赛": "ELC",
}

_POSTPONED = ("延期", "推迟", "中断", "postpone")
_CANCELLED = ("取消", "无效", "腰斩", "cancel")


def _loads(text: str) -> dict[str, Any]:
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped or stripped[0] not in "{[":
        raise PublicSourceError("non-JSON response")
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PublicSourceError("non-JSON response") from error
    if not isinstance(payload, dict):
        raise PublicSourceError("JSON object expected")
    return payload


def _success(payload: dict[str, Any]) -> None:
    if payload.get("success") is False:
        raise PublicSourceError("sporttery.cn reported success=false")
    code = str(payload.get("errorCode", "0"))
    if code not in {"0", "0.0", ""}:
        raise PublicSourceError(f"sporttery.cn errorCode {code}")


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if number != number or number in {float("inf"), float("-inf")} or number <= 1:
        return None
    return number


def _pool(match: dict[str, Any], code: str) -> dict[str, Any]:
    direct = match.get(code.lower())
    if not isinstance(direct, dict):
        direct = match.get(code.upper())
    if isinstance(direct, dict) and any(direct.get(key) not in (None, "") for key in ("h", "d", "a", "s0")):
        return direct
    for item in match.get("oddsList") or []:
        if isinstance(item, dict) and str(item.get("poolCode", "")).upper() == code.upper():
            return item
    return {}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _league_code(match: dict[str, Any]) -> str:
    short = _text(match.get("leagueAbbName") or match.get("leagueNameAbbr"))
    full = _text(match.get("leagueAllName") or match.get("leagueName"))
    if short in LEAGUE_CODES:
        return LEAGUE_CODES[short]
    if full in LEAGUE_CODES:
        return LEAGUE_CODES[full]
    return short or full


def _kickoff(match: dict[str, Any]) -> str | None:
    day = _text(match.get("matchDate"))
    clock = _text(match.get("matchTime"))
    if not day or not clock:
        return None
    if len(clock) == 5:
        clock = f"{clock}:00"
    try:
        local = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=_BEIJING)
    except ValueError:
        return None
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fixture_status(match: dict[str, Any]) -> str:
    blob = " ".join(
        _text(match.get(key))
        for key in ("matchStatus", "sellStatus", "matchResultStatus", "remark")
    )
    lowered = blob.casefold()
    if any(word in lowered for word in _CANCELLED):
        return "CANCELLED"
    if any(word in lowered for word in _POSTPONED):
        return "POSTPONED"
    if lowered in {"selling", "define", "waiting", "1"} or "selling" in lowered:
        return "TIMED"
    return "SCHEDULED"


def _on_date(group: dict[str, Any], match: dict[str, Any], target_date: str) -> bool:
    match_date = _text(match.get("matchDate"))
    business = _text(match.get("businessDate") or group.get("businessDate"))
    return match_date == target_date or business == target_date


def _iter_matches(payload: dict[str, Any]):
    value = payload.get("value") if isinstance(payload.get("value"), dict) else {}
    groups = value.get("matchInfoList") or []
    if not isinstance(groups, list):
        return
    for group in groups:
        if not isinstance(group, dict):
            continue
        rows = group.get("subMatchList") or []
        if not isinstance(rows, list):
            continue
        for match in rows:
            if isinstance(match, dict):
                yield group, match


def _team(match: dict[str, Any], side: str) -> dict[str, Any] | None:
    prefix = "home" if side == "home" else "away"
    full = _text(match.get(f"{prefix}TeamAllName") or match.get(f"{prefix}Team"))
    short = _text(match.get(f"{prefix}TeamAbbName")) or full
    if not full and not short:
        return None
    team_id = match.get(f"{prefix}TeamId")
    code = _text(match.get(f"{prefix}TeamCode") or match.get(f"{prefix}TeamAbbEnName"))
    return {
        "id": team_id if team_id not in ("", None) else None,
        "name": full or short,
        "shortName": short or full,
        "tla": code or None,
    }


def _had_prices(pool: dict[str, Any]) -> dict[str, float | None]:
    return {
        "home": _price(pool.get("h")),
        "draw": _price(pool.get("d")),
        "away": _price(pool.get("a")),
    }


def _implied(prices: dict[str, float | None]) -> dict[str, float]:
    if any(prices[key] is None for key in ("home", "draw", "away")):
        return {}
    inverse = {key: 1.0 / float(prices[key]) for key in ("home", "draw", "away")}
    total = sum(inverse.values())
    if total <= 0:
        return {}
    return {key: round(value / total, 4) for key, value in inverse.items()}


def _totals(match: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    pool = _pool(match, "ttg")
    missing = ["totals_prices"]
    prices = [_price(pool.get(f"s{index}")) for index in range(8)]
    totals: dict[str, Any] = {"over_avg": None, "under_avg": None, "over_implied": None}
    if any(price is None for price in prices):
        return totals, missing
    inverse = [1.0 / float(price) for price in prices if price is not None]
    total = sum(inverse)
    if total <= 0:
        return totals, missing
    over = sum(inverse[3:]) / total
    totals["over_implied"] = round(over, 4)
    return totals, []


def map_calculator(payload: dict[str, Any], target_date: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Map one calculator document into the pipeline fixture and odds schemas."""
    _success(payload)
    target_date = validate_date(target_date)
    fixtures: list[dict[str, Any]] = []
    odds_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group, match in _iter_matches(payload):
        if not _on_date(group, match, target_date):
            continue
        home = _team(match, "home")
        away = _team(match, "away")
        if home is None or away is None:
            continue
        match_id = match.get("matchId")
        key = str(match_id) if match_id not in (None, "") else f"{home['name']}|{away['name']}|{_text(match.get('matchDate'))}"
        if key in seen:
            continue
        seen.add(key)
        missing: list[str] = []
        kickoff = _kickoff(match)
        if kickoff is None:
            missing.append("utcDate")
        if match.get("matchday") in (None, ""):
            missing.append("matchday")
        league_code = _league_code(match)
        if not league_code:
            missing.append("competition")
        fixtures.append(
            {
                "id": match_id,
                "utcDate": kickoff,
                "status": _fixture_status(match),
                "matchday": None,
                "competition": {
                    "id": match.get("leagueId"),
                    "name": _text(match.get("leagueAllName") or match.get("leagueName")) or None,
                    "code": league_code or None,
                },
                "homeTeam": home,
                "awayTeam": away,
                "source": SOURCE,
                "missing": missing,
            }
        )
        had = _had_prices(_pool(match, "had"))
        odds_missing = [name for name, price in had.items() if price is None]
        if odds_missing:
            odds_missing = ["had"]
        implied = _implied(had)
        if not implied and "had" not in odds_missing:
            odds_missing.append("had")
        totals, totals_missing = _totals(match)
        odds_missing.extend(totals_missing)
        hhad = _pool(match, "hhad")
        hhad_prices = _had_prices(hhad)
        handicap = hhad.get("goalLine")
        if handicap in ("", None) or any(hhad_prices[key] is None for key in hhad_prices):
            hhad_out: dict[str, Any] | None = None
            if "hhad" not in odds_missing:
                odds_missing.append("hhad")
        else:
            hhad_out = {
                "goal_line": _text(handicap),
                "home": hhad_prices["home"],
                "draw": hhad_prices["draw"],
                "away": hhad_prices["away"],
            }
        avg = {
            "home": None if had["home"] is None else round(float(had["home"]), 3),
            "draw": None if had["draw"] is None else round(float(had["draw"]), 3),
            "away": None if had["away"] is None else round(float(had["away"]), 3),
        }
        odds_rows.append(
            {
                "sport_key": "jingcai",
                "home_team": home["name"],
                "away_team": away["name"],
                "commence_time": kickoff,
                "avg_odds": avg,
                "implied_probs": implied,
                "totals": totals,
                "bookmaker_count": 1 if implied else None,
                "source": SOURCE,
                "sp": {
                    "had": None if not implied else avg,
                    "hhad": hhad_out,
                },
                "missing": odds_missing,
                "match_id": None if match_id in (None, "") else str(match_id),
            }
        )
    fixtures_doc = {
        "target_date": target_date,
        "collected_at": utc_now().isoformat(),
        "count": len(fixtures),
        "source": SOURCE,
        "matches": fixtures,
    }
    odds_doc = {
        "collected_at": utc_now().isoformat(),
        "source": SOURCE,
        "matches": odds_rows,
    }
    return fixtures_doc, odds_doc


def _cache_file(kind: str, target_date: str):
    return get_data_dir("cache", "public", f"{kind}_{validate_date(target_date)}.json")


def _read_cache(path, ttl_seconds: float) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or "fetched_at" not in payload or "body" not in payload:
        return None
    try:
        fetched = datetime.fromisoformat(str(payload["fetched_at"]))
    except ValueError:
        return None
    if fetched.tzinfo is None:
        return None
    age = (utc_now() - fetched.astimezone(timezone.utc)).total_seconds()
    payload["_age_seconds"] = max(0.0, age)
    payload["_fresh"] = age <= ttl_seconds
    return payload


def _write_cache(path, body: Any) -> None:
    save_json({"fetched_at": utc_now().isoformat(), "source": SOURCE, "body": body}, path)


def _calculator_headers() -> dict[str, str]:
    return {"Referer": CALCULATOR_REFERER, "Origin": "https://m.sporttery.cn", "Accept": "application/json, text/plain, */*"}


def load_calculator(
    target_date: str,
    *,
    ttl_seconds: float = 900.0,
    use_cache: bool = True,
    transport=None,
) -> tuple[dict[str, Any], str]:
    """Return ``(payload, freshness)``. Freshness is ``fresh``, ``cache``, or ``stale_cache``."""
    target_date = validate_date(target_date)
    path = _cache_file("sporttery_calculator", target_date)
    cached = _read_cache(path, ttl_seconds) if use_cache else None
    if cached and cached.get("_fresh") and isinstance(cached.get("body"), dict):
        return cached["body"], "cache"

    def _get(url: str) -> str:
        return fetch_text(url, headers=_calculator_headers(), transport=transport)

    try:
        payload = _loads(_get(CALCULATOR_URL))
        _success(payload)
    except PublicSourceError:
        if cached and isinstance(cached.get("body"), dict):
            return cached["body"], "stale_cache"
        raise
    if use_cache:
        _write_cache(path, payload)
    return payload, "fresh"


def collect_slate(
    target_date: str,
    *,
    ttl_seconds: float = 900.0,
    use_cache: bool = True,
    transport=None,
) -> dict[str, Any]:
    """Fetch the on-sale calculator once and map schedule plus SP prices."""
    payload, freshness = load_calculator(
        target_date,
        ttl_seconds=ttl_seconds,
        use_cache=use_cache,
        transport=transport,
    )
    fixtures, odds = map_calculator(payload, target_date)
    return {
        "fixtures": fixtures,
        "odds": odds,
        "freshness": freshness,
        "source": SOURCE,
    }


def _result_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    value = payload.get("value") if isinstance(payload.get("value"), dict) else {}
    rows = value.get("matchResult") or value.get("matchResultList") or []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _result_pages(payload: dict[str, Any]) -> int:
    value = payload.get("value") if isinstance(payload.get("value"), dict) else {}
    try:
        pages = int(value.get("pages") or 1)
    except (TypeError, ValueError):
        return 1
    return max(1, pages)


def _score_pair(value: Any) -> tuple[int, int] | None:
    text = _text(value).replace("：", ":").replace("-", ":")
    if ":" not in text:
        return None
    left, right = text.split(":", 1)
    if left.strip().isdigit() and right.strip().isdigit():
        return int(left.strip()), int(right.strip())
    return None


def _result_status(row: dict[str, Any]) -> tuple[str, int | None, int | None]:
    blob = " ".join(
        _text(row.get(key))
        for key in ("matchResultStatus", "poolStatus", "sectionsNo999", "status", "resultStatus")
    )
    lowered = blob.casefold()
    if any(word in lowered for word in _CANCELLED):
        return "CANCELLED", None, None
    if any(word in lowered for word in _POSTPONED):
        return "POSTPONED", None, None
    pair = _score_pair(row.get("sectionsNo999") or row.get("fullScore") or row.get("score"))
    if pair is None:
        return "NO_RESULT_YET", None, None
    return "FINISHED", pair[0], pair[1]


def map_results(payload: dict[str, Any], target_date: str) -> list[dict[str, Any]]:
    """Map a results document into results-store rows. Non-final rows keep an empty score."""
    from src.data.results_collector import _record

    _success(payload)
    target_date = validate_date(target_date)
    records: list[dict[str, Any]] = []
    for row in _result_rows(payload):
        home = _text(row.get("allHomeTeam") or row.get("homeTeam") or row.get("homeTeamAbbName"))
        away = _text(row.get("allAwayTeam") or row.get("awayTeam") or row.get("awayTeamAbbName"))
        if not home or not away:
            continue
        row_date = _text(row.get("matchDate"))
        if row_date and row_date != target_date:
            continue
        status, home_goals, away_goals = _result_status(row)
        league = _league_code(row) or _text(row.get("leagueNameAbbr") or row.get("leagueName")) or None
        records.append(
            _record(
                home=home,
                away=away,
                home_goals=home_goals,
                away_goals=away_goals,
                status=status,
                source=SOURCE,
                competition=league or None,
                match_id=row.get("matchId"),
                kickoff=None,
            )
        )
    return records


def _result_url(target_date: str, page: int) -> str:
    query = urlencode(
        {
            "matchPage": "1",
            "matchBeginDate": target_date,
            "matchEndDate": target_date,
            "leagueId": "",
            "pageSize": "100",
            "pageNo": str(page),
            "isFix": "0",
            "pcOrWap": "1",
        }
    )
    return f"{RESULT_URL}?{query}"


def load_results_payload(
    target_date: str,
    *,
    ttl_seconds: float = 900.0,
    use_cache: bool = True,
    transport=None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[dict[str, Any], str]:
    """Fetch result pages for one date. At most three requests, then the on-disk cache."""
    target_date = validate_date(target_date)
    path = _cache_file("sporttery_results", target_date)
    cached = _read_cache(path, ttl_seconds) if use_cache else None
    if cached and cached.get("_fresh") and isinstance(cached.get("body"), dict):
        return cached["body"], "cache"
    headers = {"Referer": RESULT_REFERER, "Origin": "https://www.sporttery.cn", "Accept": "application/json, text/plain, */*"}

    def _get(url: str) -> str:
        return fetch_text(url, headers=headers, transport=transport)

    try:
        first = _loads(_get(_result_url(target_date, 1)))
        _success(first)
        rows = _result_rows(first)
        pages = min(_result_pages(first), _MAX_RESULT_PAGES)
        for page in range(2, pages + 1):
            if sleep is not None:
                sleep(0.4)
            extra = _loads(_get(_result_url(target_date, page)))
            _success(extra)
            rows.extend(_result_rows(extra))
        value = dict(first.get("value") or {})
        value["matchResult"] = rows
        value["pages"] = 1
        payload = dict(first)
        payload["value"] = value
    except PublicSourceError:
        if cached and isinstance(cached.get("body"), dict):
            return cached["body"], "stale_cache"
        raise
    if use_cache:
        _write_cache(path, payload)
    return payload, "fresh"


def fetch_result_records(
    target_date: str,
    *,
    ttl_seconds: float = 900.0,
    use_cache: bool = True,
    transport=None,
) -> list[dict[str, Any]]:
    payload, _freshness = load_results_payload(
        target_date,
        ttl_seconds=ttl_seconds,
        use_cache=use_cache,
        transport=transport,
    )
    return map_results(payload, target_date)
