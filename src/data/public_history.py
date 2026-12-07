"""Historical results and closing 1X2 prices from football-data.co.uk CSVs.

The files are the free season CSVs. They feed Elo ratings and a Dixon-Coles
rho estimate for research. The daily model keeps the rho in its settings file;
this module does not replace that value. A closing price that is missing or
not greater than 1 is left missing.
"""

from __future__ import annotations

import csv
import io
import math
from datetime import date, datetime
from typing import Any, Callable

from src.data.public_http import PublicSourceError, fetch_text
from src.utils import get_data_dir, save_json, utc_now
from src.utils.team_names import teams_match

SOURCE = "football-data.co.uk"
CSV_ROOT = "https://www.football-data.co.uk/mmz4281"
# Model leagues that football-data.co.uk publishes. J1 and K League are not in this set.
LEAGUES: tuple[tuple[str, str], ...] = (
    ("PL", "E0"),
    ("ELC", "E1"),
    ("PD", "SP1"),
    ("SA", "I1"),
    ("BL1", "D1"),
    ("FL1", "F1"),
    ("DED", "N1"),
    ("PPL", "P1"),
)
_CLOSING_SETS = (
    ("AvgC", ("AvgCH", "AvgCD", "AvgCA")),
    ("MaxC", ("MaxCH", "MaxCD", "MaxCA")),
    ("B365C", ("B365CH", "B365CD", "B365CA")),
    ("PSC", ("PSCH", "PSCD", "PSCA")),
)
_TOTALS_SETS = (
    ("AvgC", ("AvgC>2.5", "AvgC<2.5")),
    ("MaxC", ("MaxC>2.5", "MaxC<2.5")),
    ("B365C", ("B365C>2.5", "B365C<2.5")),
)

# Jingcai short names to the spelling used in the CSVs. Unlisted names stay unmatched.
CN_TEAM_NAMES = {
    "阿森纳": "Arsenal",
    "阿斯顿维拉": "Aston Villa",
    "维拉": "Aston Villa",
    "伯恩茅斯": "Bournemouth",
    "布伦特福德": "Brentford",
    "布莱顿": "Brighton",
    "切尔西": "Chelsea",
    "考文垂": "Coventry",
    "水晶宫": "Crystal Palace",
    "埃弗顿": "Everton",
    "富勒姆": "Fulham",
    "赫尔城": "Hull",
    "伊普斯维奇": "Ipswich",
    "利兹联": "Leeds",
    "利物浦": "Liverpool",
    "曼城": "Man City",
    "曼联": "Man United",
    "纽卡斯尔": "Newcastle",
    "诺丁汉森林": "Nott'm Forest",
    "桑德兰": "Sunderland",
    "热刺": "Tottenham",
    "托特纳姆热刺": "Tottenham",
    "皇家马德里": "Real Madrid",
    "皇马": "Real Madrid",
    "巴塞罗那": "Barcelona",
    "巴萨": "Barcelona",
    "马竞": "Ath Madrid",
    "国际米兰": "Inter",
    "国米": "Inter",
    "AC米兰": "Milan",
    "尤文图斯": "Juventus",
    "尤文": "Juventus",
    "那不勒斯": "Napoli",
    "拜仁": "Bayern Munich",
    "拜仁慕尼黑": "Bayern Munich",
    "多特蒙德": "Dortmund",
    "多特": "Dortmund",
    "勒沃库森": "Leverkusen",
    "巴黎圣日耳曼": "Paris SG",
    "大巴黎": "Paris SG",
    "马赛": "Marseille",
    "摩纳哥": "Monaco",
    "阿贾克斯": "Ajax",
    "埃因霍温": "PSV Eindhoven",
    "费耶诺德": "Feyenoord",
    "本菲卡": "Benfica",
    "波尔图": "Porto",
    "葡萄牙体育": "Sp Lisbon",
}


def season_code(on: date | None = None) -> str:
    """European season code, August through July. December 2026 is ``2627``."""
    day = on or date.today()
    start = day.year if day.month >= 8 else day.year - 1
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def csv_url(division: str, season: str) -> str:
    return f"{CSV_ROOT}/{season}/{division}.csv"


def _price(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number) or number <= 1:
        return None
    return number


def _goals(value: str | None) -> int | None:
    text = (value or "").strip()
    if text.isdigit():
        return int(text)
    return None


