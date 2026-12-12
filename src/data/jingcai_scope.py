"""Keep the daily slate on one Jingcai sales day.

External odds and football-data.org fixtures may enrich a match that is
already on that ``businessDate``. They never add a match of their own.
Offline replay and walk-forward backtests do not use this filter.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from src.utils.team_names import teams_match

JINGCAI_ONLY_ENV = "JINGCAI_ONLY"
KICKOFF_WINDOW_HOURS = 6.0

REASON_UNAVAILABLE = (
    "Daily run is Jingcai-only and needs a fresh Jingcai slate or snapshot. "
    "sporttery.cn 不可达，且本地竞彩快照缺失或已过期。"
    "这一次不预测 football-data.org 或 The Odds API 里的非竞彩场次。"
)
REASON_EMPTY = (
    "Daily run is Jingcai-only and needs a fresh Jingcai slate or snapshot. "
    "目标北京销售日 businessDate 的竞彩足球场次为 0。"
    "这一次不预测非竞彩联赛场次。"
)


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def jingcai_only_enabled(config: dict[str, Any] | None = None) -> bool:
    """Daily default is Jingcai-only. ``JINGCAI_ONLY`` overrides the yaml flag."""
    raw = os.environ.get(JINGCAI_ONLY_ENV)
    if raw is not None and raw.strip():
        return _as_bool(raw, default=True)
    pipeline = config.get("pipeline") if isinstance(config, dict) else None
    if isinstance(pipeline, dict) and "jingcai_only" in pipeline:
        return _as_bool(pipeline.get("jingcai_only"), default=True)
    return True


def parse_kickoff(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def kickoffs_within_window(
    left: Any,
    right: Any,
    window_hours: float = KICKOFF_WINDOW_HOURS,
) -> bool:
    """True only when both kickoffs parse and sit inside the window."""
    start = parse_kickoff(left)
    end = parse_kickoff(right)
    if start is None or end is None:
        return False
    if window_hours < 0:
        return False
    return abs(start - end) <= timedelta(hours=window_hours)


def _fixture_names(row: dict[str, Any]) -> tuple[list[str], list[str]]:
    home = row.get("homeTeam") if isinstance(row.get("homeTeam"), dict) else {}
    away = row.get("awayTeam") if isinstance(row.get("awayTeam"), dict) else {}
    homes = [str(home.get("name") or ""), str(home.get("shortName") or "")]
    aways = [str(away.get("name") or ""), str(away.get("shortName") or "")]
    return [name for name in homes if name], [name for name in aways if name]


def _external_names(row: dict[str, Any], kind: str) -> tuple[list[str], list[str], Any]:
    if kind == "fixture":
        homes, aways = _fixture_names(row)
        return homes, aways, row.get("utcDate")
    home = str(row.get("home_team") or "")
    away = str(row.get("away_team") or "")
    kickoff = row.get("commence_time") or row.get("utcDate")
    return [home] if home else [], [away] if away else [], kickoff


def _same_direction(homes: list[str], aways: list[str], other_homes: list[str], other_aways: list[str]) -> bool:
    if not homes or not aways or not other_homes or not other_aways:
        return False
    home_ok = any(teams_match(left, right) for left in homes for right in other_homes)
    away_ok = any(teams_match(left, right) for left in aways for right in other_aways)
    return home_ok and away_ok


def match_external(
    jingcai_matches: list[dict[str, Any]],
    row: dict[str, Any],
    *,
    kind: str,
    window_hours: float = KICKOFF_WINDOW_HOURS,
) -> tuple[str, dict[str, Any] | None]:
    """Return ``(match, fixture)``, ``(kickoff_outside_window, None)``, or ``(not_on_jingcai_slate, None)``."""
    other_homes, other_aways, other_kick = _external_names(row, kind)
    outside = False
    for fixture in jingcai_matches:
        homes, aways = _fixture_names(fixture)
        if not _same_direction(homes, aways, other_homes, other_aways):
            continue
        if kickoffs_within_window(fixture.get("utcDate"), other_kick, window_hours):
            return "match", fixture
        outside = True
    if outside:
        return "kickoff_outside_window", None
    return "not_on_jingcai_slate", None


def _label_fixture(row: dict[str, Any]) -> str:
    home = row.get("homeTeam") if isinstance(row.get("homeTeam"), dict) else {}
    away = row.get("awayTeam") if isinstance(row.get("awayTeam"), dict) else {}
    home_name = home.get("shortName") or home.get("name") or ""
    away_name = away.get("shortName") or away.get("name") or ""
    return f"{home_name} vs {away_name}"


def _label_odds(row: dict[str, Any]) -> str:
    return f"{row.get('home_team') or ''} vs {row.get('away_team') or ''}"


def _exclude(row: dict[str, Any], kind: str, reason: str) -> dict[str, Any]:
    source = "football-data.org" if kind == "fixture" else "the-odds-api"
    label = _label_fixture(row) if kind == "fixture" else _label_odds(row)
    return {"match": label, "source": source, "reason": reason}


def _find_jingcai_odds(odds_rows: list[dict[str, Any]], fixture: dict[str, Any]) -> dict[str, Any] | None:
    homes, aways = _fixture_names(fixture)
    for row in odds_rows:
        other_homes, other_aways, _kick = _external_names(row, "odds")
        if _same_direction(homes, aways, other_homes, other_aways):
            return row
    return None


def _usable_totals(totals: Any) -> bool:
    """True when a totals object can move the over/under market.

    The Odds API row always carries a totals object. Empty prices must not
    replace a Jingcai goal-bucket probability.
    """
    if not isinstance(totals, dict):
        return False
    over = totals.get("over_avg")
    under = totals.get("under_avg")
    if (
        isinstance(over, (int, float))
        and not isinstance(over, bool)
        and isinstance(under, (int, float))
        and not isinstance(under, bool)
        and float(over) > 1
        and float(under) > 1
    ):
        return True
    implied = totals.get("over_implied")
    if isinstance(implied, bool) or not isinstance(implied, (int, float)):
        return False
    return 0.0 < float(implied) < 1.0


def _overlay_odds(baseline: dict[str, Any] | None, external: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any]:
    homes, aways = _fixture_names(fixture)
    merged = dict(baseline or {})
    merged["home_team"] = homes[0] if homes else merged.get("home_team")
    merged["away_team"] = aways[0] if aways else merged.get("away_team")
    merged["implied_probs"] = external.get("implied_probs") or {}
    if external.get("avg_odds"):
        merged["avg_odds"] = external.get("avg_odds")
    if _usable_totals(external.get("totals")):
        merged["totals"] = external.get("totals")
    merged["source"] = "the-odds-api"
    if external.get("sport_key"):
        merged["sport_key"] = external.get("sport_key")
    if external.get("bookmaker_count") is not None:
        merged["bookmaker_count"] = external.get("bookmaker_count")
    if external.get("commence_time"):
        merged["commence_time"] = external.get("commence_time")
    merged["enriched_from"] = "the-odds-api"
    merged["jingcai_fixture"] = True
    return merged


def restrict_daily_fixtures(
    jingcai_fixtures: dict[str, Any],
    jingcai_odds: dict[str, Any],
    api_fixtures: list[dict[str, Any]] | None,
    api_odds: list[dict[str, Any]] | None,
    *,
    window_hours: float = KICKOFF_WINDOW_HOURS,
) -> dict[str, Any]:
    """Return the Jingcai slate, with external odds and team ids attached when they align."""
    slate = [row for row in (jingcai_fixtures.get("matches") or []) if isinstance(row, dict)]
    baseline_odds = [row for row in (jingcai_odds.get("matches") or []) if isinstance(row, dict)]
    external_fixtures = [row for row in (api_fixtures or []) if isinstance(row, dict)]
    external_odds = [row for row in (api_odds or []) if isinstance(row, dict)]

    excluded: list[dict[str, Any]] = []
    fixture_by_id: dict[int, dict[str, Any]] = {}
    odds_by_id: dict[int, dict[str, Any]] = {}

    for row in external_fixtures:
        reason, fixture = match_external(slate, row, kind="fixture", window_hours=window_hours)
        if reason != "match" or fixture is None:
            excluded.append(_exclude(row, "fixture", reason))
            continue
        fixture_by_id[id(fixture)] = row
    for row in external_odds:
        reason, fixture = match_external(slate, row, kind="odds", window_hours=window_hours)
        if reason != "match" or fixture is None:
            excluded.append(_exclude(row, "odds", reason))
            continue
        if not row.get("implied_probs"):
            excluded.append(_exclude(row, "odds", "external_odds_unusable"))
            continue
        odds_by_id[id(fixture)] = row

    kept: list[dict[str, Any]] = []
    odds_rows: list[dict[str, Any]] = []
    enriched: list[dict[str, Any]] = []
    for fixture in slate:
        copied = dict(fixture)
        home = dict(copied.get("homeTeam") or {})
        away = dict(copied.get("awayTeam") or {})
        copied["homeTeam"] = home
        copied["awayTeam"] = away
        copied["jingcai"] = True
        copied["source"] = copied.get("source") or "sporttery.cn"
        external_fixture = fixture_by_id.get(id(fixture))
        form_attached = False
        if isinstance(external_fixture, dict):
            external_home = external_fixture.get("homeTeam") if isinstance(external_fixture.get("homeTeam"), dict) else {}
            external_away = external_fixture.get("awayTeam") if isinstance(external_fixture.get("awayTeam"), dict) else {}
            home_id = external_home.get("id")
            away_id = external_away.get("id")
            if home_id not in (None, "") and away_id not in (None, ""):
                competition = external_fixture.get("competition") if isinstance(external_fixture.get("competition"), dict) else {}
                copied["external_team_ids"] = {
                    "source": "football-data.org",
                    "home": home_id,
                    "away": away_id,
                    "competition": competition.get("code"),
                }
                form_attached = True
        baseline = _find_jingcai_odds(baseline_odds, fixture)
        external_price = odds_by_id.get(id(fixture))
        if isinstance(external_price, dict):
            odds_rows.append(_overlay_odds(baseline, external_price, copied))
            odds_attached = True
        elif isinstance(baseline, dict):
            kept_odds = dict(baseline)
            kept_odds["jingcai_fixture"] = True
            odds_rows.append(kept_odds)
            odds_attached = False
        else:
            odds_attached = False
        kept.append(copied)
        enriched.append(
            {
                "match": _label_fixture(copied),
                "odds": odds_attached,
                "form": form_attached,
            }
        )

    fixtures_doc = dict(jingcai_fixtures)
    fixtures_doc["matches"] = kept
    fixtures_doc["count"] = len(kept)
    fixtures_doc["source"] = jingcai_fixtures.get("source") or "sporttery.cn"
    fixtures_doc["jingcai_only"] = True
    odds_doc = dict(jingcai_odds)
    odds_doc["matches"] = odds_rows
    odds_doc["source"] = jingcai_odds.get("source") or "sporttery.cn"
    odds_doc["jingcai_only"] = True
    return {
        "fixtures": fixtures_doc,
        "odds": odds_doc,
        "excluded_non_jingcai": excluded,
        "enriched": enriched,
    }


def empty_jingcai_scope(
    target_date: str,
    *,
    status: str,
    reason: str,
    api_fixtures: list[dict[str, Any]] | None = None,
    api_odds: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Zero-match daily result. External rows are recorded as excluded, not scored."""
    restricted = restrict_daily_fixtures(
        {"target_date": target_date, "count": 0, "source": "sporttery.cn", "matches": []},
        {"source": "sporttery.cn", "matches": []},
        api_fixtures,
        api_odds,
    )
    return {
        "status": status,
        "reason": reason,
        "fixtures": restricted["fixtures"],
        "odds": restricted["odds"],
        "excluded_non_jingcai": restricted["excluded_non_jingcai"],
        "enriched": [],
        "withhold_non_jingcai": True,
    }
