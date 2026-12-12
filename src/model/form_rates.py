"""Opt-in pre-match goal rates.

The daily model does not call this module. A walk-forward study can use it
to adjust lambdas from goals already played. Every query is exclusive of the
match date: that match's score, and any later match, stays out of the window.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from src.utils.team_names import teams_match

WINDOW = 5
MIN_MATCHES = 3
LOG_CLIP = 0.35
RATIO_MIN = 0.25
RATIO_MAX = 4.0
LAMBDA_MIN = 0.15
LAMBDA_MAX = 5.0


class SideRates:
    """Recent goals for one club before a kickoff.

    ``venue_*`` is the club's recent matches at the venue of the upcoming
    match: home matches when it is about to play at home, away matches when
    it is about to play away.
    """

    __slots__ = (
        "goals_for",
        "goals_against",
        "matches",
        "venue_goals_for",
        "venue_goals_against",
        "venue_matches",
    )

    def __init__(
        self,
        goals_for: float,
        goals_against: float,
        matches: int,
        venue_goals_for: float | None,
        venue_goals_against: float | None,
        venue_matches: int,
    ) -> None:
        self.goals_for = goals_for
        self.goals_against = goals_against
        self.matches = matches
        self.venue_goals_for = venue_goals_for
        self.venue_goals_against = venue_goals_against
        self.venue_matches = venue_matches


class GoalBaseline:
    """Mean goals from matches the caller has already restricted to the past."""

    __slots__ = ("home_goals", "away_goals", "matches")

    def __init__(self, home_goals: float, away_goals: float, matches: int) -> None:
        self.home_goals = home_goals
        self.away_goals = away_goals
        self.matches = matches

    @property
    def team_goals(self) -> float:
        return (self.home_goals + self.away_goals) / 2.0


class FormIndex:
    """Chronological appearances. Lookup never includes ``before`` or later."""

    def __init__(self, appearances: dict[str, list[tuple[str, int, bool, int, int]]]) -> None:
        self._teams = appearances
        self._casefold = {name.casefold(): name for name in appearances}
        self._fuzzy: dict[str, str] = {}

    def rates(
        self,
        team: str,
        before: str,
        *,
        at_home: bool,
        limit: int = WINDOW,
        fuzzy: bool = False,
    ) -> SideRates | None:
        """Last ``limit`` finished matches with a date strictly before ``before``."""
        if not team or not isinstance(before, str) or len(before) < 10 or limit < 1:
            return None
        key = self._resolve(team, fuzzy=fuzzy)
        if key is None:
            return None
        prior = [item for item in self._teams[key] if item[0] < before]
        overall = prior[-limit:]
        venue = [item for item in prior if item[2] is at_home][-limit:]
        if not overall:
            return SideRates(0.0, 0.0, 0, None, None, 0)
        goals_for = sum(item[3] for item in overall) / len(overall)
        goals_against = sum(item[4] for item in overall) / len(overall)
        if not venue:
            return SideRates(goals_for, goals_against, len(overall), None, None, 0)
        return SideRates(
            goals_for,
            goals_against,
            len(overall),
            sum(item[3] for item in venue) / len(venue),
            sum(item[4] for item in venue) / len(venue),
            len(venue),
        )

    def _resolve(self, team: str, *, fuzzy: bool) -> str | None:
        if team in self._teams:
            return team
        folded = self._casefold.get(team.casefold())
        if folded:
            return folded
        if not fuzzy:
            return None
        cached = self._fuzzy.get(team)
        if cached is not None:
            return cached or None
        found = ""
        for key in sorted(self._teams):
            if teams_match(team, key):
                found = key
                break
        self._fuzzy[team] = found
        return found or None


def build_form_index(rows: Sequence[dict[str, Any]]) -> FormIndex:
    """Index every finished row. Queries still drop the requested date and after."""
    grouped: dict[str, list[tuple[str, int, bool, int, int]]] = {}
    sequence = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("date") or "")
        home = str(row.get("home") or "")
        away = str(row.get("away") or "")
        home_goals = row.get("home_goals")
        away_goals = row.get("away_goals")
        if len(day) < 10 or not home or not away or home == away:
            continue
        if isinstance(home_goals, bool) or isinstance(away_goals, bool):
            continue
        if not isinstance(home_goals, int) or not isinstance(away_goals, int):
            continue
        if home_goals < 0 or away_goals < 0:
            continue
        sequence += 1
        grouped.setdefault(home, []).append((day[:10], sequence, True, home_goals, away_goals))
        grouped.setdefault(away, []).append((day[:10], sequence, False, away_goals, home_goals))
    for name in grouped:
        grouped[name].sort()
    return FormIndex(grouped)


def league_goal_baseline(rows: Sequence[dict[str, Any]], *, min_matches: int = 30) -> GoalBaseline | None:
    """Home and away means. The caller decides which rows are already in the past."""
    home_goals: list[int] = []
    away_goals: list[int] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        home = row.get("home_goals")
        away = row.get("away_goals")
        if isinstance(home, bool) or isinstance(away, bool):
            continue
        if not isinstance(home, int) or not isinstance(away, int):
            continue
        if home < 0 or away < 0:
            continue
        home_goals.append(home)
        away_goals.append(away)
    if len(home_goals) < min_matches:
        return None
    count = len(home_goals)
    return GoalBaseline(sum(home_goals) / count, sum(away_goals) / count, count)


def _unit(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return min(1.0, max(0.0, number))


def _ratio(rate: float, baseline: float) -> float:
    base = baseline if math.isfinite(baseline) and baseline > 0.05 else 0.05
    numerator = rate if math.isfinite(rate) and rate > 0.05 else 0.05
    return min(RATIO_MAX, max(RATIO_MIN, numerator / base))


def _clip_lambda(value: float) -> float:
    if not math.isfinite(value):
        return 1.0
    return min(LAMBDA_MAX, max(LAMBDA_MIN, value))


def _component_log(
    attack_rate: float,
    attack_base: float,
    defence_rate: float,
    defence_base: float,
    sample: int,
    goals_weight: float,
    limit: int,
) -> float | None:
    if sample < MIN_MATCHES or goals_weight <= 0.0:
        return None
    shrink = min(1.0, sample / float(limit))
    geometric = math.sqrt(_ratio(attack_rate, attack_base) * _ratio(defence_rate, defence_base))
    if geometric <= 0.0:
        return None
    return goals_weight * shrink * math.log(geometric)


def lambda_factors(
    home_rates: SideRates | None,
    away_rates: SideRates | None,
    baseline: GoalBaseline | None,
    goals_weight: float,
    venue_weight: float,
    *,
    limit: int = WINDOW,
) -> dict[str, float]:
    """Multipliers for home and away lambdas. 1 means no adjustment.

    Overall recent scoring is compared with the league's per-team goal rate.
    Venue scoring is compared with the league home rate or away rate, matching
    the venue of the upcoming match. ``venue_weight`` mixes those two logs.
    A side with fewer than three finished matches contributes nothing.
    """
    neutral = {"home": 1.0, "away": 1.0}
    weight = _unit(goals_weight)
    venue = _unit(venue_weight)
    if weight <= 0.0 or home_rates is None or away_rates is None or baseline is None:
        return neutral
    if baseline.matches < 1 or baseline.team_goals <= 0.0:
        return neutral

    def _mix(overall_log: float | None, venue_log: float | None) -> float:
        if overall_log is None and venue_log is None:
            return 0.0
        if venue_log is None or venue <= 0.0:
            shift = 0.0 if overall_log is None else overall_log
        elif overall_log is None or venue >= 1.0:
            shift = venue_log
        else:
            shift = (1.0 - venue) * overall_log + venue * venue_log
        return min(LOG_CLIP, max(-LOG_CLIP, shift))

    home_overall = _component_log(
        home_rates.goals_for,
        baseline.team_goals,
        away_rates.goals_against,
        baseline.team_goals,
        min(home_rates.matches, away_rates.matches),
        weight,
        limit,
    )
    away_overall = _component_log(
        away_rates.goals_for,
        baseline.team_goals,
        home_rates.goals_against,
        baseline.team_goals,
        min(home_rates.matches, away_rates.matches),
        weight,
        limit,
    )
    home_venue = None
    away_venue = None
    if (
        home_rates.venue_goals_for is not None
        and home_rates.venue_goals_against is not None
        and away_rates.venue_goals_for is not None
        and away_rates.venue_goals_against is not None
    ):
        home_venue = _component_log(
            home_rates.venue_goals_for,
            baseline.home_goals,
            away_rates.venue_goals_against,
            baseline.home_goals,
            min(home_rates.venue_matches, away_rates.venue_matches),
            weight,
            limit,
        )
        away_venue = _component_log(
            away_rates.venue_goals_for,
            baseline.away_goals,
            home_rates.venue_goals_against,
            baseline.away_goals,
            min(home_rates.venue_matches, away_rates.venue_matches),
            weight,
            limit,
        )
    return {
        "home": math.exp(_mix(home_overall, home_venue)),
        "away": math.exp(_mix(away_overall, away_venue)),
    }


def adjust_lambdas(
    lam_home: float,
    lam_away: float,
    home_rates: SideRates | None,
    away_rates: SideRates | None,
    baseline: GoalBaseline | None,
    goals_weight: float,
    venue_weight: float,
) -> tuple[float, float]:
    """Scale both lambdas. A zero goals weight returns the inputs unchanged."""
    if _unit(goals_weight) <= 0.0:
        return lam_home, lam_away
    factors = lambda_factors(home_rates, away_rates, baseline, goals_weight, venue_weight)
    if abs(factors["home"] - 1.0) < 1e-15 and abs(factors["away"] - 1.0) < 1e-15:
        return lam_home, lam_away
    return _clip_lambda(lam_home * factors["home"]), _clip_lambda(lam_away * factors["away"])