def _parse_date(value: str | None) -> str | None:
    text = (value or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _closing(row: dict[str, str]) -> tuple[dict[str, float] | None, str | None]:
    for label, columns in _CLOSING_SETS:
        if not all(column in row for column in columns):
            continue
        prices = [_price(row.get(column)) for column in columns]
        if any(price is None for price in prices):
            continue
        home, draw, away = prices
        assert home is not None and draw is not None and away is not None
        return {"home": home, "draw": draw, "away": away}, label
    return None, None


def _closing_totals(row: dict[str, str]) -> tuple[dict[str, float] | None, str | None]:
    """Closing over/under 2.5 prices. Missing prices stay missing."""
    for label, columns in _TOTALS_SETS:
        if not all(column in row for column in columns):
            continue
        over = _price(row.get(columns[0]))
        under = _price(row.get(columns[1]))
        if over is None or under is None:
            continue
        return {"over": over, "under": under}, label
    return None, None


def parse_csv(text: str, *, league: str, division: str) -> list[dict[str, Any]]:
    """Parse one season file. Rows without a date or a full-time score are omitted."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if reader.fieldnames is None:
        raise PublicSourceError(f"{division} CSV has no header")
    matches: list[dict[str, Any]] = []
    for row in reader:
        if not isinstance(row, dict):
            continue
        played = _parse_date(row.get("Date"))
        home = (row.get("HomeTeam") or "").strip()
        away = (row.get("AwayTeam") or "").strip()
        home_goals = _goals(row.get("FTHG"))
        away_goals = _goals(row.get("FTAG"))
        if played is None or not home or not away or home_goals is None or away_goals is None:
            continue
        closing, book = _closing(row)
        totals, totals_book = _closing_totals(row)
        missing = [] if closing else ["closing_odds"]
        matches.append(
            {
                "date": played,
                "league": league,
                "division": division,
                "home": home,
                "away": away,
                "home_goals": home_goals,
                "away_goals": away_goals,
                "closing_odds": closing,
                "closing_odds_source": book,
                "closing_totals_odds": totals,
                "closing_totals_source": totals_book,
                "missing": missing,
                "source": SOURCE,
            }
        )
    return matches


def de_vig(odds: dict[str, float] | None) -> dict[str, float] | None:
    """Return 1X2 probabilities when all three closing prices exist."""
    if not odds:
        return None
    prices = []
    for key in ("home", "draw", "away"):
        value = odds.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number) or number <= 1:
            return None
        prices.append(number)
    inverse = [1.0 / price for price in prices]
    total = sum(inverse)
    if total <= 0:
        return None
    return {key: inverse[index] / total for index, key in enumerate(("home", "draw", "away"))}


def _cache_path(division: str, season: str):
    safe_division = "".join(char for char in division if char.isalnum())
    safe_season = "".join(char for char in season if char.isdigit())
    if not safe_division or len(safe_season) != 4:
        raise ValueError("invalid division or season")
    return get_data_dir("cache", "public", f"fdcouk_{safe_division}_{safe_season}.json")


def _cached_text(path, ttl_seconds: float) -> tuple[str, str] | None:
    if not path.is_file():
        return None
    try:
        payload = json_loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        return None
    fetched_at = payload.get("fetched_at")
    try:
        fetched = datetime.fromisoformat(str(fetched_at))
    except (TypeError, ValueError):
        return None
    if fetched.tzinfo is None:
        return None
    age = (utc_now() - fetched).total_seconds()
    if age <= ttl_seconds:
        return payload["text"], "cache"
    return payload["text"], "stale"


def json_loads(text: str) -> Any:
    import json

    return json.loads(text)


def download_csv(
    division: str,
    season: str,
    *,
    ttl_seconds: float = 12 * 3600,
    use_cache: bool = True,
    transport=None,
) -> tuple[str, str]:
    """Return ``(csv_text, freshness)``. A failed refresh can reuse a stale cache."""
    path = _cache_path(division, season)
    cached = _cached_text(path, ttl_seconds) if use_cache else None
    if cached and cached[1] == "cache":
        return cached
    url = csv_url(division, season)
    try:
        text = fetch_text(
            url,
            headers={"Accept": "text/csv, text/plain, */*;q=0.8", "Referer": "https://www.football-data.co.uk/data.php"},
            transport=transport,
        )
    except PublicSourceError:
        if cached:
            return cached[0], "stale_cache"
        raise
    if "HomeTeam" not in text or "FTHG" not in text:
        raise PublicSourceError(f"{division} CSV header was not recognized")
    if use_cache:
        save_json({"fetched_at": utc_now().isoformat(), "source": SOURCE, "text": text}, path)
    return text, "fresh"


def load_historical_matches(
    *,
    leagues: tuple[tuple[str, str], ...] | None = None,
    seasons: tuple[str, ...] | None = None,
    on: date | None = None,
    ttl_seconds: float = 12 * 3600,
    use_cache: bool = True,
    transport=None,
    sleep: Callable[[float], None] | None = None,
    pause_seconds: float = 0.5,
) -> dict[str, Any]:
    """Download the configured leagues. One league failing does not drop the others."""
    selected = leagues if leagues is not None else LEAGUES
    season_list = seasons if seasons is not None else (season_code(on),)
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    used: list[str] = []
    previous_network = False
    for league, division in selected:
        for season in season_list:
            if previous_network and pause_seconds > 0:
                if sleep is not None:
                    sleep(pause_seconds)
                elif transport is None:
                    import time

                    time.sleep(pause_seconds)
            previous_network = False
            try:
                text, freshness = download_csv(
                    division,
                    season,
                    ttl_seconds=ttl_seconds,
                    use_cache=use_cache,
                    transport=transport,
                )
                parsed = parse_csv(text, league=league, division=division)
            except PublicSourceError as error:
                previous_network = True
                errors.append({"league": league, "division": division, "season": season, "error": str(error)})
                continue
            previous_network = freshness != "cache"
            for row in parsed:
                row["season"] = season
                row["freshness"] = freshness
            rows.extend(parsed)
            used.append(f"{league}:{season}")
    rows.sort(key=lambda item: (item["date"], item["league"], item["home"], item["away"]))
    return {
        "source": SOURCE if rows else "missing",
        "matches": rows,
        "match_count": len(rows),
        "leagues": used,
        "errors": errors,
    }


def elo_ratings(
    rows: list[dict[str, Any]],
    *,
    k: float = 20.0,
    home_advantage: float = 60.0,
    initial: float = 1500.0,
) -> dict[str, dict[str, float | int]]:
    """Chronological Elo. ``home_advantage`` is used only in the expected score."""
    ratings: dict[str, float] = {}
    played: dict[str, int] = {}
    ordered = sorted(rows, key=lambda item: (item.get("date") or "", item.get("home") or ""))
    for row in ordered:
        home = str(row.get("home") or "")
        away = str(row.get("away") or "")
        home_goals = row.get("home_goals")
        away_goals = row.get("away_goals")
        if not home or not away or not isinstance(home_goals, int) or not isinstance(away_goals, int):
            continue
        home_rating = ratings.get(home, initial)
        away_rating = ratings.get(away, initial)
        expected = 1.0 / (1.0 + 10 ** ((away_rating - (home_rating + home_advantage)) / 400.0))
        if home_goals > away_goals:
            score = 1.0
        elif home_goals == away_goals:
            score = 0.5
        else:
            score = 0.0
        ratings[home] = home_rating + k * (score - expected)
        ratings[away] = away_rating + k * ((1.0 - score) - (1.0 - expected))
        played[home] = played.get(home, 0) + 1
        played[away] = played.get(away, 0) + 1
    return {
        name: {"rating": round(rating, 3), "played": played.get(name, 0)}
        for name, rating in ratings.items()
    }


def prematch_elo(
    rows: list[dict[str, Any]],
    *,
    k: float = 20.0,
    home_advantage: float = 60.0,
    initial: float = 1500.0,
) -> list[tuple[dict[str, Any], float | None, float | None]]:
    """Elo of each row before that calendar day, in ``elo_ratings`` order.

    Every match on one date sees the ratings from earlier dates only. A club
    that has not played yet is None, the same gap ``lookup_elo`` leaves.
    """
    ordered = sorted(rows, key=lambda item: (item.get("date") or "", item.get("home") or ""))
    ratings: dict[str, float] = {}
    played: dict[str, int] = {}
    result: list[tuple[dict[str, Any], float | None, float | None]] = []
    index = 0
    while index < len(ordered):
        day = ordered[index].get("date")
        snapshot = dict(ratings)
        seen = set(played)
        batch: list[dict[str, Any]] = []
        while index < len(ordered) and ordered[index].get("date") == day:
            batch.append(ordered[index])
            index += 1
        for row in batch:
            home = str(row.get("home") or "")
            away = str(row.get("away") or "")
            home_goals = row.get("home_goals")
            away_goals = row.get("away_goals")
            if not home or not away or isinstance(home_goals, bool) or isinstance(away_goals, bool):
                result.append((row, None, None))
                continue
            if not isinstance(home_goals, int) or not isinstance(away_goals, int):
                result.append((row, None, None))
                continue
            home_before = snapshot[home] if home in seen else None
            away_before = snapshot[away] if away in seen else None
            result.append((row, home_before, away_before))
        for row in batch:
            home = str(row.get("home") or "")
            away = str(row.get("away") or "")
            home_goals = row.get("home_goals")
            away_goals = row.get("away_goals")
            if not home or not away or not isinstance(home_goals, int) or not isinstance(away_goals, int):
                continue
            if isinstance(home_goals, bool) or isinstance(away_goals, bool):
                continue
            home_rating = ratings.get(home, initial)
            away_rating = ratings.get(away, initial)
            expected = 1.0 / (1.0 + 10 ** ((away_rating - (home_rating + home_advantage)) / 400.0))
            if home_goals > away_goals:
                score = 1.0
            elif home_goals == away_goals:
                score = 0.5
            else:
                score = 0.0
            ratings[home] = home_rating + k * (score - expected)
            ratings[away] = away_rating + k * ((1.0 - score) - (1.0 - expected))
            played[home] = played.get(home, 0) + 1
            played[away] = played.get(away, 0) + 1
    return result


def lookup_elo(name: str, table: dict[str, dict[str, float | int]]) -> float | None:
    """Resolve a CSV name or a known Jingcai short name. Unknown names stay missing."""
    if not name or not table:
        return None
    if name in table:
        return float(table[name]["rating"])
    folded = {key.casefold(): key for key in table}
    found = folded.get(name.casefold())
    if found:
        return float(table[found]["rating"])
    translated = CN_TEAM_NAMES.get(name.strip())
    if translated and translated in table:
        return float(table[translated]["rating"])
    for key in table:
        if teams_match(name, key) or (translated and teams_match(translated, key)):
            return float(table[key]["rating"])
    return None


def _tau(home_goals: int, away_goals: int, lam: float, mu: float, rho: float) -> float:
    if home_goals == 0 and away_goals == 0:
        return max(0.0, 1.0 - lam * mu * rho)
    if home_goals == 0 and away_goals == 1:
        return 1.0 + lam * rho
    if home_goals == 1 and away_goals == 0:
        return 1.0 + mu * rho
    if home_goals == 1 and away_goals == 1:
        return max(0.0, 1.0 - rho)
    return 1.0


def _log_poisson(goals: int, lam: float) -> float:
    if lam <= 0:
        return 0.0 if goals == 0 else float("-inf")
    return -lam + goals * math.log(lam) - math.lgamma(goals + 1)


def estimate_rho(rows: list[dict[str, Any]], *, min_matches: int = 30) -> dict[str, Any]:
    """Grid-search Dixon-Coles rho using each side's average goals.

    This is a research estimate. It is not written back to the model settings.
    Fewer than ``min_matches`` finished rows, or a non-positive average, returns
    ``rho: null``.
    """
    finished = [
        row for row in rows
        if isinstance(row.get("home_goals"), int) and isinstance(row.get("away_goals"), int)
    ]
    if len(finished) < min_matches:
        return {"rho": None, "matches": len(finished), "applied": False, "source": SOURCE}
    lam = sum(int(row["home_goals"]) for row in finished) / len(finished)
    mu = sum(int(row["away_goals"]) for row in finished) / len(finished)
    if lam <= 0.05 or mu <= 0.05:
        return {"rho": None, "matches": len(finished), "lambda_home": lam, "lambda_away": mu, "applied": False, "source": SOURCE}
    best_rho = 0.0
    best_score = float("-inf")
    step = 0
    rho = -0.2
    while rho <= 0.2001:
        score = 0.0
        for row in finished:
            home_goals = int(row["home_goals"])
            away_goals = int(row["away_goals"])
            tau = _tau(home_goals, away_goals, lam, mu, rho)
            if tau <= 0:
                score = float("-inf")
                break
            score += math.log(tau) + _log_poisson(home_goals, lam) + _log_poisson(away_goals, mu)
        if score > best_score:
            best_score = score
            best_rho = rho
        rho = round(-0.2 + (step + 1) * 0.01, 2)
        step += 1
    return {
        "rho": None if best_score == float("-inf") else round(best_rho, 2),
        "matches": len(finished),
        "lambda_home": round(lam, 4),
        "lambda_away": round(mu, 4),
        "applied": False,
        "source": SOURCE,
    }
