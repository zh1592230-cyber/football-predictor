#!/usr/bin/env python3
"""Offline walk-forward for market-off v0.9.8 and pre-match goal form.

Production stays on ``configs/MODEL_settings_v0.9.8.json``. This module only
reads that file. Form weights are chosen on a validation slice that ends
before each test window. The daily pipeline does not apply these weights.

Research probabilities only.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence

from src.backtest.metrics import unit_probabilities
from src.backtest.scoreline import cell_log_loss, market_over_probability, matrix_from_labels, top_score_keys
from src.backtest.settle import score_probabilities
from src.backtest.walkforward import _choose_market_weight
from src.config import BASE_DIR
from src.data.public_history import de_vig, prematch_elo
from src.data.public_http import PublicSourceError
from src.model.dixon_coles import XI_GRID, fit_league, match_rates
from src.model.form_rates import (
    GoalBaseline,
    SideRates,
    adjust_lambdas,
    build_form_index,
    league_goal_baseline,
)
from src.pipeline import estimate_lambda
from src.predict import (
    load_settings,
    matrix_expected_goals,
    matrix_over_probability,
    outcomes_from_matrix,
    predict,
    score_matrix,
)
from src.runtime_config import PRODUCTION_SETTINGS_PATH, RELEASE_VERSION
from src.utils import save_json

V098_SETTINGS = "configs/MODEL_settings_v0.9.8.json"
REPORT_DATE = "2026-12-12"
CORE_LEAGUES: tuple[tuple[str, str], ...] = (
    ("PL", "E0"),
    ("ELC", "E1"),
    ("PD", "SP1"),
    ("SA", "I1"),
    ("BL1", "D1"),
    ("FL1", "F1"),
    ("DED", "N1"),
    ("PPL", "P1"),
)
LEAGUE_CODES = tuple(code for code, _division in CORE_LEAGUES)
FORM_GRID: tuple[tuple[float, float], ...] = (
    (0.0, 0.0),
    (0.2, 0.0),
    (0.2, 0.5),
    (0.2, 1.0),
    (0.4, 0.0),
    (0.4, 0.5),
    (0.4, 1.0),
)
PRIMARY_VARIANTS = (
    "market",
    "dc",
    "dc_form",
    "dc_market_lambda_blend",
    "v098_market",
    "v098_market_form",
    "v098_no_odds",
    "v098_no_odds_form",
)
FORM_VARIANTS = ("dc_form", "v098_market_form", "v098_no_odds_form")
FORM_BASELINE = {
    "dc_form": "dc",
    "v098_market_form": "v098_market",
    "v098_no_odds_form": "v098_no_odds",
}
VARIANT_LABELS = {
    "market": "De-vigged closing market",
    "dc": "Dixon-Coles",
    "dc_form": "Dixon-Coles + validation-selected goal form",
    "dc_market_lambda_blend": "Market/DC lambda blend",
    "v098_market": "v0.9.8 with market blend",
    "v098_market_form": "v0.9.8 market blend + validation-selected goal form",
    "v098_no_odds": "v0.9.8 with market inputs off",
    "v098_no_odds_form": "v0.9.8 market inputs off + validation-selected goal form",
}
FALLBACK_NO_ODDS_LAMBDAS = (1.35, 1.10)
_OUTCOMES = ("home", "draw", "away")


def _day(value: Any) -> date | None:
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _actual(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "home"
    if home_goals < away_goals:
        return "away"
    return "draw"


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(math.fsum(values) / len(values), 6)


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def no_odds_settings(base: dict[str, Any]) -> dict[str, Any]:
    """Copy of v0.9.8 with every market-price input forced off.

    The copy is what the study passes in. The settings file is not rewritten.
    """
    settings = dict(base)
    settings["ignore_market_inputs"] = True
    settings["market_blend_weight"] = 0.0
    settings["totals_blend_weight"] = 0.0
    settings["calibrate_lambda_to_totals"] = False
    settings["correct_score_blend_weight"] = 0.0
    return settings


def no_odds_lambdas(baseline: GoalBaseline | None) -> tuple[float, float]:
    """League mean goals. A thin slice keeps a fixed home/away prior."""
    if baseline is None:
        return FALLBACK_NO_ODDS_LAMBDAS
    return (
        min(4.5, max(0.4, float(baseline.home_goals))),
        min(4.5, max(0.4, float(baseline.away_goals))),
    )


def closing_totals(row: dict[str, Any]) -> dict[str, Any] | None:
    prices = row.get("closing_totals_odds")
    if not isinstance(prices, dict):
        return None
    over = prices.get("over")
    under = prices.get("under")
    if over is None or under is None:
        return None
    return {"over_odds": over, "under_odds": under}


def _safe_probabilities(probabilities: dict[str, Any] | None) -> dict[str, float] | None:
    if not isinstance(probabilities, dict):
        return None
    clipped: dict[str, float] = {}
    for key in _OUTCOMES:
        raw = probabilities.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        number = float(raw)
        if not math.isfinite(number):
            return None
        clipped[key] = min(1.0, max(0.0, number))
    return unit_probabilities(clipped)


def forecast_v098(
    lam_home: float,
    lam_away: float,
    *,
    context: str,
    settings: dict[str, Any],
    market: dict[str, float] | None,
    totals: dict[str, Any] | None,
    elo_home: float | None,
    elo_away: float | None,
    home_rates: SideRates | None,
    away_rates: SideRates | None,
    baseline: GoalBaseline | None,
    goals_weight: float,
    venue_weight: float,
) -> dict[str, Any]:
    """v0.9.8 probabilities after an optional pre-match lambda adjustment."""
    lam_h, lam_a = adjust_lambdas(
        lam_home,
        lam_away,
        home_rates,
        away_rates,
        baseline,
        goals_weight,
        venue_weight,
    )
    kwargs: dict[str, Any] = {}
    if elo_home is not None and elo_away is not None:
        kwargs["elo_home"] = elo_home
        kwargs["elo_away"] = elo_away
    ignore = bool(settings.get("ignore_market_inputs"))
    return predict(
        lam_h,
        lam_a,
        context=context,
        market_probs=None if ignore else market,
        market_totals=None if ignore else totals,
        settings_override=settings,
        return_intermediate=True,
        **kwargs,
    )


def forecast_dc(
    lam: float,
    mu: float,
    rho: float,
    home_rates: SideRates | None,
    away_rates: SideRates | None,
    baseline: GoalBaseline | None,
    goals_weight: float,
    venue_weight: float,
) -> tuple[dict[tuple[int, int], float], dict[str, float]]:
    lam_h, lam_a = adjust_lambdas(lam, mu, home_rates, away_rates, baseline, goals_weight, venue_weight)
    matrix = score_matrix(lam_h, lam_a, rho)
    return matrix, outcomes_from_matrix(matrix)


def _log_loss(probabilities: dict[str, Any] | None, actual: str) -> float | None:
    normalized = _safe_probabilities(probabilities)
    if normalized is None:
        return None
    return float(score_probabilities(normalized, actual)["log_loss"])


def choose_form_weight(
    items: Sequence[dict[str, Any]],
    regime: str,
    settings: dict[str, Any],
    *,
    min_count: int = 30,
) -> dict[str, Any]:
    """Pick a grid point by 1X2 log-loss. Ties keep the smaller weight.

    ``items`` must already be restricted to matches before the test window.
    """
    best_goals = 0.0
    best_venue = 0.0
    best_loss = float("inf")
    best_n = 0
    for goals_weight, venue_weight in FORM_GRID:
        losses: list[float] = []
        for item in items:
            loss = _prepared_log_loss(item, regime, settings, goals_weight, venue_weight)
            if loss is None:
                continue
            losses.append(loss)
        if len(losses) < min_count:
            continue
        loss = math.fsum(losses) / len(losses)
        if loss < best_loss - 1.0e-12 or (
            abs(loss - best_loss) <= 1.0e-12 and (goals_weight, venue_weight) < (best_goals, best_venue)
        ):
            best_loss = loss
            best_goals = goals_weight
            best_venue = venue_weight
            best_n = len(losses)
        elif best_n == 0:
            best_n = len(losses)
    return {
        "goals_weight": best_goals,
        "venue_weight": best_venue,
        "validation_log_loss": None if best_loss == float("inf") else round(best_loss, 6),
        "validation_n": best_n,
    }


def _prepared_log_loss(
    item: dict[str, Any],
    regime: str,
    settings: dict[str, Any],
    goals_weight: float,
    venue_weight: float,
) -> float | None:
    if regime == "dc":
        rates = item.get("dc_rates")
        if not isinstance(rates, tuple):
            return None
        _matrix, probabilities = forecast_dc(
            rates[0],
            rates[1],
            rates[2],
            item.get("home_rates"),
            item.get("away_rates"),
            item.get("baseline"),
            goals_weight,
            venue_weight,
        )
        return _log_loss(probabilities, str(item["actual"]))
    if regime == "v098_market":
        lambdas = item.get("lam_market")
        used = settings
    else:
        lambdas = item.get("lam_no_odds")
        used = settings
    if not isinstance(lambdas, tuple):
        return None
    result = forecast_v098(
        lambdas[0],
        lambdas[1],
        context=str(item.get("context") or "domestic"),
        settings=used,
        market=item.get("market"),
        totals=item.get("totals"),
        elo_home=item.get("elo_home"),
        elo_away=item.get("elo_away"),
        home_rates=item.get("home_rates"),
        away_rates=item.get("away_rates"),
        baseline=item.get("baseline"),
        goals_weight=goals_weight,
        venue_weight=venue_weight,
    )
    return _log_loss(result["outcomes"], str(item["actual"]))


class _Bucket:
    def __init__(self) -> None:
        self.brier: list[float] = []
        self.log_loss: list[float] = []
        self.rps: list[float] = []
        self.score_ll: list[float] = []
        self.top1: list[float] = []
        self.top3: list[float] = []
        self.ou: list[float] = []
        self.pred_goals: list[float] = []
        self.actual_goals: list[float] = []

    def add_model(
        self,
        probabilities: dict[str, Any],
        matrix: dict[tuple[int, int], float],
        home_goals: int,
        away_goals: int,
    ) -> None:
        normalized = _safe_probabilities(probabilities)
        if normalized is None:
            return
        scores = score_probabilities(normalized, _actual(home_goals, away_goals))
        self.brier.append(scores["brier"])
        self.log_loss.append(scores["log_loss"])
        self.rps.append(scores["rps"])
        ranked = top_score_keys(matrix, 3)
        actual = (home_goals, away_goals)
        self.top1.append(1.0 if ranked and ranked[0] == actual else 0.0)
        self.top3.append(1.0 if actual in ranked else 0.0)
        self.score_ll.append(cell_log_loss(matrix, home_goals, away_goals))
        happened = 1.0 if home_goals + away_goals >= 3 else 0.0
        self.ou.append((matrix_over_probability(matrix) - happened) ** 2)
        self.pred_goals.append(matrix_expected_goals(matrix))
        self.actual_goals.append(float(home_goals + away_goals))

    def add_market(
        self,
        probabilities: dict[str, Any],
        over: float | None,
        home_goals: int,
        away_goals: int,
    ) -> None:
        normalized = _safe_probabilities(probabilities)
        if normalized is None:
            return
        scores = score_probabilities(normalized, _actual(home_goals, away_goals))
        self.brier.append(scores["brier"])
        self.log_loss.append(scores["log_loss"])
        self.rps.append(scores["rps"])
        self.actual_goals.append(float(home_goals + away_goals))
        if over is None:
            return
        try:
            probability = float(over)
        except (TypeError, ValueError):
            return
        if not math.isfinite(probability) or probability <= 0.0 or probability >= 1.0:
            return
        happened = 1.0 if home_goals + away_goals >= 3 else 0.0
        self.ou.append((probability - happened) ** 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "n": len(self.brier),
            "brier": _mean(self.brier),
            "log_loss": _mean(self.log_loss),
            "rps": _mean(self.rps),
            "scoreline_log_loss": _mean(self.score_ll),
            "top1": _mean(self.top1),
            "top3": _mean(self.top3),
            "ou25_brier": _mean(self.ou),
            "ou25_n": len(self.ou),
            "mean_predicted_goals": _mean(self.pred_goals),
            "mean_actual_goals": _mean(self.actual_goals),
            "scoreline_n": len(self.score_ll),
        }


class _Tables:
    def __init__(self) -> None:
        self.pooled: dict[str, _Bucket] = {}
        self.by_league: dict[str, dict[str, _Bucket]] = {}

    def add_model(
        self,
        league: str,
        variant: str,
        probabilities: dict[str, Any],
        matrix: dict[tuple[int, int], float],
        home_goals: int,
        away_goals: int,
    ) -> None:
        self._bucket(league, variant).add_model(probabilities, matrix, home_goals, away_goals)
        self._pool(variant).add_model(probabilities, matrix, home_goals, away_goals)

    def add_market(
        self,
        league: str,
        variant: str,
        probabilities: dict[str, Any],
        over: float | None,
        home_goals: int,
        away_goals: int,
    ) -> None:
        self._bucket(league, variant).add_market(probabilities, over, home_goals, away_goals)
        self._pool(variant).add_market(probabilities, over, home_goals, away_goals)

    def _bucket(self, league: str, variant: str) -> _Bucket:
        league_table = self.by_league.setdefault(league, {})
        bucket = league_table.get(variant)
        if bucket is None:
            bucket = _Bucket()
            league_table[variant] = bucket
        return bucket

    def _pool(self, variant: str) -> _Bucket:
        bucket = self.pooled.get(variant)
        if bucket is None:
            bucket = _Bucket()
            self.pooled[variant] = bucket
        return bucket


def _weights_for(selected: tuple[float, float], score_grid: bool) -> tuple[tuple[float, float], ...]:
    if score_grid:
        return FORM_GRID
    if selected == (0.0, 0.0):
        return ((0.0, 0.0),)
    return ((0.0, 0.0), selected)


def _record_v098(
    tables: _Tables,
    league: str,
    result: dict[str, Any],
    home_goals: int,
    away_goals: int,
    variant: str,
) -> None:
    matrix = matrix_from_labels(result["intermediate"]["matrix"])
    tables.add_model(league, variant, result["outcomes"], matrix, home_goals, away_goals)


def _prepare_validation_item(
    row: dict[str, Any],
    league: str,
    params: dict[str, Any],
    form_index: Any,
    elo_by_id: dict[int, tuple[float | None, float | None]],
    baseline: GoalBaseline | None,
) -> dict[str, Any] | None:
    market = de_vig(row.get("closing_odds"))
    if market is None:
        return None
    rates = match_rates(params, league, str(row.get("home") or ""), str(row.get("away") or ""))
    if rates is None:
        return None
    played = _day(row.get("date"))
    if played is None:
        return None
    before = played.isoformat()
    home_name = str(row.get("home") or "")
    away_name = str(row.get("away") or "")
    home_goals = int(row["home_goals"])
    away_goals = int(row["away_goals"])
    elo_home, elo_away = elo_by_id.get(id(row), (None, None))
    return {
        "actual": _actual(home_goals, away_goals),
        "context": league,
        "market": market,
        "totals": closing_totals(row),
        "elo_home": elo_home,
        "elo_away": elo_away,
        "home_rates": form_index.rates(home_name, before, at_home=True),
        "away_rates": form_index.rates(away_name, before, at_home=False),
        "baseline": baseline,
        "dc_rates": rates,
        "lam_market": estimate_lambda(market),
        "lam_no_odds": no_odds_lambdas(baseline),
    }


def walk_forward_form_study(
    rows: Sequence[dict[str, Any]],
    *,
    step_days: int = 120,
    min_train: int = 200,
    val_days: int = 90,
    xi: float | None = None,
    select_xi: bool = True,
    max_iter: int = 18,
    v098_settings: dict[str, Any] | None = None,
    score_grid: bool = True,
    select_weights: bool = True,
    fixed_weight: tuple[float, float] = (0.4, 1.0),
    progress: bool = False,
    keep_predictions: bool = False,
) -> dict[str, Any]:
    """Score paired matches from fits and form weights that stop before the window."""
    if step_days < 1:
        raise ValueError("step_days must be positive")
    if min_train < 10:
        raise ValueError("min_train must be at least 10")
    settings = v098_settings if v098_settings is not None else load_settings(str(BASE_DIR / V098_SETTINGS))
    market_settings = dict(settings)
    plain_settings = no_odds_settings(settings)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        league = str(row.get("league") or "").strip()
        if league and _day(row.get("date")) is not None:
            grouped.setdefault(league, []).append(row)

    tables = _Tables()
    choices: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    predictions: list[dict[str, Any]] = []
    for league in sorted(grouped):
        ordered = sorted(
            grouped[league],
            key=lambda item: (str(item.get("date")), str(item.get("home")), str(item.get("away"))),
        )
        if len(ordered) <= min_train:
            continue
        form_index = build_form_index(ordered)
        elo_rows = prematch_elo(ordered)
        elo_by_id = {id(item[0]): (item[1], item[2]) for item in elo_rows}
        origin = _day(ordered[min_train].get("date"))
        last = _day(ordered[-1].get("date"))
        if origin is None or last is None:
            continue
        market_weight = 0.5
        form_weights = {
            "v098_no_odds": (0.0, 0.0),
            "v098_market": (0.0, 0.0),
            "dc": (0.0, 0.0),
        }
        if not select_weights:
            form_weights = {name: fixed_weight for name in form_weights}
        previous_fit: dict[str, Any] | None = None
        window_start = origin
        while window_start <= last:
            window_end = window_start + timedelta(days=step_days)
            train = [row for row in ordered if (_day(row.get("date")) or date.min) < window_start]
            test = [
                row
                for row in ordered
                if window_start <= (_day(row.get("date")) or date.min) < window_end
            ]
            train_days = [day for row in train if (day := _day(row.get("date"))) is not None]
            if len(train) < min_train or not test or not train_days:
                window_start = window_end
                continue
            train_end = max(train_days)
            val_cut = window_start - timedelta(days=val_days)
            weight_train = [row for row in train if (_day(row.get("date")) or date.min) < val_cut]
            validation = [row for row in train if val_cut <= (_day(row.get("date")) or date.min)]
            if select_weights and len(weight_train) >= max(40, min_train // 2) and len(validation) >= 15:
                weight_fit = fit_league(
                    weight_train,
                    xi=xi,
                    select_xi=select_xi,
                    xi_grid=XI_GRID,
                    init=previous_fit,
                    max_iter=max_iter,
                )
                weight_params = {"leagues": {league: weight_fit}}
                market_weight = _choose_market_weight(weight_params, validation, (0.0, 0.25, 0.5, 0.75, 1.0))
                if len(validation) >= 30:
                    baseline = league_goal_baseline(weight_train)
                    prepared = [
                        item
                        for row in validation
                        if (
                            item := _prepare_validation_item(
                                row, league, weight_params, form_index, elo_by_id, baseline
                            )
                        )
                        is not None
                    ]
                    for regime, regime_settings in (
                        ("v098_no_odds", plain_settings),
                        ("v098_market", market_settings),
                        ("dc", market_settings),
                    ):
                        chosen = choose_form_weight(prepared, regime, regime_settings)
                        form_weights[regime] = (float(chosen["goals_weight"]), float(chosen["venue_weight"]))
                        choices.append(
                            {
                                "league": league,
                                "regime": regime,
                                "window_start": window_start.isoformat(),
                                "train_end": train_end.isoformat(),
                                "val_cut": val_cut.isoformat(),
                                "goals_weight": chosen["goals_weight"],
                                "venue_weight": chosen["venue_weight"],
                                "validation_n": chosen["validation_n"],
                                "validation_log_loss": chosen["validation_log_loss"],
                            }
                        )
            fitted = fit_league(
                train,
                xi=xi,
                select_xi=select_xi,
                xi_grid=XI_GRID,
                init=previous_fit,
                max_iter=max_iter,
            )
            previous_fit = fitted
            params = {"leagues": {league: fitted}}
            test_baseline = league_goal_baseline(train)
            if progress or os.environ.get("FOOTBALL_WALKFORWARD_PROGRESS"):
                print(
                    f"no-odds-form {league} {window_start.isoformat()} "
                    f"n_train={len(train)} n_test={len(test)} "
                    f"form_no_odds={form_weights['v098_no_odds']} "
                    f"form_market={form_weights['v098_market']}",
                    flush=True,
                )
            no_odds_points = _weights_for(form_weights["v098_no_odds"], score_grid)
            market_points = _weights_for(form_weights["v098_market"], score_grid)
            dc_points = _weights_for(form_weights["dc"], score_grid)
            for row in test:
                played = _day(row.get("date"))
                if played is None or played <= train_end:
                    continue
                market = de_vig(row.get("closing_odds"))
                if market is None:
                    continue
                rates = match_rates(params, league, str(row.get("home") or ""), str(row.get("away") or ""))
                if rates is None:
                    continue
                home_goals = int(row["home_goals"])
                away_goals = int(row["away_goals"])
                before = played.isoformat()
                home_rates = form_index.rates(str(row.get("home") or ""), before, at_home=True)
                away_rates = form_index.rates(str(row.get("away") or ""), before, at_home=False)
                elo_home, elo_away = elo_by_id.get(id(row), (None, None))
                totals = closing_totals(row)
                over = market_over_probability(row)
                tables.add_market(league, "market", market, over, home_goals, away_goals)

                lam_market = estimate_lambda(market)
                lam_plain = no_odds_lambdas(test_baseline)
                stored: dict[str, Any] = {}
                for goals_weight, venue_weight in market_points:
                    result = forecast_v098(
                        lam_market[0],
                        lam_market[1],
                        context=league,
                        settings=market_settings,
                        market=market,
                        totals=totals,
                        elo_home=elo_home,
                        elo_away=elo_away,
                        home_rates=home_rates,
                        away_rates=away_rates,
                        baseline=test_baseline,
                        goals_weight=goals_weight,
                        venue_weight=venue_weight,
                    )
                    if score_grid:
                        grid_name = f"grid:v098_market:{goals_weight:.1f}:{venue_weight:.1f}"
                        _record_v098(tables, league, result, home_goals, away_goals, grid_name)
                    if (goals_weight, venue_weight) == (0.0, 0.0):
                        _record_v098(tables, league, result, home_goals, away_goals, "v098_market")
                        stored["v098_market"] = result["outcomes"]
                    if (goals_weight, venue_weight) == form_weights["v098_market"]:
                        _record_v098(tables, league, result, home_goals, away_goals, "v098_market_form")
                        stored["v098_market_form"] = result["outcomes"]
                for goals_weight, venue_weight in no_odds_points:
                    result = forecast_v098(
                        lam_plain[0],
                        lam_plain[1],
                        context=league,
                        settings=plain_settings,
                        market=market,
                        totals=totals,
                        elo_home=elo_home,
                        elo_away=elo_away,
                        home_rates=home_rates,
                        away_rates=away_rates,
                        baseline=test_baseline,
                        goals_weight=goals_weight,
                        venue_weight=venue_weight,
                    )
                    if score_grid:
                        grid_name = f"grid:v098_no_odds:{goals_weight:.1f}:{venue_weight:.1f}"
                        _record_v098(tables, league, result, home_goals, away_goals, grid_name)
                    if (goals_weight, venue_weight) == (0.0, 0.0):
                        _record_v098(tables, league, result, home_goals, away_goals, "v098_no_odds")
                        stored["v098_no_odds"] = result["outcomes"]
                    if (goals_weight, venue_weight) == form_weights["v098_no_odds"]:
                        _record_v098(tables, league, result, home_goals, away_goals, "v098_no_odds_form")
                        stored["v098_no_odds_form"] = result["outcomes"]

                lam, mu, rho = rates
                for goals_weight, venue_weight in dc_points:
                    matrix, probabilities = forecast_dc(
                        lam,
                        mu,
                        rho,
                        home_rates,
                        away_rates,
                        test_baseline,
                        goals_weight,
                        venue_weight,
                    )
                    if score_grid:
                        grid_name = f"grid:dc:{goals_weight:.1f}:{venue_weight:.1f}"
                        tables.add_model(league, grid_name, probabilities, matrix, home_goals, away_goals)
                    if (goals_weight, venue_weight) == (0.0, 0.0):
                        tables.add_model(league, "dc", probabilities, matrix, home_goals, away_goals)
                        stored["dc"] = {key: round(probabilities[key], 6) for key in _OUTCOMES}
                    if (goals_weight, venue_weight) == form_weights["dc"]:
                        tables.add_model(league, "dc_form", probabilities, matrix, home_goals, away_goals)
                        stored["dc_form"] = {key: round(probabilities[key], 6) for key in _OUTCOMES}
                if keep_predictions:
                    predictions.append(
                        {
                            "date": before,
                            "league": league,
                            "home": row.get("home"),
                            "away": row.get("away"),
                            "train_end": train_end.isoformat(),
                            "outcomes": stored,
                        }
                    )
                blend_matrix = score_matrix(
                    market_weight * lam_market[0] + (1.0 - market_weight) * lam,
                    market_weight * lam_market[1] + (1.0 - market_weight) * mu,
                    rho,
                )
                tables.add_model(
                    league,
                    "dc_market_lambda_blend",
                    outcomes_from_matrix(blend_matrix),
                    blend_matrix,
                    home_goals,
                    away_goals,
                )
            windows.append(
                {
                    "league": league,
                    "train_end": train_end.isoformat(),
                    "window_start": window_start.isoformat(),
                    "window_end": window_end.isoformat(),
                    "n_train": len(train),
                    "n_test": len(test),
                    "market_weight": market_weight,
                    "form_weights": {
                        name: {"goals_weight": pair[0], "venue_weight": pair[1]}
                        for name, pair in form_weights.items()
                    },
                }
            )
            window_start = window_end

    pooled = {name: tables.pooled[name].as_dict() for name in PRIMARY_VARIANTS if name in tables.pooled}
    by_league: dict[str, dict[str, Any]] = {}
    for league in sorted(tables.by_league):
        by_league[league] = {
            name: tables.by_league[league][name].as_dict()
            for name in PRIMARY_VARIANTS
            if name in tables.by_league[league]
        }
    grid: dict[str, Any] = {}
    for name, bucket in sorted(tables.pooled.items()):
        if name.startswith("grid:"):
            grid[name] = bucket.as_dict()
    best_form = _best_form(pooled)
    return {
        "report_date": REPORT_DATE,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_version": "research-no-odds-form",
        "baseline_model_version": str(settings.get("version") or "0.9.8"),
        "production_settings": str(V098_SETTINGS),
        "production_release": RELEASE_VERSION,
        "no_lookahead": True,
        "step_days": step_days,
        "min_train": min_train,
        "val_days": val_days,
        "score_grid": score_grid,
        "select_weights": select_weights,
        "form_grid": [{"goals_weight": goals, "venue_weight": venue} for goals, venue in FORM_GRID],
        "form_window": 5,
        "form_min_matches": 3,
        "paired_definition": (
            "A match is scored only when the de-vigged closing 1X2 exists and both clubs "
            "were in the Dixon-Coles fit of matches dated before the window. "
            "The same rows are used for every variant."
        ),
        "methodology": _methodology(),
        "best_form_variant": best_form,
        "metrics": {"pooled": pooled, "by_league": by_league, "grid": grid},
        "weight_choices": choices,
        "weight_summary": _weight_summary(choices),
        "windows": windows,
        "production_fingerprint": production_fingerprint(),
        "predictions": predictions if keep_predictions else [],
    }


def _metric(pooled: dict[str, Any], name: str, key: str) -> float | None:
    item = pooled.get(name)
    if not isinstance(item, dict):
        return None
    value = item.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _signed(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.6f}"


def _is_strictly_lowest(pooled: dict[str, Any], name: str, key: str, names: Sequence[str]) -> bool:
    """True when ``name`` has a finite score and every other scored row is higher."""
    value = _metric(pooled, name, key)
    if value is None:
        return False
    seen = False
    for other in names:
        if other == name:
            continue
        other_value = _metric(pooled, other, key)
        if other_value is None:
            continue
        seen = True
        if other_value <= value + 1.0e-12:
            return False
    return seen


def _findings(report: dict[str, Any]) -> list[str]:
    """Short read of the tables. Every comparison is taken from those tables."""
    pooled = (report.get("metrics") or {}).get("pooled") or {}
    by_league = (report.get("metrics") or {}).get("by_league") or {}
    notes: list[str] = []
    n = _metric(pooled, "v098_market", "n")
    if n is None:
        return ["No paired matches were scored."]
    scored = [name for name in PRIMARY_VARIANTS if _metric(pooled, name, "brier") is not None]
    market_scores = (
        _fmt(_metric(pooled, "market", "brier")),
        _fmt(_metric(pooled, "market", "log_loss")),
        _fmt(_metric(pooled, "market", "rps")),
    )
    if all(_is_strictly_lowest(pooled, "market", key, scored) for key in ("brier", "log_loss", "rps")):
        market_rank = (
            "De-vigged closing 1X2 is the lowest Brier, log-loss, and RPS "
            f"({market_scores[0]}, {market_scores[1]}, {market_scores[2]})."
        )
    else:
        market_rank = (
            "De-vigged closing 1X2 scores "
            f"{market_scores[0]}, {market_scores[1]}, {market_scores[2]}. "
            "It is not the lowest row on every 1X2 score."
        )
    notes.append(f"Paired sample n={int(n)}. {market_rank}")
    gaps = []
    for league, block in by_league.items():
        if not isinstance(block, dict):
            continue
        gap = _delta(block.get("v098_no_odds"), block.get("v098_market"), "log_loss")
        if gap is not None:
            gaps.append((gap, str(league)))
    if gaps:
        gaps.sort()
        worse = [league for gap, league in gaps if gap > 1.0e-12]
        better = [league for gap, league in gaps if gap < -1.0e-12]
        largest = gaps[-1]
        smallest = gaps[0]
        if len(worse) == len(gaps):
            league_sentence = "Market-off v0.9.8 is worse than market-blended v0.9.8 on 1X2 log-loss in every league."
        elif len(better) == len(gaps):
            league_sentence = "Market-off v0.9.8 is better than market-blended v0.9.8 on 1X2 log-loss in every league."
        else:
            league_sentence = (
                "Market-off v0.9.8 is worse on 1X2 log-loss in "
                f"{', '.join(worse) or 'no league'} and better in {', '.join(better) or 'no league'}."
            )
        notes.append(
            f"{league_sentence} "
            f"The largest gap is {largest[1]} ({_signed(largest[0])}). "
            f"The smallest is {smallest[1]} ({_signed(smallest[0])})."
        )
    no_odds_lift = _delta(pooled.get("v098_no_odds_form"), pooled.get("v098_no_odds"), "log_loss")
    no_odds_brier = _delta(pooled.get("v098_no_odds_form"), pooled.get("v098_no_odds"), "brier")
    market_lift = _delta(pooled.get("v098_market_form"), pooled.get("v098_market"), "log_loss")
    market_brier = _delta(pooled.get("v098_market_form"), pooled.get("v098_market"), "brier")
    market_score = _delta(pooled.get("v098_market_form"), pooled.get("v098_market"), "scoreline_log_loss")
    dc_lift = _delta(pooled.get("dc_form"), pooled.get("dc"), "log_loss")
    notes.append(
        "Validation-selected last-5 goal form changes 1X2 log-loss by "
        f"{_signed(no_odds_lift)} on market-off v0.9.8 (Brier {_signed(no_odds_brier)}) and by "
        f"{_signed(market_lift)} on market-blended v0.9.8 (Brier {_signed(market_brier)}). "
        f"The market-blend scoreline log-loss changes by {_signed(market_score)}. "
        f"Dixon-Coles log-loss changes by {_signed(dc_lift)}."
    )
    no_odds_form_loss = _metric(pooled, "v098_no_odds_form", "log_loss")
    market_loss = _metric(pooled, "v098_market", "log_loss")
    if no_odds_lift is not None and market_lift is not None:
        if abs(abs(no_odds_lift) - abs(market_lift)) <= 1.0e-12:
            size_sentence = "The market-off and market-blend log-loss changes are about the same size."
        elif abs(no_odds_lift) > abs(market_lift):
            size_sentence = "The absolute market-off log-loss change is larger than the market-blend change."
        else:
            size_sentence = "The absolute market-blend log-loss change is larger than the market-off change."
        if no_odds_lift < -1.0e-12 and abs(market_lift) + 1.0e-12 < abs(no_odds_lift) / 3.0:
            size_sentence += " Most of that recent-goal signal is already in the closing prices."
        notes.append(size_sentence)
    best_name = report.get("best_form_variant")
    if (
        best_name
        and no_odds_form_loss is not None
        and market_loss is not None
        and no_odds_form_loss > market_loss + 1.0e-12
    ):
        notes.append(
            f"The lowest-loss validation-selected form row is {best_name}. "
            "Market-off form log-loss is still above market-blended v0.9.8."
        )
    elif best_name:
        notes.append(f"The lowest-loss validation-selected form row is {best_name}.")
    grid = (report.get("metrics") or {}).get("grid") or {}
    for prefix, label in (("grid:v098_no_odds:", "market-off"), ("grid:v098_market:", "market-blend")):
        ranked = []
        for name, item in grid.items():
            if not str(name).startswith(prefix) or not isinstance(item, dict):
                continue
            loss = item.get("log_loss")
            if isinstance(loss, (int, float)):
                ranked.append((float(loss), str(name)))
        if ranked:
            ranked.sort()
            notes.append(
                f"On the fixed grid, the lowest {label} 1X2 log-loss is {ranked[0][1]} "
                f"({ranked[0][0]:.6f}). That point is a sensitivity check, not the selected result."
            )
    forward = report.get("forward_jingcai")
    if isinstance(forward, dict):
        forward_metrics = forward.get("metrics") or {}
        forward_no = _delta(forward_metrics.get("v098_no_odds_form"), forward_metrics.get("v098_no_odds"), "log_loss")
        forward_market = _delta(forward_metrics.get("v098_market_form"), forward_metrics.get("v098_market"), "log_loss")
        notes.append(
            f"The settled forward sample has n={forward.get('n')}. Form weights were not fit on it. "
            f"On that slice, market-off log-loss changes by {_signed(forward_no)} and market-blend log-loss changes by {_signed(forward_market)}. "
            "This sample was not used to choose weights or the production default."
        )
    summary = report.get("weight_summary") or {}
    no_odds_sel = summary.get("v098_no_odds") or {}
    if no_odds_sel.get("windows"):
        notes.append(
            f"Goal-form weight was re-selected on {no_odds_sel.get('windows')} windows. "
            f"Market-off left the goals weight at 0 on {no_odds_sel.get('zero_goals_weight')} of them."
        )
    pred = _metric(pooled, "v098_market", "mean_predicted_goals")
    actual = _metric(pooled, "v098_market", "mean_actual_goals")
    if pred is not None and actual is not None:
        notes.append(
            f"Market-blended v0.9.8 mean predicted goals are {pred:.3f} against mean actual goals {actual:.3f}."
        )
    notes.append("Production settings stay on v0.9.8. These are research probabilities.")
    return notes


def _methodology() -> list[str]:
    return [
        "Eight leagues only: PL, ELC, PD, SA, BL1, FL1, DED, PPL.",
        "Each window is fit only on matches dated before the window. Form weights are chosen on a trailing validation slice that also ends before the window.",
        "v0.9.8 with market inputs off uses league-average home and away goals from that past slice as lambdas. It does not read the closing 1X2 or the closing over/under 2.5 prices. Elo still uses earlier results.",
        "v0.9.8 with market blend is the stacked v0.9.8 path: market-implied lambdas, 1X2 blend, and over/under 2.5 reweight. It does not apply the W/D/L lambda multiplier. That matches the 2026-12-07 walk-forward replay.",
        "Goal form adjusts lambdas from the previous five matches, strictly before the match date. The same calendar day is excluded. Venue form uses the home club's previous home matches and the away club's previous away matches.",
        "The goals weight and the venue weight are a seven-point grid. The validation objective is 1X2 log-loss. A tie keeps the smaller weight, so no adjustment wins a tie.",
        "The fixed grid is also scored on the test windows as a sensitivity check. It is not used to crown a variant. The validation-selected row is the form result.",
        "The de-vigged market has 1X2 and, when both prices exist, over/under 2.5. It has no scoreline distribution in these files, so its scoreline cells are empty.",
        "These are research probabilities.",
    ]


def _best_form(pooled: dict[str, dict[str, Any]]) -> str | None:
    """Lowest pooled 1X2 log-loss among the three validation-selected form rows."""
    best_name = None
    best_loss = float("inf")
    best_brier = float("inf")
    for name in FORM_VARIANTS:
        item = pooled.get(name) or {}
        loss = item.get("log_loss")
        brier = item.get("brier")
        if not isinstance(loss, (int, float)) or not isinstance(brier, (int, float)):
            continue
        if loss < best_loss - 1.0e-12 or (
            abs(loss - best_loss) <= 1.0e-12 and float(brier) < best_brier
        ):
            best_loss = float(loss)
            best_brier = float(brier)
            best_name = name
    return best_name


def _weight_summary(choices: Sequence[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for regime in ("v098_no_odds", "v098_market", "dc"):
        rows = [item for item in choices if item.get("regime") == regime]
        if not rows:
            summary[regime] = {"windows": 0, "zero_goals_weight": 0, "mean_goals_weight": None, "mean_venue_weight": None}
            continue
        zeros = sum(1 for item in rows if float(item.get("goals_weight") or 0) == 0.0)
        summary[regime] = {
            "windows": len(rows),
            "zero_goals_weight": zeros,
            "mean_goals_weight": _mean([float(item["goals_weight"]) for item in rows]),
            "mean_venue_weight": _mean([float(item["venue_weight"]) for item in rows]),
        }
    return summary


def production_fingerprint() -> dict[str, Any]:
    """Read the shipped default. This study does not write it."""
    import json

    payload = json.loads(PRODUCTION_SETTINGS_PATH.read_text(encoding="utf-8"))
    config_text = (BASE_DIR / "config" / "config.yaml").read_text(encoding="utf-8")
    return {
        "release": RELEASE_VERSION,
        "settings_version": payload.get("version"),
        "market_blend_weight": payload.get("market_blend_weight"),
        "totals_blend_weight": payload.get("totals_blend_weight"),
        "ignore_market_inputs_in_file": "ignore_market_inputs" in payload,
        "goal_form_keys_in_file": any("goal" in str(key) and "form" in str(key) for key in payload),
        "config_points_at_v098": 'settings_file: "configs/MODEL_settings_v0.9.8.json"' in config_text,
    }


def _delta(left: dict[str, Any] | None, right: dict[str, Any] | None, key: str) -> float | None:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return None
    a = left.get(key)
    b = right.get(key)
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return None
    return round(float(a) - float(b), 6)


def render_markdown(report: dict[str, Any]) -> str:
    """Markdown tables for the study. Research probabilities only."""
    pooled = (report.get("metrics") or {}).get("pooled") or {}
    by_league = (report.get("metrics") or {}).get("by_league") or {}
    best = report.get("best_form_variant")
    lines = [
        f"# No-odds and goal-form walk-forward {report.get('report_date')}",
        "",
        f"Generated at: {report.get('generated_at')}",
        f"Baseline model: v{report.get('baseline_model_version')}",
        f"Production settings: {report.get('production_settings')}",
        f"Production release: {report.get('production_release')}",
        "",
        "Research probabilities from an offline walk-forward. The production default is unchanged.",
        "",
    ]
    history = report.get("history") or {}
    if history:
        lines.append(
            f"History matches: {history.get('n_matches')}. Seasons: {', '.join(str(item) for item in history.get('seasons') or [])}. "
            f"Download errors: {history.get('download_errors')}."
        )
        lines.append("")
    lines.extend(["## Findings", ""])
    for note in _findings(report):
        lines.append(f"- {note}")
    lines.extend(["", "## Method", ""])
    for note in report.get("methodology") or []:
        lines.append(f"- {note}")
    lines.extend(["", "## Pooled paired sample", ""])
    lines.extend(_variant_table(pooled, PRIMARY_VARIANTS))
    lines.extend(["", "## Where market-off v0.9.8 loses the most", ""])
    lines.append(
        "Delta is market-off v0.9.8 minus market-blended v0.9.8. A positive log-loss delta means the market-off model is worse."
    )
    lines.append("")
    lines.extend(_degradation_table(by_league))
    lines.extend(["", "## Per league: market-off, market-blended, and the validation-selected form row", ""])
    lines.append(
        f"The form column is `{best}` everywhere. It is the validation-selected form variant with the lowest pooled 1X2 log-loss, not a league-by-league search."
        if best
        else "No form variant was scored."
    )
    lines.append("")
    lines.extend(_highlight_table(by_league, best))
    lines.extend(["", "## Form lift by league", ""])
    lines.append("Delta is the form row minus its own baseline. Negative log-loss means the form adjustment improved that league.")
    lines.append("")
    lines.extend(_lift_table(by_league))
    lines.extend(["", "## Validation weight summary", ""])
    lines.extend(_weight_table(report.get("weight_summary") or {}))
    grid = (report.get("metrics") or {}).get("grid") or {}
    if grid:
        lines.extend(["", "## Fixed-weight sensitivity on the test windows", ""])
        lines.append("Every grid point below is out of sample. The study does not choose the form result from this table.")
        lines.append("")
        lines.extend(_grid_table(grid))
    forward = report.get("forward_jingcai")
    if isinstance(forward, dict):
        lines.extend(["", "## Settled forward sample", ""])
        lines.append(
            f"Settled stored reports scored with weights chosen before each match's window. n={forward.get('n')}."
        )
        note = forward.get("note")
        if note:
            lines.append(str(note))
        lines.append("")
        lines.extend(_variant_table(forward.get("metrics") or {}, PRIMARY_VARIANTS))
    fingerprint = report.get("production_fingerprint") or {}
    lines.extend(["", "## Production default", ""])
    lines.append(
        f"Release {fingerprint.get('release')}, settings version {fingerprint.get('settings_version')}, "
        f"market blend {fingerprint.get('market_blend_weight')}, totals blend {fingerprint.get('totals_blend_weight')}, "
        f"config points at v0.9.8: {fingerprint.get('config_points_at_v098')}."
    )
    lines.append("")
    return "\n".join(lines)


def _variant_table(pooled: dict[str, Any], names: Sequence[str]) -> list[str]:
    lines = [
        "| Variant | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | top-1 | top-3 | O/U 2.5 Brier | O/U n | mean predicted goals | mean actual goals |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in names:
        item = pooled.get(name)
        if not isinstance(item, dict):
            continue
        lines.append(
            "| {label} | {n} | {brier} | {log_loss} | {rps} | {score} | {top1} | {top3} | {ou} | {ou_n} | {pred} | {actual} |".format(
                label=VARIANT_LABELS.get(name, name),
                n=item.get("n"),
                brier=_fmt(item.get("brier")),
                log_loss=_fmt(item.get("log_loss")),
                rps=_fmt(item.get("rps")),
                score=_fmt(item.get("scoreline_log_loss")),
                top1=_fmt(item.get("top1")),
                top3=_fmt(item.get("top3")),
                ou=_fmt(item.get("ou25_brier")),
                ou_n=item.get("ou25_n"),
                pred=_fmt(item.get("mean_predicted_goals")),
                actual=_fmt(item.get("mean_actual_goals")),
            )
        )
    return lines


def _degradation_table(by_league: dict[str, Any]) -> list[str]:
    rows = []
    for league in sorted(by_league):
        block = by_league[league]
        if not isinstance(block, dict):
            continue
        no_odds = block.get("v098_no_odds")
        market = block.get("v098_market")
        if not isinstance(no_odds, dict) or not isinstance(market, dict):
            continue
        delta = _delta(no_odds, market, "log_loss")
        rows.append((delta if delta is not None else -999.0, league, no_odds, market))
    rows.sort(key=lambda item: (-item[0], item[1]))
    lines = [
        "| League | n | market-off log-loss | market-blend log-loss | log-loss delta | Brier delta | RPS delta |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for _loss, league, no_odds, market in rows:
        lines.append(
            "| {league} | {n} | {left} | {right} | {delta} | {brier} | {rps} |".format(
                league=league,
                n=no_odds.get("n"),
                left=_fmt(no_odds.get("log_loss")),
                right=_fmt(market.get("log_loss")),
                delta=_fmt(_delta(no_odds, market, "log_loss")),
                brier=_fmt(_delta(no_odds, market, "brier")),
                rps=_fmt(_delta(no_odds, market, "rps")),
            )
        )
    return lines


def _highlight_table(by_league: dict[str, Any], best: str | None) -> list[str]:
    lines = [
        "| League | variant | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | top-1 | top-3 | O/U 2.5 Brier | mean predicted goals | mean actual goals |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    names = ["v098_no_odds", "v098_market"]
    if best:
        names.append(best)
    for league in sorted(by_league):
        block = by_league.get(league)
        if not isinstance(block, dict):
            continue
        for name in names:
            item = block.get(name)
            if not isinstance(item, dict):
                continue
            lines.append(
                "| {league} | {label} | {n} | {brier} | {log_loss} | {rps} | {score} | {top1} | {top3} | {ou} | {pred} | {actual} |".format(
                    league=league,
                    label=VARIANT_LABELS.get(name, name),
                    n=item.get("n"),
                    brier=_fmt(item.get("brier")),
                    log_loss=_fmt(item.get("log_loss")),
                    rps=_fmt(item.get("rps")),
                    score=_fmt(item.get("scoreline_log_loss")),
                    top1=_fmt(item.get("top1")),
                    top3=_fmt(item.get("top3")),
                    ou=_fmt(item.get("ou25_brier")),
                    pred=_fmt(item.get("mean_predicted_goals")),
                    actual=_fmt(item.get("mean_actual_goals")),
                )
            )
    return lines


def _lift_table(by_league: dict[str, Any]) -> list[str]:
    lines = [
        "| League | no-odds log-loss delta | no-odds Brier delta | market log-loss delta | market Brier delta | Dixon-Coles log-loss delta | Dixon-Coles Brier delta |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for league in sorted(by_league):
        block = by_league.get(league)
        if not isinstance(block, dict):
            continue
        lines.append(
            "| {league} | {a} | {b} | {c} | {d} | {e} | {f} |".format(
                league=league,
                a=_fmt(_delta(block.get("v098_no_odds_form"), block.get("v098_no_odds"), "log_loss")),
                b=_fmt(_delta(block.get("v098_no_odds_form"), block.get("v098_no_odds"), "brier")),
                c=_fmt(_delta(block.get("v098_market_form"), block.get("v098_market"), "log_loss")),
                d=_fmt(_delta(block.get("v098_market_form"), block.get("v098_market"), "brier")),
                e=_fmt(_delta(block.get("dc_form"), block.get("dc"), "log_loss")),
                f=_fmt(_delta(block.get("dc_form"), block.get("dc"), "brier")),
            )
        )
    return lines


def _weight_table(summary: dict[str, Any]) -> list[str]:
    lines = [
        "| Regime | selections | selections with goals weight 0 | mean goals weight | mean venue weight |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for regime in ("v098_no_odds", "v098_market", "dc"):
        item = summary.get(regime) or {}
        lines.append(
            "| {regime} | {windows} | {zeros} | {goals} | {venue} |".format(
                regime=regime,
                windows=item.get("windows", 0),
                zeros=item.get("zero_goals_weight", 0),
                goals=_fmt(item.get("mean_goals_weight")),
                venue=_fmt(item.get("mean_venue_weight")),
            )
        )
    return lines


def _grid_table(grid: dict[str, Any]) -> list[str]:
    lines = [
        "| Grid point | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | O/U 2.5 Brier | mean predicted goals |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in sorted(grid):
        item = grid[name]
        if not isinstance(item, dict):
            continue
        lines.append(
            "| {name} | {n} | {brier} | {log_loss} | {rps} | {score} | {ou} | {pred} |".format(
                name=name,
                n=item.get("n"),
                brier=_fmt(item.get("brier")),
                log_loss=_fmt(item.get("log_loss")),
                rps=_fmt(item.get("rps")),
                score=_fmt(item.get("scoreline_log_loss")),
                ou=_fmt(item.get("ou25_brier")),
                pred=_fmt(item.get("mean_predicted_goals")),
            )
        )
    return lines


def _weight_on(choices: Sequence[dict[str, Any]], league: str, regime: str, day: str) -> tuple[float, float]:
    best: dict[str, Any] | None = None
    for item in choices:
        if item.get("league") != league or item.get("regime") != regime:
            continue
        start = str(item.get("window_start") or "")
        if start and start <= day and (best is None or start > str(best.get("window_start") or "")):
            best = item
    if best is None:
        return 0.0, 0.0
    return float(best.get("goals_weight") or 0.0), float(best.get("venue_weight") or 0.0)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def score_joined_forward(
    samples: Sequence[dict[str, Any]],
    history_rows: Sequence[dict[str, Any]],
    choices: Sequence[dict[str, Any]],
    settings: dict[str, Any],
    *,
    fit_dc: bool = True,
) -> dict[str, Any]:
    """Score settled matches with history strictly before each match date.

    Weights come from the latest walk-forward choice whose window starts on
    or before the match. Goal-form weights are not refit here. When
    ``fit_dc`` is set, Dixon-Coles rates for a league are fit only on matches
    dated before that league's earliest settled sample.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in history_rows:
        league = str(row.get("league") or "")
        if league:
            grouped.setdefault(league, []).append(row)
    indexes = {league: build_form_index(rows) for league, rows in grouped.items()}
    dc_params: dict[str, Any] = {"leagues": {}}
    if fit_dc:
        earliest: dict[str, str] = {}
        for sample in samples:
            league = str(sample.get("league") or "")
            day = str(sample.get("date") or "")[:10]
            if league in LEAGUE_CODES and len(day) == 10 and (league not in earliest or day < earliest[league]):
                earliest[league] = day
        for league, day in earliest.items():
            past = [row for row in grouped.get(league, []) if str(row.get("date") or "") < day]
            if len(past) < 80:
                continue
            try:
                dc_params["leagues"][league] = fit_league(past, xi=0.002, select_xi=False, max_iter=15)
            except ValueError:
                continue
    market_settings = dict(settings)
    plain_settings = no_odds_settings(settings)
    tables = _Tables()
    used = 0
    skipped = 0
    for sample in samples:
        league = str(sample.get("league") or "")
        if league not in LEAGUE_CODES:
            skipped += 1
            continue
        played = _day(sample.get("date"))
        home_goals = sample.get("home_goals")
        away_goals = sample.get("away_goals")
        market = sample.get("market")
        if played is None or not isinstance(home_goals, int) or not isinstance(away_goals, int):
            skipped += 1
            continue
        if isinstance(home_goals, bool) or isinstance(away_goals, bool):
            skipped += 1
            continue
        if not isinstance(market, dict):
            skipped += 1
            continue
        before = played.isoformat()
        league_rows = [row for row in grouped.get(league, []) if str(row.get("date") or "") < before]
        baseline = league_goal_baseline(league_rows)
        form_index = indexes.get(league)
        if form_index is None:
            skipped += 1
            continue
        home_rates = form_index.rates(str(sample.get("home") or ""), before, at_home=True, fuzzy=True)
        away_rates = form_index.rates(str(sample.get("away") or ""), before, at_home=False, fuzzy=True)
        if home_rates is None or away_rates is None:
            skipped += 1
            continue
        elo_home = _finite(sample.get("elo_home"))
        elo_away = _finite(sample.get("elo_away"))
        totals = sample.get("totals")
        no_odds_w = _weight_on(choices, league, "v098_no_odds", before)
        market_w = _weight_on(choices, league, "v098_market", before)
        lam_market = estimate_lambda(market)
        lam_plain = no_odds_lambdas(baseline)
        _record_v098(
            tables,
            league,
            forecast_v098(
                lam_market[0],
                lam_market[1],
                context=league,
                settings=market_settings,
                market=market,
                totals=totals if isinstance(totals, dict) else None,
                elo_home=elo_home,
                elo_away=elo_away,
                home_rates=home_rates,
                away_rates=away_rates,
                baseline=baseline,
                goals_weight=0.0,
                venue_weight=0.0,
            ),
            home_goals,
            away_goals,
            "v098_market",
        )
        _record_v098(
            tables,
            league,
            forecast_v098(
                lam_market[0],
                lam_market[1],
                context=league,
                settings=market_settings,
                market=market,
                totals=totals if isinstance(totals, dict) else None,
                elo_home=elo_home,
                elo_away=elo_away,
                home_rates=home_rates,
                away_rates=away_rates,
                baseline=baseline,
                goals_weight=market_w[0],
                venue_weight=market_w[1],
            ),
            home_goals,
            away_goals,
            "v098_market_form",
        )
        _record_v098(
            tables,
            league,
            forecast_v098(
                lam_plain[0],
                lam_plain[1],
                context=league,
                settings=plain_settings,
                market=market,
                totals=totals if isinstance(totals, dict) else None,
                elo_home=elo_home,
                elo_away=elo_away,
                home_rates=home_rates,
                away_rates=away_rates,
                baseline=baseline,
                goals_weight=0.0,
                venue_weight=0.0,
            ),
            home_goals,
            away_goals,
            "v098_no_odds",
        )
        _record_v098(
            tables,
            league,
            forecast_v098(
                lam_plain[0],
                lam_plain[1],
                context=league,
                settings=plain_settings,
                market=market,
                totals=totals if isinstance(totals, dict) else None,
                elo_home=elo_home,
                elo_away=elo_away,
                home_rates=home_rates,
                away_rates=away_rates,
                baseline=baseline,
                goals_weight=no_odds_w[0],
                venue_weight=no_odds_w[1],
            ),
            home_goals,
            away_goals,
            "v098_no_odds_form",
        )
        normalized = _safe_probabilities(market)
        if normalized is not None:
            tables.add_market(league, "market", normalized, None, home_goals, away_goals)
        rates = match_rates(dc_params, league, str(sample.get("home") or ""), str(sample.get("away") or ""))
        if rates is not None:
            dc_weight = _weight_on(choices, league, "dc", before)
            for weight, name in (((0.0, 0.0), "dc"), (dc_weight, "dc_form")):
                matrix, probabilities = forecast_dc(
                    rates[0],
                    rates[1],
                    rates[2],
                    home_rates,
                    away_rates,
                    baseline,
                    weight[0],
                    weight[1],
                )
                tables.add_model(league, name, probabilities, matrix, home_goals, away_goals)
        used += 1
    pooled = {name: tables.pooled[name].as_dict() for name in PRIMARY_VARIANTS if name in tables.pooled}
    return {
        "n": used,
        "skipped": skipped,
        "metrics": pooled,
        "note": (
            "Small settled sample. Weights are the walk-forward choice for the latest window "
            "that starts on or before the match, not a fit on these matches. "
            "Lambdas for the market regime are recomputed from the stored 1X2 probabilities "
            "without the W/D/L multiplier. Market-off lambdas are league means from matches "
            "dated before the match. Dixon-Coles, when present, is fit with xi fixed at 0.002 "
            "on matches dated before that league's earliest settled sample, so the sample "
            "results are not in the fit. The eight-league walk-forward is the selection sample."
        ),
    }


