"""Persist final scores and optionally refresh them.

The backtest reads only ``data/results/YYYY-MM-DD.json``. Manual files
``data/raw/<date>/results_override.json`` are ingested first and outrank
sporttery.cn. ``FOOTBALL_DATA_API_KEY`` selects football-data.org when
``DATA_SOURCE`` is ``auto`` or ``keys``. Without that key, ``auto`` and
``public`` read sporttery.cn, then full-time scores from the keyless
football-data.co.uk CSVs only for fixtures that still have no final score.
A published sporttery.cn score is kept when the CSV disagrees. ``keys`` with no key
does not send HTTP. A missing CSV does not drop the other leagues. A fixture
with no verified score stays unsettled. Postponed and cancelled matches stay
out of the final-score sample unless a played score is actually in the CSV.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

from src.daily_slot import current_run_started_at, keep_existing_run, parse_run_started
from src.runtime_config import FOOTBALL_DATA_KEY_ENV
from src.utils import get_data_dir, save_json, validate_date
from src.utils.team_names import teams_match

FINAL_STATUSES = {"FINISHED", "AWARDED"}
NOT_FINAL_STATUSES = {"POSTPONED", "CANCELLED", "CANCELED", "SUSPENDED", "NO_RESULT_YET", "TIMED", "SCHEDULED"}
_OFFICIAL_SOURCE = "football-data.org"
_CSV_SOURCE = "football-data.co.uk"


def results_path(date_str: str):
    return get_data_dir("results", f"{validate_date(date_str)}.json")


def api_key_present() -> bool:
    return bool(os.environ.get(FOOTBALL_DATA_KEY_ENV, "").strip())


def is_final(record: dict[str, Any] | None) -> bool:
    if not record:
        return False
    status = str(record.get("status") or "").upper()
    if status in NOT_FINAL_STATUSES:
        return False
    home = record.get("home_goals")
    away = record.get("away_goals")
    if isinstance(home, bool) or isinstance(away, bool):
        return False
    if not isinstance(home, int) or not isinstance(away, int):
        return False
    if home < 0 or away < 0:
        return False
    if status and status not in FINAL_STATUSES:
        return False
    return True


def _winner(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "HOME_TEAM"
    if away_goals > home_goals:
        return "AWAY_TEAM"
    return "DRAW"


def _parse_score(score: Any) -> tuple[int | None, int | None]:
    if not isinstance(score, str) or "-" not in score:
        return None, None
    left, right = score.split("-", 1)
    if left.strip().isdigit() and right.strip().isdigit():
        return int(left.strip()), int(right.strip())
    return None, None


def _record(
    *,
    home: str,
    away: str,
    home_goals: int | None,
    away_goals: int | None,
    status: str,
    source: str,
    competition: str | None = None,
    match_id: Any = None,
    kickoff: str | None = None,
) -> dict[str, Any]:
    final = home_goals is not None and away_goals is not None and status.upper() in FINAL_STATUSES
    if final:
        assert home_goals is not None and away_goals is not None
        score = f"{home_goals}-{away_goals}"
        winner = _winner(home_goals, away_goals)
        stored_status = status.upper()
    else:
        score = ""
        winner = ""
        stored_status = status.upper() if status else "NO_RESULT_YET"
    return {
        "match_id": None if match_id in (None, "") else str(match_id),
        "match": f"{home} vs {away}",
        "home": home,
        "away": away,
        "home_goals": home_goals if final else None,
        "away_goals": away_goals if final else None,
        "score": score,
        "winner": winner,
        "status": stored_status,
        "competition": competition,
        "kickoff": kickoff,
        "source": source,
    }


def same_fixture(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_id = left.get("match_id")
    right_id = right.get("match_id")
    if left_id and right_id and str(left_id) == str(right_id):
        return True
    return teams_match(str(left.get("home") or ""), str(right.get("home") or "")) and teams_match(
        str(left.get("away") or ""), str(right.get("away") or "")
    )


def _source_final(record: dict[str, Any], source: str) -> bool:
    return is_final(record) and record.get("source") == source


def _note_score_conflict(kept: dict[str, Any], other: dict[str, Any]) -> None:
    """Log when two final scores disagree. Matching scores stay quiet."""
    if not is_final(kept) or not is_final(other):
        return
    kept_score = str(kept.get("score") or "")
    other_score = str(other.get("score") or "")
    if kept_score == other_score:
        return
    print(
        f"[results] keep {kept.get('source')} {kept_score} for {kept.get('match')}; "
        f"{other.get('source')} has {other_score}"
    )


def prefer_record(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Keep an official final score when a later manual row is incomplete or older.

    football-data.org still outranks every other row. A sporttery.cn final
    stays when a football-data.co.uk row disagrees, including a row from the
    adjacent local day. The CSV fills a fixture that is not final yet, and it
    also replaces a manual override once the CSV has a played score. A later
    override does not replace a stored CSV score. A manual row still outranks
    sporttery.cn when the CSV has no score. Postponed and cancelled rows stay
    non-final.
    """
    if _source_final(incoming, _OFFICIAL_SOURCE):
        return incoming
    if _source_final(existing, _OFFICIAL_SOURCE):
        return existing
    if _source_final(incoming, _CSV_SOURCE):
        if _source_final(existing, "sporttery.cn"):
            _note_score_conflict(existing, incoming)
            return existing
        if existing.get("source") == "override" and is_final(existing):
            _note_score_conflict(incoming, existing)
        return incoming
    if _source_final(existing, _CSV_SOURCE):
        if _source_final(incoming, "sporttery.cn"):
            _note_score_conflict(incoming, existing)
            return incoming
        if incoming.get("source") == "override":
            _note_score_conflict(existing, incoming)
            return existing
        return existing
    if existing.get("source") == "override" and incoming.get("source") == "sporttery.cn":
        return existing
    if incoming.get("source") == "override" and existing.get("source") == "sporttery.cn":
        return incoming
    if is_final(incoming) and not is_final(existing):
        return incoming
    if is_final(existing) and not is_final(incoming):
        return existing
    return incoming


