"""Owner-supplied fixtures, odds, and injury notes.

Files live in ``data/manual/<YYYY-MM-DD>/``:

- ``fixtures.csv`` or ``fixtures.json``
- ``odds.csv`` or ``odds.json``
- ``injuries.json``

Every fixture, odds, and injury row needs ``source`` (URL or name) and
``captured_at`` (ISO-8601 with a timezone). Odds rows also need ``market``
and ``bookmaker``. Jingcai had/hhad stay labeled as Jingcai. European 1X2,
Asian handicap, and totals stay labeled as non-Jingcai and are not stored
as Jingcai SP. Only had and international 1X2 fill 1X2 probabilities.
Handicap prices never fill that market.

Rows that fail validation are skipped and listed. They do not become matches.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.utils import ensure_dir, get_data_dir, save_json, utc_now, validate_date
from src.utils.team_names import canonical_team, teams_match

DEFAULT_LAMBDA_CAP = 0.40

_PLACEHOLDER_SOURCES = {"", "unknown", "n/a", "na", "none", "null", "-", "?", "待定"}

_MARKET_ALIASES = {
    "had": "jingcai_had",
    "jingcai_had": "jingcai_had",
    "jingcai-had": "jingcai_had",
    "spf": "jingcai_had",
    "胜平负": "jingcai_had",
    "竞彩胜平负": "jingcai_had",
    "hhad": "jingcai_hhad",
    "jingcai_hhad": "jingcai_hhad",
    "jingcai-hhad": "jingcai_hhad",
    "让球": "jingcai_hhad",
    "让球胜平负": "jingcai_hhad",
    "1x2": "international_1x2",
    "european": "international_1x2",
    "european_1x2": "international_1x2",
    "eu": "international_1x2",
    "h2h": "international_1x2",
    "欧赔": "international_1x2",
    "欧洲赔率": "international_1x2",
    "asian": "asian_handicap",
    "asian_handicap": "asian_handicap",
    "ah": "asian_handicap",
    "亚盘": "asian_handicap",
    "亚洲盘": "asian_handicap",
    "totals": "totals",
    "ou": "totals",
    "over_under": "totals",
    "大小球": "totals",
}

ODDS_LABELS = {
    "jingcai_had": "竞彩胜平负 SP",
    "jingcai_hhad": "竞彩让球胜平负 SP，不代入胜平负",
    "international_1x2": "非竞彩国际胜平负，不是竞彩SP",
    "asian_handicap": "非竞彩亚盘，不是竞彩SP，不代入胜平负",
    "totals": "大小球价格，不代入胜平负",
    "unspecified": "未标注市场，不当作竞彩SP",
}

_ONE_X_TWO = {"jingcai_had", "international_1x2"}


@dataclass
class ManualIssue:
    file: str
    row: int | None
    reason: str
    home: str = ""
    away: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"file": self.file, "row": self.row, "reason": self.reason}
        if self.home or self.away:
            payload["home"] = self.home
            payload["away"] = self.away
        return payload


@dataclass
class ManualDay:
    date: str
    fixtures: list[dict[str, Any]] = field(default_factory=list)
    odds: list[dict[str, Any]] = field(default_factory=list)
    injuries: list[dict[str, Any]] = field(default_factory=list)
    issues: list[ManualIssue] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


def manual_dir(target_date: str) -> Path:
    return get_data_dir("manual", validate_date(target_date))


def lambda_adjustment_cap(config: dict[str, Any] | None) -> float:
    """Absolute cap for one side's explicit λ adjustment. Default 0.40."""
    if not isinstance(config, dict):
        return DEFAULT_LAMBDA_CAP
    injury = config.get("injury")
    if not isinstance(injury, dict) or "max_lambda_adjustment" not in injury:
        return DEFAULT_LAMBDA_CAP
    raw = injury.get("max_lambda_adjustment")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return DEFAULT_LAMBDA_CAP
    number = float(raw)
    if not math.isfinite(number) or number < 0:
        return DEFAULT_LAMBDA_CAP
    return number