def load_settled_forward(history_rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join stored pre-match reports to final scores. Rerun files are left out."""
    import json

    from src.data.results_collector import find_result, is_final, load_results
    from src.utils.team_names import teams_match

    samples: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    report_dir = BASE_DIR / "data" / "reports"
    for path in sorted(report_dir.glob("report_20*.json")):
        if "rerun" in path.name:
            continue
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        day = str(report.get("date") or path.stem.replace("report_", ""))
        try:
            stored = load_results(day)["matches"]
        except (OSError, ValueError):
            continue
        for item in report.get("predictions") or []:
            if not isinstance(item, dict):
                continue
            league = str(item.get("competition") or "")
            if league not in LEAGUE_CODES:
                continue
            actual = find_result(str(item.get("match") or ""), stored)
            if actual is None or not is_final(actual):
                continue
            home_goals = actual.get("home_goals")
            away_goals = actual.get("away_goals")
            if isinstance(home_goals, bool) or isinstance(away_goals, bool):
                continue
            if not isinstance(home_goals, int) or not isinstance(away_goals, int):
                continue
            market = item.get("market_probs")
            if not isinstance(market, dict):
                continue
            label = str(item.get("match") or "")
            key = (day, label)
            if key in seen:
                continue
            seen.add(key)
            home, _, away = label.partition(" vs ")
            elo = item.get("elo") if isinstance(item.get("elo"), dict) else {}
            totals = item.get("market_totals") if isinstance(item.get("market_totals"), dict) else None
            if totals is None:
                for row in history_rows:
                    if str(row.get("league") or "") != league:
                        continue
                    if not teams_match(home, str(row.get("home") or "")) or not teams_match(away, str(row.get("away") or "")):
                        continue
                    played = _day(row.get("date"))
                    kick = _day(item.get("utcDate") or day)
                    if played is None or kick is None or abs((played - kick).days) > 2:
                        continue
                    totals = closing_totals(row)
                    break
            samples.append(
                {
                    "date": str(item.get("utcDate") or day)[:10],
                    "league": league,
                    "home": home,
                    "away": away,
                    "home_goals": home_goals,
                    "away_goals": away_goals,
                    "market": market,
                    "totals": totals,
                    "elo_home": None if not isinstance(elo, dict) else elo.get("home"),
                    "elo_away": None if not isinstance(elo, dict) else elo.get("away"),
                }
            )
    return samples


def write_study_report(report: dict[str, Any], directory: str = "data/reports", day: str = REPORT_DATE) -> tuple[str, str]:
    folder = BASE_DIR / directory
    folder.mkdir(parents=True, exist_ok=True)
    json_path = folder / f"no_odds_form_{day}.json"
    md_path = folder / f"no_odds_form_{day}.md"
    payload = dict(report)
    if not payload.get("predictions"):
        payload.pop("predictions", None)
    save_json(payload, json_path)
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return str(json_path), str(md_path)


def run_history(
    *,
    seasons: tuple[str, ...] | None = None,
    step_days: int = 120,
    min_train: int = 200,
    score_grid: bool = True,
    progress: bool = True,
) -> dict[str, Any] | None:
    from src.data.public_history import load_historical_matches
    from src.fit_dc import default_seasons

    chosen = seasons if seasons else default_seasons()
    try:
        history = load_historical_matches(leagues=CORE_LEAGUES, seasons=chosen)
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
        return None
    except OSError as exc:
        print(f"football-data.co.uk unreachable: {exc.__class__.__name__}")
        return None
    matches = history.get("matches") or []
    if not matches:
        print("football-data.co.uk returned no matches; study skipped")
        return None
    report = walk_forward_form_study(
        matches,
        step_days=step_days,
        min_train=min_train,
        score_grid=score_grid,
        progress=progress,
    )
    report["history"] = {
        "source": history.get("source"),
        "n_matches": history.get("match_count"),
        "seasons": list(chosen),
        "leagues": list(LEAGUE_CODES),
        "download_errors": len(history.get("errors") or []),
    }
    try:
        samples = load_settled_forward(matches)
        settings = load_settings(str(BASE_DIR / V098_SETTINGS))
        report["forward_jingcai"] = score_joined_forward(samples, matches, report.get("weight_choices") or [], settings)
    except (OSError, ValueError) as exc:
        report["forward_jingcai"] = {"n": 0, "skipped": 0, "metrics": {}, "note": f"Forward sample was not scored: {exc.__class__.__name__}"}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Walk-forward market-off v0.9.8 and pre-match goal form")
    parser.add_argument("--seasons", nargs="*", default=None)
    parser.add_argument("--step-days", type=int, default=120)
    parser.add_argument("--min-train", type=int, default=200)
    parser.add_argument("--skip-grid", action="store_true")
    parser.add_argument("--report-date", default=REPORT_DATE)
    args = parser.parse_args(argv)
    seasons = tuple(args.seasons) if args.seasons else None
    try:
        report = run_history(
            seasons=seasons,
            step_days=args.step_days,
            min_train=args.min_train,
            score_grid=not args.skip_grid,
            progress=True,
        )
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
        return 0
    if report is None:
        return 0
    json_path, md_path = write_study_report(report, day=str(args.report_date))
    print(f"wrote {json_path}")
    print(f"wrote {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