def merge_records(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = [dict(item) for item in existing]
    for item in incoming:
        for index, current in enumerate(merged):
            if same_fixture(current, item):
                merged[index] = prefer_record(current, item)
                break
        else:
            merged.append(dict(item))
    return merged


def load_results(date_str: str) -> dict[str, Any]:
    date_str = validate_date(date_str)
    path = results_path(date_str)
    if not path.is_file():
        return {"date": date_str, "updated_at": None, "matches": []}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    matches = payload.get("matches") or []
    if not isinstance(matches, list):
        raise ValueError(f"{path} matches must be a list")
    payload["date"] = date_str
    payload["matches"] = matches
    return payload


def save_results(date_str: str, matches: list[dict[str, Any]]) -> str:
    date_str = validate_date(date_str)
    started = current_run_started_at()
    path = results_path(date_str)
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = None
        if isinstance(existing, dict) and keep_existing_run(
            parse_run_started(existing.get("run_started_at")),
            parse_run_started(started),
        ):
            print(f"[results] keep newer results file {path.name}")
            return str(path)
    payload = {
        "date": date_str,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "run_started_at": started,
        "matches": matches,
    }
    saved = save_json(payload, path)
    return str(saved)


def _override_records(date_str: str) -> list[dict[str, Any]]:
    path = get_data_dir("raw", date_str, "results_override.json")
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("matches", payload) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError(f"{path} must contain a matches array")
    records: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        home = item.get("home") or ""
        away = item.get("away") or ""
        label = item.get("match") or ""
        if (not home or not away) and isinstance(label, str) and " vs " in label:
            home, away = label.split(" vs ", 1)
        home = str(home).strip()
        away = str(away).strip()
        if not home or not away:
            continue
        home_goals, away_goals = _parse_score(item.get("score"))
        status = str(item.get("status") or "")
        if home_goals is not None and status.upper() not in NOT_FINAL_STATUSES:
            status = "FINISHED"
        elif not status:
            status = "NO_RESULT_YET"
        records.append(
            _record(
                home=home,
                away=away,
                home_goals=home_goals,
                away_goals=away_goals,
                status=status,
                source="override",
                competition=item.get("competition"),
                match_id=item.get("match_id") or item.get("id"),
            )
        )
    return records


def _fixture_index(date_str: str) -> list[dict[str, Any]]:
    path = get_data_dir("raw", date_str, "fixtures.json")
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    matches = payload.get("matches", []) if isinstance(payload, dict) else []
    return matches if isinstance(matches, list) else []


def _attach_fixture_ids(date_str: str, records: list[dict[str, Any]]) -> None:
    fixtures = _fixture_index(date_str)
    for record in records:
        if record.get("match_id"):
            continue
        for fixture in fixtures:
            home = fixture.get("homeTeam") or {}
            away = fixture.get("awayTeam") or {}
            home_names = [home.get("shortName"), home.get("name")]
            away_names = [away.get("shortName"), away.get("name")]
            if any(name and teams_match(record["home"], name) for name in home_names) and any(
                name and teams_match(record["away"], name) for name in away_names
            ):
                if fixture.get("id") is not None:
                    record["match_id"] = str(fixture["id"])
                break


def _records_from_api_matches(matches: list[Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        home_team = match.get("homeTeam") or {}
        away_team = match.get("awayTeam") or {}
        home = home_team.get("shortName") or home_team.get("name") or ""
        away = away_team.get("shortName") or away_team.get("name") or ""
        full_time = (match.get("score") or {}).get("fullTime") or {}
        home_goals = full_time.get("home")
        away_goals = full_time.get("away")
        status = str(match.get("status") or "")
        if isinstance(home_goals, bool) or isinstance(away_goals, bool):
            home_goals, away_goals = None, None
        if not isinstance(home_goals, int) or not isinstance(away_goals, int):
            home_goals, away_goals = None, None
        if not home or not away:
            continue
        competition = (match.get("competition") or {}).get("code")
        records.append(
            _record(
                home=str(home),
                away=str(away),
                home_goals=home_goals,
                away_goals=away_goals,
                status=status or "FINISHED",
                source=_OFFICIAL_SOURCE,
                competition=competition,
                match_id=match.get("id"),
                kickoff=match.get("utcDate"),
            )
        )
    return records


def _api_records(date_str: str) -> list[dict[str, Any]]:
    from src.data.fixture_collector import FixtureCollector

    matches = FixtureCollector().get_matches(date_str, date_str, status="FINISHED")
    return _records_from_api_matches(matches)


def load_finished_matches(dates: list[str]) -> dict[str, Any]:
    """Fetch finished matches for every date with as few requests as possible.

    A 7-day lookback is one ``/v4/matches`` call (``dateTo`` exclusive, so the
    window is ``dateFrom=first&dateTo=last+1``). Spans longer than the free
    plan's 10-day cap are chunked. Days that share a failed chunk record that
    error instead of being reported as fetched.

    Returns ``skipped`` when this run should not call football-data.org.
    """
    from src.data.fixture_collector import FixtureCollector, FixtureHttpError, inclusive_chunks
    from src.data.source_select import resolve_results_source

    ordered = sorted({validate_date(day) for day in dates})
    if resolve_results_source() != "keys" or not api_key_present() or not ordered:
        return {"skipped": True, "by_day": {}, "errors": {}}
    by_day: dict[str, list[Any]] = {day: [] for day in ordered}
    errors: dict[str, Exception] = {}
    wanted = set(ordered)
    collector = FixtureCollector()
    for start, end in inclusive_chunks(ordered[0], ordered[-1]):
        covered = [day for day in ordered if start <= day <= end]
        try:
            matches = collector.get_matches(start, end, status="FINISHED")
        except FixtureHttpError as exc:
            for day in covered:
                errors[day] = exc
            continue
        except Exception as exc:
            for day in covered:
                errors[day] = exc
            continue
        for match in matches:
            if not isinstance(match, dict):
                continue
            day = str(match.get("utcDate") or "")[:10]
            if day in wanted and day not in errors:
                by_day[day].append(match)
    return {"skipped": False, "by_day": by_day, "errors": errors}


def _failure_fields(error: Exception) -> tuple[str, int | None, str | None]:
    from src.data.fixture_collector import FixtureHttpError

    if isinstance(error, FixtureHttpError) and error.http_status is not None:
        return "error", error.http_status, error.message
    if isinstance(error, FixtureHttpError):
        return "unavailable", None, error.message
    return "unavailable", None, str(error)


def _fixture_side(team: Any) -> str:
    if not isinstance(team, dict):
        return ""
    return str(team.get("shortName") or team.get("name") or "").strip()


def _utc_day(value: Any) -> str | None:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        date.fromisoformat(text[:10])
    except ValueError:
        return None
    return text[:10]


def _goals_pair(row: dict[str, Any]) -> tuple[int, int] | None:
    home_goals = row.get("home_goals")
    away_goals = row.get("away_goals")
    if isinstance(home_goals, bool) or isinstance(away_goals, bool):
        return None
    if not isinstance(home_goals, int) or not isinstance(away_goals, int):
        return None
    if home_goals < 0 or away_goals < 0:
        return None
    return home_goals, away_goals


def select_history_score(
    home: str,
    away: str,
    utc_day: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick one CSV row for a fixture. Exact UTC date wins.

    football-data.co.uk dates the match in the local league day. When that
    day is the UTC day before or after kickoff, the row is used only if it
    is the only pairing inside that one-day window. Two candidates, or a
    home/away swap, stay unmatched so a score is not invented.
    """
    if not home or not away or not utc_day:
        return None
    try:
        centre = date.fromisoformat(utc_day)
    except ValueError:
        return None
    window = {(centre + timedelta(days=offset)).isoformat() for offset in (-1, 0, 1)}
    exact: list[dict[str, Any]] = []
    nearby: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or _goals_pair(row) is None:
            continue
        row_home = str(row.get("home") or "")
        row_away = str(row.get("away") or "")
        if not (teams_match(home, row_home) and teams_match(away, row_away)):
            continue
        played = _utc_day(row.get("date"))
        if played == utc_day:
            exact.append(row)
        elif played in window:
            nearby.append(row)
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    if len(nearby) == 1:
        return nearby[0]
    return None


def records_from_history(
    date_str: str,
    fixtures: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Final scores for this day's saved fixtures. Unmatched fixtures are omitted."""
    from src.data.public_history import csv_url

    records: list[dict[str, Any]] = []
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            continue
        home = _fixture_side(fixture.get("homeTeam"))
        away = _fixture_side(fixture.get("awayTeam"))
        utc_day = _utc_day(fixture.get("utcDate")) or date_str
        row = select_history_score(home, away, utc_day, rows)
        if row is None:
            continue
        pair = _goals_pair(row)
        if pair is None:
            continue
        competition = fixture.get("competition") if isinstance(fixture.get("competition"), dict) else {}
        code = competition.get("code") if isinstance(competition, dict) else None
        record = _record(
            home=home,
            away=away,
            home_goals=pair[0],
            away_goals=pair[1],
            status="FINISHED",
            source=_CSV_SOURCE,
            competition=code or row.get("league"),
            match_id=fixture.get("id"),
            kickoff=fixture.get("utcDate"),
        )
        division = str(row.get("division") or "")
        season = str(row.get("season") or "")
        if division and season:
            record["source_url"] = csv_url(division, season)
        records.append(record)
    return records


def _download_history_rows(date_str: str) -> list[dict[str, Any]]:
    from src.data.public_history import load_historical_matches
    from src.data.public_http import PublicSourceError

    try:
        loaded = load_historical_matches(on=date.fromisoformat(date_str))
    except (PublicSourceError, OSError, ValueError) as error:
        print(f"[results] football-data.co.uk history unavailable for {date_str}: {error}")
        return []
    matches = loaded.get("matches") if isinstance(loaded, dict) else None
    if not isinstance(matches, list):
        return []
    errors = loaded.get("errors") if isinstance(loaded, dict) else None
    if errors:
        print(f"[results] football-data.co.uk skipped {len(errors)} league file(s) for {date_str}")
    return [row for row in matches if isinstance(row, dict)]


def _csv_result_records(
    date_str: str,
    *,
    history_rows: list[dict[str, Any]] | None,
    network: bool,
) -> list[dict[str, Any]]:
    fixtures = [item for item in _fixture_index(date_str) if isinstance(item, dict)]
    if not fixtures:
        return []
    rows = history_rows
    if rows is None:
        if not network:
            return []
        rows = _download_history_rows(date_str)
    if not rows:
        return []
    return records_from_history(date_str, fixtures, rows)


def collect_results(
    date_str: str,
    *,
    network: bool = True,
    finished_matches: list[Any] | None = None,
    fetch_error: Exception | None = None,
    history_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Ingest local overrides and, when requested and configured, official finals."""
    date_str = validate_date(date_str)
    existing = load_results(date_str)["matches"]
    incoming = _override_records(date_str)
    _attach_fixture_ids(date_str, incoming)
    api_status = "not_requested"
    http_status: int | None = None
    error_message: str | None = None
    if network:
        from src.data.fixture_collector import FixtureHttpError
        from src.data.source_select import resolve_results_source

        source = resolve_results_source()
        if source == "keys":
            if not api_key_present():
                api_status = "skipped_missing_key"
            elif fetch_error is not None:
                api_status, http_status, error_message = _failure_fields(fetch_error)
                print(
                    f"[results] football-data.org {api_status} for {date_str}: "
                    f"HTTP {http_status}: {error_message}"
                )
            elif finished_matches is not None:
                incoming.extend(_records_from_api_matches(finished_matches))
                api_status = "fetched"
            else:
                try:
                    incoming.extend(_api_records(date_str))
                    api_status = "fetched"
                except FixtureHttpError as error:
                    api_status, http_status, error_message = _failure_fields(error)
                    print(
                        f"[results] football-data.org {api_status} for {date_str}: "
                        f"HTTP {http_status}: {error_message}"
                    )
                except Exception as error:
                    api_status = "unavailable"
                    error_message = str(error)
                    print(f"[results] football-data.org fetch failed for {date_str}: {error}")
        else:
            try:
                from src.data.public_sporttery import fetch_result_records

                incoming.extend(fetch_result_records(date_str))
                api_status = "fetched_public"
            except Exception as error:
                api_status = "public_unavailable"
                print(f"[results] sporttery.cn fetch failed for {date_str}: {error}")
            csv_records = _csv_result_records(date_str, history_rows=history_rows, network=network)
            if csv_records:
                incoming.extend(csv_records)
                print(f"[results] football-data.co.uk scores for {date_str}: {len(csv_records)}")
                if api_status == "public_unavailable":
                    api_status = "fetched_csv"
    merged = merge_records(existing, incoming)
    path = save_results(date_str, merged)
    return {
        "date": date_str,
        "api_status": api_status,
        "http_status": http_status,
        "error": error_message,
        "path": path,
        "match_count": len(merged),
        "final_count": sum(1 for item in merged if is_final(item)),
    }


def final_results(date_str: str) -> list[dict[str, Any]]:
    return [item for item in load_results(date_str)["matches"] if is_final(item)]


def to_settlement_results(date_str: str) -> list[dict[str, Any]]:
    """Rows ``settle_predictions`` can consume. Finals without match_id are omitted.

    The daily backtest does not call this. ``src.backtest.runner`` scores the
    results store on its own.
    """
    rows: list[dict[str, Any]] = []
    for item in final_results(date_str):
        match_id = item.get("match_id")
        if not match_id:
            continue
        rows.append(
            {
                "match_id": str(match_id),
                "home_goals": item["home_goals"],
                "away_goals": item["away_goals"],
                "status": "finished",
            }
        )
    return rows


def find_result(match_name: str, records: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a prediction label to one stored fixture. Both team names must agree."""
    if not match_name or " vs " not in match_name:
        return None
    home, away = match_name.split(" vs ", 1)
    for record in records:
        if record.get("match") == match_name:
            return record
    for record in records:
        if teams_match(home, str(record.get("home") or "")) and teams_match(away, str(record.get("away") or "")):
            return record
    return None