def parse_captured_at(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("captured_at is required")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("captured_at must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValueError("captured_at must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def clean_source(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower() in _PLACEHOLDER_SOURCES:
        raise ValueError("source is required")
    return text


def normalize_market(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("market is required")
    key = text.casefold()
    if key in _MARKET_ALIASES:
        return _MARKET_ALIASES[key]
    if text in _MARKET_ALIASES:
        return _MARKET_ALIASES[text]
    raise ValueError(f"unknown market {text}")


def _price(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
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
    if not math.isfinite(number) or number <= 1:
        return None
    return number


def _implied(home: float, draw: float, away: float) -> dict[str, float]:
    inverse = {"home": 1.0 / home, "draw": 1.0 / draw, "away": 1.0 / away}
    total = sum(inverse.values())
    if total <= 0:
        return {}
    return {key: round(value / total, 4) for key, value in inverse.items()}


def _text(row: dict[str, Any], *names: str) -> str:
    lowered = {str(key).strip().lower(): value for key, value in row.items()}
    for name in names:
        if name.lower() in lowered and lowered[name.lower()] not in (None, ""):
            return str(lowered[name.lower()]).strip()
    return ""


def _load_table(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".csv":
        text = path.read_text(encoding="utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("csv has no header")
        rows: list[dict[str, Any]] = []
        for raw in reader:
            if raw is None:
                continue
            item = {str(key).strip().lower(): ("" if value is None else str(value).strip()) for key, value in raw.items() if key}
            if any(item.values()):
                rows.append(item)
        return rows
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        rows_json = payload
    elif isinstance(payload, dict):
        found = None
        for key in ("matches", "fixtures", "odds", "rows", "injuries"):
            if isinstance(payload.get(key), list):
                found = payload[key]
                break
        if found is None:
            raise ValueError("json object needs a matches list")
        rows_json = found
    else:
        raise ValueError("json must be a list or an object")
    cleaned: list[dict[str, Any]] = []
    for item in rows_json:
        if isinstance(item, dict):
            cleaned.append({str(key).strip().lower(): value for key, value in item.items()})
    return cleaned


def _pair(home: str, away: str) -> tuple[str, str]:
    left = canonical_team(home) or home.casefold()
    right = canonical_team(away) or away.casefold()
    return left, right


def _same_pair(home: str, away: str, other_home: str, other_away: str) -> bool:
    if teams_match(home, other_home) and teams_match(away, other_away):
        return True
    return _pair(home, away) == _pair(other_home, other_away)


def classify_odds_row(row: dict[str, Any], fallback_source: str) -> dict[str, Any]:
    """Label a pipeline odds row. Non-Jingcai prices stay non-Jingcai."""
    explicit = str(row.get("odds_type") or "").strip()
    if explicit in ODDS_LABELS:
        odds_type = explicit
    elif row.get("sport_key") == "jingcai" or row.get("source") == "sporttery.cn":
        odds_type = "jingcai_had" if row.get("implied_probs") else "jingcai_hhad"
    elif str(row.get("sport_key") or "").startswith("soccer_") or fallback_source == "the-odds-api":
        odds_type = "international_1x2"
    else:
        odds_type = "unspecified"
    jingcai = bool(row.get("jingcai")) if "jingcai" in row and row.get("odds_type") else odds_type in {
        "jingcai_had",
        "jingcai_hhad",
    }
    if odds_type not in {"jingcai_had", "jingcai_hhad"}:
        jingcai = False
    bookmaker = row.get("bookmaker")
    if not bookmaker and row.get("bookmaker_count"):
        bookmaker = f"{row.get('bookmaker_count')} bookmakers"
    return {
        "fixture_source": None,
        "fixture_captured_at": None,
        "odds_source": row.get("source") or fallback_source,
        "odds_captured_at": row.get("captured_at"),
        "odds_type": odds_type,
        "odds_label": ODDS_LABELS.get(odds_type, ODDS_LABELS["unspecified"]),
        "jingcai_odds": jingcai,
        "bookmaker": bookmaker,
    }


def _fixture_from_row(row: dict[str, Any], target_date: str, file_name: str, index: int) -> dict[str, Any]:
    home = _text(row, "home", "home_team", "hometeam")
    away = _text(row, "away", "away_team", "awayteam")
    if not home or not away:
        raise ValueError("home and away are required")
    source = clean_source(row.get("source"))
    captured = parse_captured_at(row.get("captured_at"))
    kickoff = _text(row, "utc_date", "utcdate", "kickoff", "commence_time") or None
    competition = _text(row, "competition", "league", "code") or None
    status = _text(row, "status") or "TIMED"
    return {
        "id": f"manual:{home}:{away}",
        "utcDate": kickoff,
        "status": status,
        "matchday": None,
        "competition": {"id": None, "name": competition, "code": competition},
        "homeTeam": {"id": None, "name": home, "shortName": home, "tla": None},
        "awayTeam": {"id": None, "name": away, "shortName": away, "tla": None},
        "source": source,
        "captured_at": captured,
        "manual": True,
        "missing": [] if kickoff else ["utcDate"],
        "_file": file_name,
        "_row": index,
    }


def _odds_piece(row: dict[str, Any]) -> dict[str, Any]:
    market = normalize_market(row.get("market") or row.get("market_type"))
    bookmaker = _text(row, "bookmaker", "book")
    if not bookmaker:
        raise ValueError("bookmaker is required")
    source = clean_source(row.get("source"))
    captured = parse_captured_at(row.get("captured_at"))
    home_odds = _price(row.get("home_odds") if "home_odds" in row else row.get("home_price"))
    draw_odds = _price(row.get("draw_odds") if "draw_odds" in row else row.get("draw_price"))
    away_odds = _price(row.get("away_odds") if "away_odds" in row else row.get("away_price"))
    over_odds = _price(row.get("over_odds"))
    under_odds = _price(row.get("under_odds"))
    line = _text(row, "line", "goal_line", "handicap") or None
    return {
        "market": market,
        "bookmaker": bookmaker,
        "source": source,
        "captured_at": captured,
        "home_odds": home_odds,
        "draw_odds": draw_odds,
        "away_odds": away_odds,
        "over_odds": over_odds,
        "under_odds": under_odds,
        "line": line,
        "home": _text(row, "home", "home_team"),
        "away": _text(row, "away", "away_team"),
    }


def _combine_odds(home: str, away: str, pieces: list[dict[str, Any]]) -> dict[str, Any]:
    """One pipeline odds row. 1X2 comes only from had or international 1x2."""
    chosen = None
    for market in ("jingcai_had", "international_1x2"):
        for piece in pieces:
            if piece["market"] == market and None not in (piece["home_odds"], piece["draw_odds"], piece["away_odds"]):
                chosen = piece
                break
        if chosen:
            break
    hhad = next((piece for piece in pieces if piece["market"] == "jingcai_hhad"), None)
    asian = next((piece for piece in pieces if piece["market"] == "asian_handicap"), None)
    totals_piece = next((piece for piece in pieces if piece["market"] == "totals"), None)
    base = chosen or hhad or asian or totals_piece or pieces[0]
    implied: dict[str, float] = {}
    avg = {"home": None, "draw": None, "away": None}
    odds_type = "unspecified"
    unusable = "no_1x2"
    if chosen is not None:
        assert chosen["home_odds"] is not None and chosen["draw_odds"] is not None and chosen["away_odds"] is not None
        implied = _implied(chosen["home_odds"], chosen["draw_odds"], chosen["away_odds"])
        avg = {
            "home": round(chosen["home_odds"], 3),
            "draw": round(chosen["draw_odds"], 3),
            "away": round(chosen["away_odds"], 3),
        }
        odds_type = chosen["market"]
        unusable = None if implied else "no_1x2"
    elif hhad is not None or asian is not None:
        odds_type = "jingcai_hhad" if hhad is not None else "asian_handicap"
        unusable = "only_handicap_no_1x2"
    elif totals_piece is not None:
        odds_type = "totals"
        unusable = "totals_only_no_1x2"
    sp_had = avg if odds_type == "jingcai_had" and implied else None
    hhad_out = None
    if hhad is not None and None not in (hhad["home_odds"], hhad["draw_odds"], hhad["away_odds"]):
        hhad_out = {
            "goal_line": hhad.get("line"),
            "home": hhad["home_odds"],
            "draw": hhad["draw_odds"],
            "away": hhad["away_odds"],
        }
    totals: dict[str, Any] = {"over_avg": None, "under_avg": None, "over_implied": None}
    if totals_piece is not None and totals_piece["over_odds"] and totals_piece["under_odds"]:
        totals["over_avg"] = totals_piece["over_odds"]
        totals["under_avg"] = totals_piece["under_odds"]
    elif totals_piece is not None and totals_piece["home_odds"] and totals_piece["away_odds"]:
        totals["over_avg"] = totals_piece["home_odds"]
        totals["under_avg"] = totals_piece["away_odds"]
    return {
        "sport_key": "jingcai" if odds_type in {"jingcai_had", "jingcai_hhad"} else "manual",
        "home_team": home,
        "away_team": away,
        "commence_time": None,
        "avg_odds": avg,
        "implied_probs": implied,
        "totals": totals,
        "bookmaker": base["bookmaker"],
        "bookmaker_count": 1 if implied else None,
        "source": base["source"],
        "captured_at": base["captured_at"],
        "odds_type": odds_type if odds_type in _ONE_X_TWO or odds_type in ODDS_LABELS else "unspecified",
        "jingcai": odds_type in {"jingcai_had", "jingcai_hhad"},
        "unusable_reason": unusable,
        "sp": {"had": sp_had, "hhad": hhad_out},
        "asian_handicap": None
        if asian is None
        else {"line": asian.get("line"), "home": asian.get("home_odds"), "away": asian.get("away_odds")},
        "missing": [] if implied else [unusable or "had"],
    }


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a number")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise ValueError(f"{name} must be a number")
        number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _lambda_requested(data: dict[str, Any]) -> dict[str, float] | None:
    raw = data.get("lambda_adjustment")
    if isinstance(raw, dict):
        return {
            "home": _number(raw.get("home", 0), "lambda_adjustment.home"),
            "away": _number(raw.get("away", 0), "lambda_adjustment.away"),
        }
    keys = ("lambda_home", "lambda_away", "home_lambda_delta", "away_lambda_delta")
    if any(key in data and data.get(key) not in (None, "") for key in keys):
        home = data.get("lambda_home", data.get("home_lambda_delta", 0))
        away = data.get("lambda_away", data.get("away_lambda_delta", 0))
        return {"home": _number(home or 0, "lambda_home"), "away": _number(away or 0, "lambda_away")}
    return None


def _changes_lambda(data: dict[str, Any], requested: dict[str, float] | None) -> bool:
    if requested is not None:
        return True
    status = str(data.get("status") or "")
    if status not in {"override", "partial"}:
        home = data.get("home") if isinstance(data.get("home"), dict) else {}
        away = data.get("away") if isinstance(data.get("away"), dict) else {}
        lists = []
        for side in (home, away):
            lists.extend(side.get("key_absences") or [])
            lists.extend(side.get("out") or [])
        return bool(lists)
    return True


def validate_injury_record(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Accept an injury note. λ changes need source and captured_at.

    An explicit numeric adjustment also has to be a finite number. The
    magnitude cap is applied later by the pipeline.
    """
    if not isinstance(data, dict):
        return None, "injury record must be an object"
    try:
        requested = _lambda_requested(data)
    except (TypeError, ValueError) as exc:
        return None, f"lambda override rejected: {exc}"
    if not _changes_lambda(data, requested):
        return dict(data), None
    try:
        source = clean_source(data.get("source"))
        captured = parse_captured_at(data.get("captured_at") or data.get("collected_at"))
    except ValueError as exc:
        reason = str(exc)
        if "source" in reason:
            return None, "lambda override rejected: missing source"
        return None, "lambda override rejected: missing or invalid captured_at"
    accepted = dict(data)
    accepted["source"] = source
    accepted["captured_at"] = captured
    accepted["status"] = accepted.get("status") or "override"
    if requested is not None:
        accepted["lambda_adjustment"] = {
            "home": requested["home"],
            "away": requested["away"],
            "source": source,
            "captured_at": captured,
        }
    return accepted, None


def _team_name(row: dict[str, Any], side: str) -> str:
    value = row.get(side)
    if isinstance(value, str) and value.strip():
        return value.strip()
    named = row.get(f"{side}_team")
    if isinstance(named, str) and named.strip():
        return named.strip()
    return ""


def _injury_from_row(row: dict[str, Any]) -> dict[str, Any]:
    home = _team_name(row, "home")
    away = _team_name(row, "away")
    if not home or not away:
        raise ValueError("home and away are required")
    record = dict(row)
    record["home_team"] = home
    record["away_team"] = away
    record["match"] = f"{home} vs {away}"
    if not isinstance(record.get("home"), dict):
        record["home"] = {"out": [], "key_absences": [], "note": record.get("note")}
    if not isinstance(record.get("away"), dict):
        record["away"] = {"out": [], "key_absences": []}
    accepted, reason = validate_injury_record(record)
    if accepted is None:
        raise ValueError(reason or "rejected")
    accepted["home_team"] = home
    accepted["away_team"] = away
    return accepted


def load_manual_day(target_date: str, *, log: bool = True) -> ManualDay | None:
    """Validate one day's manual files. Missing directory returns None."""
    target_date = validate_date(target_date)
    directory = manual_dir(target_date)
    if not directory.is_dir():
        return None
    day = ManualDay(date=target_date)
    fixture_rows: list[tuple[str, int, dict[str, Any]]] = []
    odds_rows: list[tuple[str, int, dict[str, Any]]] = []
    injury_rows: list[tuple[str, int, dict[str, Any]]] = []
    for name in ("fixtures.json", "fixtures.csv", "odds.json", "odds.csv", "injuries.json"):
        path = directory / name
        if not path.is_file():
            continue
        day.files.append(name)
        try:
            table = _load_table(path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, csv.Error) as exc:
            day.issues.append(ManualIssue(name, None, f"unreadable: {exc.__class__.__name__}"))
            continue
        for index, row in enumerate(table, start=1):
            if name.startswith("fixtures"):
                fixture_rows.append((name, index, row))
            elif name.startswith("odds"):
                odds_rows.append((name, index, row))
            else:
                injury_rows.append((name, index, row))
    seen_pairs: set[tuple[str, str]] = set()
    for name, index, row in fixture_rows:
        try:
            fixture = _fixture_from_row(row, target_date, name, index)
        except ValueError as exc:
            day.issues.append(ManualIssue(name, index, str(exc)))
            continue
        key = _pair(fixture["homeTeam"]["name"], fixture["awayTeam"]["name"])
        if key in seen_pairs:
            day.issues.append(ManualIssue(name, index, "duplicate fixture"))
            continue
        seen_pairs.add(key)
        day.fixtures.append(fixture)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str, str, str]] = []
    for name, index, row in odds_rows:
        try:
            piece = _odds_piece(row)
        except ValueError as exc:
            day.issues.append(ManualIssue(name, index, str(exc)))
            continue
        if not piece["home"] or not piece["away"]:
            day.issues.append(ManualIssue(name, index, "home and away are required"))
            continue
        key = _pair(piece["home"], piece["away"])
        if key not in grouped:
            order.append((key[0], key[1], piece["home"], piece["away"]))
        grouped.setdefault(key, []).append(piece)
    for _left, _right, home, away in order:
        pieces = grouped[_pair(home, away)]
        day.odds.append(_combine_odds(home, away, pieces))
    seen_injuries: set[tuple[str, str]] = set()
    for name, index, row in injury_rows:
        home_name = _team_name(row, "home")
        away_name = _team_name(row, "away")
        try:
            injury = _injury_from_row(row)
        except ValueError as exc:
            day.issues.append(ManualIssue(name, index, str(exc), home_name, away_name))
            continue
        key = _pair(injury["home_team"], injury["away_team"])
        if key in seen_injuries:
            day.issues.append(ManualIssue(name, index, "duplicate injury"))
            continue
        seen_injuries.add(key)
        day.injuries.append(injury)
    if log:
        for issue in day.issues:
            where = issue.file if issue.row is None else f"{issue.file} 第 {issue.row} 行"
            print(f"  → 手工导入已跳过 {where}: {issue.reason}")
    return day


def _archive(target_date: str, day: ManualDay, used_fixtures: list[dict[str, Any]], used_odds: list[dict[str, Any]]) -> Path:
    payload = {
        "archived_at": utc_now().isoformat(),
        "target_date": target_date,
        "files": day.files,
        "fixtures": [
            {key: value for key, value in row.items() if not str(key).startswith("_")}
            for row in used_fixtures
        ],
        "odds": used_odds,
        "injuries": day.injuries,
        "rejected": [issue.as_dict() for issue in day.issues],
    }
    path = ensure_dir(get_data_dir("raw", target_date)) / "manual_used.json"
    save_json(payload, path)
    return path


def _save_slate(target_date: str, fixtures: dict[str, Any], odds: dict[str, Any]) -> None:
    raw = ensure_dir(get_data_dir("raw", target_date))
    save_json(fixtures, raw / "fixtures.json")
    save_json(odds, raw / "odds.json")


def slate_from_manual(day: ManualDay) -> tuple[dict[str, Any], dict[str, Any]]:
    fixtures = {
        "target_date": day.date,
        "collected_at": utc_now().isoformat(),
        "count": len(day.fixtures),
        "source": "manual",
        "matches": [{key: value for key, value in row.items() if not str(key).startswith("_")} for row in day.fixtures],
    }
    odds = {
        "collected_at": utc_now().isoformat(),
        "source": "manual",
        "matches": day.odds,
    }
    return fixtures, odds


def _meta(day: ManualDay | None, *, added_fixtures: int = 0, added_odds: int = 0, mode: str) -> dict[str, Any]:
    issues = [] if day is None else [issue.as_dict() for issue in day.issues]
    return {
        "applied": day is not None,
        "mode": mode,
        "added_fixtures": added_fixtures,
        "added_odds": added_odds,
        "rejected": issues,
        "files": [] if day is None else list(day.files),
    }


def load_manual_slate(target_date: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Use manual files as the only slate and archive them under data/raw."""
    target_date = validate_date(target_date)
    day = load_manual_day(target_date)
    if day is None:
        empty_fixtures = {"target_date": target_date, "count": 0, "source": "manual", "matches": []}
        empty_odds = {"source": "manual", "matches": []}
        return empty_fixtures, empty_odds, _meta(None, mode="manual")
    fixtures, odds = slate_from_manual(day)
    _save_slate(target_date, fixtures, odds)
    _archive(target_date, day, day.fixtures, day.odds)
    print(f"  → 手工赛程 {fixtures['count']} 场，赔率 {len(odds['matches'])} 条，已写入 data/raw/{target_date}/")
    return fixtures, odds, _meta(day, added_fixtures=len(day.fixtures), added_odds=len(day.odds), mode="manual")


def _owned(fixtures: dict[str, Any], home: str, away: str) -> bool:
    for row in fixtures.get("matches") or []:
        home_name = (row.get("homeTeam") or {}).get("name") or ""
        away_name = (row.get("awayTeam") or {}).get("name") or ""
        if _same_pair(home, away, home_name, away_name):
            return True
    return False


def _odds_owned(odds: dict[str, Any], home: str, away: str) -> bool:
    for row in odds.get("matches") or []:
        if not row.get("implied_probs"):
            continue
        if _same_pair(home, away, str(row.get("home_team") or ""), str(row.get("away_team") or "")):
            return True
    return False


def merge_manual_lowest(
    target_date: str,
    fixtures: dict[str, Any],
    odds: dict[str, Any],
    *,
    allow_new_fixtures: bool = True,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Fill gaps from manual files. Rows already priced by a higher source stay.

    When ``allow_new_fixtures`` is false, manual rows that are not already on
    the slate are left out. That is the daily Jingcai-only path: manual files
    may still price a match the slate already has, and ``manual`` mode remains
    the caller that uses those files as the whole slate.
    """
    target_date = validate_date(target_date)
    day = load_manual_day(target_date)
    if day is None:
        return fixtures, odds, _meta(None, mode="auto")
    fixtures = dict(fixtures)
    odds = dict(odds)
    fixture_rows = list(fixtures.get("matches") or [])
    odds_rows = list(odds.get("matches") or [])
    added_fixtures: list[dict[str, Any]] = []
    held_back = 0
    for row in day.fixtures:
        home = row["homeTeam"]["name"]
        away = row["awayTeam"]["name"]
        if _owned({"matches": fixture_rows}, home, away):
            continue
        if not allow_new_fixtures:
            held_back += 1
            continue
        cleaned = {key: value for key, value in row.items() if not str(key).startswith("_")}
        fixture_rows.append(cleaned)
        added_fixtures.append(row)
    added_odds: list[dict[str, Any]] = []
    for row in day.odds:
        home = str(row.get("home_team") or "")
        away = str(row.get("away_team") or "")
        if not allow_new_fixtures and not _owned({"matches": fixture_rows}, home, away):
            continue
        if row.get("implied_probs") and _odds_owned({"matches": odds_rows}, home, away):
            continue
        if not row.get("implied_probs") and _owned({"matches": fixture_rows}, home, away):
            # A higher source already has the fixture. A handicap-only manual
            # row must not look like a second 1X2 price.
            existing = _odds_owned({"matches": odds_rows}, home, away)
            if existing or any(
                _same_pair(home, away, str(item.get("home_team") or ""), str(item.get("away_team") or ""))
                for item in odds_rows
            ):
                continue
        odds_rows.append(row)
        added_odds.append(row)
    fixtures["matches"] = fixture_rows
    fixtures["count"] = len(fixture_rows)
    if "source" not in fixtures:
        fixtures["source"] = "manual"
    odds["matches"] = odds_rows
    if added_fixtures or added_odds or day.files:
        _save_slate(target_date, fixtures, odds)
        _archive(target_date, day, added_fixtures, added_odds)
    if held_back:
        print(f"  → 手工赛程有 {held_back} 场不在竞彩销售日上，未加入当日预测")
    if added_fixtures or added_odds:
        print(
            f"  → 手工导入补上赛程 {len(added_fixtures)} 场、赔率 {len(added_odds)} 条"
            "（优先级低于已有来源）"
        )
    return fixtures, odds, _meta(
        day,
        added_fixtures=len(added_fixtures),
        added_odds=len(added_odds),
        mode="auto",
    )


def _archived_injuries(target_date: str) -> list[dict[str, Any]]:
    path = get_data_dir("raw", validate_date(target_date), "manual_used.json")
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("injuries") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def injury_for_teams(target_date: str, home: str, away: str) -> tuple[dict[str, Any] | None, str | None]:
    """Return a validated manual injury, preferring the live file over the archive."""
    day = load_manual_day(target_date, log=False)
    if day is not None:
        for row in day.injuries:
            if _same_pair(home, away, str(row.get("home_team") or ""), str(row.get("away_team") or "")):
                return row, None
        for issue in day.issues:
            if not issue.file.startswith("injuries"):
                continue
            if issue.home and issue.away and _same_pair(home, away, issue.home, issue.away):
                return None, issue.reason
    for row in _archived_injuries(target_date):
        if _same_pair(home, away, str(row.get("home_team") or ""), str(row.get("away_team") or "")):
            accepted, reason = validate_injury_record(row)
            return accepted, reason
    return None, None
