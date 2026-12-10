#!/usr/bin/env python3
"""Walk-forward 1X2 scores for Dixon-Coles, the closing market, a lambda blend, and v0.9.8.

Each window is fit only on matches dated before the window. The blend weight
for a window is chosen on a validation slice that also ends before the window.
Nothing in a scored match, including its result, is used to fit that match.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence

from src.backtest.metrics import aggregate_scores, unit_probabilities
from src.backtest.scoreline import (
    ScorelineBatch,
    choose_lambda_scale,
    empirical_forecast,
    format_scoreline_table,
    market_over_probability,
    matrix_from_labels,
)
from src.backtest.settle import score_probabilities
from src.config import BASE_DIR
from src.data.public_history import de_vig, prematch_elo
from src.data.public_http import PublicSourceError
from src.model.dixon_coles import XI_GRID, fit_league, match_rates
from src.pipeline import estimate_lambda
from src.predict import (
    calibrate_lambdas_to_over,
    load_settings,
    outcomes_from_matrix,
    predict,
    reconcile_matrix_to_outcomes,
    score_matrix,
)
from src.utils import save_json

SCORELINE_VARIANTS = (
    "market",
    "naive",
    "v098",
    "blend",
    "dc",
    "v098_lambda_cal",
    "v098_lambda_cal_reweight",
    "dc_lambda_cal",
    "dc_league_scale",
    "dc_league_scale_cal",
    "clean_market_lambda",
    "clean_market_lambda_cal",
    "hybrid_dc",
    "hybrid_dc_cal",
    "hybrid_dc_scale",
    "hybrid_clean_cal",
)

MARKET_WEIGHTS: tuple[float, ...] = (0.0, 0.25, 0.5, 0.75, 1.0)
V098_SETTINGS = "configs/MODEL_settings_v0.9.8.json"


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


def _probs_from_rates(lam: float, mu: float, rho: float) -> dict[str, float]:
    return outcomes_from_matrix(score_matrix(lam, mu, rho))


def _dc_probability(params: dict[str, Any], row: dict[str, Any]) -> dict[str, float] | None:
    rates = match_rates(params, str(row.get("league") or ""), str(row.get("home") or ""), str(row.get("away") or ""))
    if rates is None:
        return None
    return _probs_from_rates(*rates)


def _blend_probability(
    params: dict[str, Any],
    row: dict[str, Any],
    market_weight: float,
    market: dict[str, float],
) -> dict[str, float] | None:
    rates = match_rates(params, str(row.get("league") or ""), str(row.get("home") or ""), str(row.get("away") or ""))
    if rates is None:
        return None
    lam_dc, mu_dc, rho = rates
    lam_market, mu_market = estimate_lambda(market)
    weight = min(1.0, max(0.0, float(market_weight)))
    lam = weight * lam_market + (1.0 - weight) * lam_dc
    mu = weight * mu_market + (1.0 - weight) * mu_dc
    return _probs_from_rates(lam, mu, rho)


def _v098_probability(
    row: dict[str, Any],
    market: dict[str, float],
    elo_home: float | None,
    elo_away: float | None,
    settings: dict[str, Any],
) -> dict[str, Any]:
    lam_home, lam_away = estimate_lambda(market)
    totals = None
    closing_totals = row.get("closing_totals_odds")
    if isinstance(closing_totals, dict):
        over = closing_totals.get("over")
        under = closing_totals.get("under")
        if over is not None and under is not None:
            totals = {"over_odds": over, "under_odds": under}
    kwargs: dict[str, Any] = {}
    if elo_home is not None and elo_away is not None:
        kwargs["elo_home"] = elo_home
        kwargs["elo_away"] = elo_away
    result = predict(
        lam_home,
        lam_away,
        context=str(row.get("league") or "domestic"),
        market_probs=market,
        market_totals=totals,
        settings_override=settings,
        return_intermediate=True,
        **kwargs,
    )
    return result


def _scaled_matrix(
    lam: float,
    mu: float,
    rho: float,
    scale: float,
    over_probability: float | None,
) -> tuple[dict[tuple[int, int], float], dict[str, float]]:
    """Dixon-Coles matrix after an optional rate scale and a market-total scale."""
    scaled_home = lam * scale
    scaled_away = mu * scale
    if over_probability is not None:
        scaled_home, scaled_away = calibrate_lambdas_to_over(
            scaled_home, scaled_away, rho, over_probability, 1.0
        )
    matrix = score_matrix(scaled_home, scaled_away, rho)
    return matrix, outcomes_from_matrix(matrix)


def _add_scoreline(
    batch: ScorelineBatch,
    row: dict[str, Any],
    market: dict[str, float],
    market_weight: float,
    rates: tuple[float, float, float],
    v098_result: dict[str, Any],
    naive: dict[str, Any] | None,
    league_scale: float,
    elo_home: float | None,
    elo_away: float | None,
    cal_settings: dict[str, Any],
    cal_keep_settings: dict[str, Any],
) -> None:
    """Score every opt-in matrix on one match. The fit and the scale are already in the past."""
    home_goals = int(row["home_goals"])
    away_goals = int(row["away_goals"])
    over = market_over_probability(row)
    lam, mu, rho = rates
    v098_matrix = matrix_from_labels(v098_result["intermediate"]["matrix"])
    v098_probs = v098_result["outcomes"]
    batch.add_market(market, over, home_goals, away_goals)
    batch.add_naive(naive, home_goals, away_goals)
    batch.add_model("v098", v098_probs, v098_matrix, home_goals, away_goals)

    lam_market, mu_market = estimate_lambda(market)
    weight = min(1.0, max(0.0, float(market_weight)))
    blend_matrix = score_matrix(
        weight * lam_market + (1.0 - weight) * lam,
        weight * mu_market + (1.0 - weight) * mu,
        rho,
    )
    batch.add_model("blend", outcomes_from_matrix(blend_matrix), blend_matrix, home_goals, away_goals)
    dc_matrix = score_matrix(lam, mu, rho)
    batch.add_model("dc", outcomes_from_matrix(dc_matrix), dc_matrix, home_goals, away_goals)

    def _add(name: str, matrix: dict[tuple[int, int], float], probabilities: dict[str, float]) -> None:
        batch.add_model(name, probabilities, matrix, home_goals, away_goals)

    cal_result = _v098_probability(row, market, elo_home, elo_away, cal_settings)
    cal_keep = _v098_probability(row, market, elo_home, elo_away, cal_keep_settings)
    _add("v098_lambda_cal", matrix_from_labels(cal_result["intermediate"]["matrix"]), cal_result["outcomes"])
    _add("v098_lambda_cal_reweight", matrix_from_labels(cal_keep["intermediate"]["matrix"]), cal_keep["outcomes"])

    dc_cal, dc_cal_probs = _scaled_matrix(lam, mu, rho, 1.0, over)
    dc_scale, dc_scale_probs = _scaled_matrix(lam, mu, rho, league_scale, None)
    dc_both, dc_both_probs = _scaled_matrix(lam, mu, rho, league_scale, over)
    _add("dc_lambda_cal", dc_cal, dc_cal_probs)
    _add("dc_league_scale", dc_scale, dc_scale_probs)
    _add("dc_league_scale_cal", dc_both, dc_both_probs)

    clean, clean_probs = _scaled_matrix(lam_market, mu_market, rho, 1.0, None)
    clean_cal, clean_cal_probs = _scaled_matrix(lam_market, mu_market, rho, 1.0, over)
    _add("clean_market_lambda", clean, clean_probs)
    _add("clean_market_lambda_cal", clean_cal, clean_cal_probs)

    def _hybrid(matrix: dict[tuple[int, int], float]) -> tuple[dict[tuple[int, int], float], dict[str, float]]:
        # The unrounded v0.9.8 marginal is the target. Rounding it is what the
        # v0.9.8 row reports, so the 1X2 scores stay on that distribution.
        target = outcomes_from_matrix(v098_matrix)
        reconciled, _kept = reconcile_matrix_to_outcomes(matrix, target)
        return reconciled, outcomes_from_matrix(reconciled)

    hybrid_dc, hybrid_dc_probs = _hybrid(dc_matrix)
    hybrid_dc_cal, hybrid_dc_cal_probs = _hybrid(dc_cal)
    hybrid_dc_scale, hybrid_dc_scale_probs = _hybrid(dc_scale)
    hybrid_clean, hybrid_clean_probs = _hybrid(clean_cal)
    _add("hybrid_dc", hybrid_dc, hybrid_dc_probs)
    _add("hybrid_dc_cal", hybrid_dc_cal, hybrid_dc_cal_probs)
    _add("hybrid_dc_scale", hybrid_dc_scale, hybrid_dc_scale_probs)
    _add("hybrid_clean_cal", hybrid_clean, hybrid_clean_probs)


def _mean_score(probabilities: list[dict[str, float]], actuals: list[str]) -> dict[str, float] | None:
    rows = []
    for probs, actual in zip(probabilities, actuals):
        normalized = unit_probabilities(probs)
        if normalized is None:
            continue
        rows.append(score_probabilities(normalized, actual))
    if not rows:
        return None
    return {
        "rps": sum(item["rps"] for item in rows) / len(rows),
        "log_loss": sum(item["log_loss"] for item in rows) / len(rows),
        "count": len(rows),
    }


def _choose_market_weight(
    params: dict[str, Any],
    validation: list[dict[str, Any]],
    grid: Sequence[float],
) -> float:
    best_weight = 0.5
    best_rps = float("inf")
    best_log_loss = float("inf")
    for weight in grid:
        probabilities: list[dict[str, float]] = []
        actuals: list[str] = []
        for row in validation:
            market = de_vig(row.get("closing_odds"))
            if market is None:
                continue
            blended = _blend_probability(params, row, float(weight), market)
            if blended is None:
                continue
            probabilities.append(blended)
            actuals.append(_actual(int(row["home_goals"]), int(row["away_goals"])))
        summary = _mean_score(probabilities, actuals)
        if summary is None or summary["count"] < 15:
            continue
        rps = float(summary["rps"])
        log_loss = float(summary["log_loss"])
        if rps < best_rps - 1.0e-12 or (abs(rps - best_rps) <= 1.0e-12 and log_loss < best_log_loss):
            best_rps = rps
            best_log_loss = log_loss
            best_weight = float(weight)
    return best_weight


def _score_rows(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
    packed = []
    draws = []
    for row in rows:
        probabilities = row.get(field)
        if not isinstance(probabilities, dict):
            continue
        normalized = unit_probabilities(probabilities)
        if normalized is None:
            continue
        packed.append(score_probabilities(normalized, row["actual"]))
        draws.append(normalized["draw"])
    summary = aggregate_scores(packed)
    summary["mean_predicted_draw"] = None if not draws else round(sum(draws) / len(draws), 6)
    return summary


def walk_forward(
    rows: Sequence[dict[str, Any]],
    *,
    step_days: int = 120,
    min_train: int = 200,
    val_days: int = 90,
    market_weights: Sequence[float] = MARKET_WEIGHTS,
    xi: float | None = None,
    select_xi: bool = True,
    max_iter: int = 18,
    v098_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score later matches from fits that stop at the previous window."""
    if step_days < 1:
        raise ValueError("step_days must be positive")
    if min_train < 10:
        raise ValueError("min_train must be at least 10")
    settings = v098_settings if v098_settings is not None else load_settings(str(BASE_DIR / V098_SETTINGS))
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        league = str(row.get("league") or "").strip()
        if league and _day(row.get("date")) is not None:
            grouped.setdefault(league, []).append(row)

    predictions: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    scorelines = ScorelineBatch(SCORELINE_VARIANTS)
    scale_choices: list[dict[str, Any]] = []
    cal_settings = dict(settings)
    cal_settings["calibrate_lambda_to_totals"] = True
    cal_settings["lambda_totals_weight"] = 1.0
    cal_settings["totals_blend_weight"] = 0.0
    cal_keep_settings = dict(cal_settings)
    cal_keep_settings["totals_blend_weight"] = float(settings.get("totals_blend_weight", 0.27) or 0.0)
    for league in sorted(grouped):
        ordered = sorted(grouped[league], key=lambda item: (str(item.get("date")), str(item.get("home")), str(item.get("away"))))
        if len(ordered) <= min_train:
            continue
        elo_rows = prematch_elo(ordered)
        elo_by_id = {id(item[0]): (item[1], item[2]) for item in elo_rows}
        origin = _day(ordered[min_train].get("date"))
        last = _day(ordered[-1].get("date"))
        if origin is None or last is None:
            continue
        market_weight = 0.5
        league_scale = 1.0
        previous_fit: dict[str, Any] | None = None
        window_start = origin
        while window_start <= last:
            window_end = window_start + timedelta(days=step_days)
            train = [row for row in ordered if (_day(row.get("date")) or date.min) < window_start]
            test = [
                row for row in ordered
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
            if len(weight_train) >= max(40, min_train // 2) and len(validation) >= 15:
                weight_fit = fit_league(
                    weight_train,
                    xi=xi,
                    select_xi=select_xi,
                    xi_grid=XI_GRID,
                    init=previous_fit,
                    max_iter=max_iter,
                )
                weight_params = {"leagues": {league: weight_fit}}
                market_weight = _choose_market_weight(
                    weight_params,
                    validation,
                    market_weights,
                )
                league_scale = choose_lambda_scale(weight_params, league, validation)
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
            if os.environ.get("FOOTBALL_WALKFORWARD_PROGRESS"):
                print(
                    f"walk-forward {league} {window_start.isoformat()} "
                    f"n_train={len(train)} n_test={len(test)} scale={league_scale:g}",
                    flush=True,
                )
            naive = empirical_forecast(train)
            for row in test:
                played = _day(row.get("date"))
                if played is None or played <= train_end:
                    continue
                market = de_vig(row.get("closing_odds"))
                actual = _actual(int(row["home_goals"]), int(row["away_goals"]))
                elo_home, elo_away = elo_by_id.get(id(row), (None, None))
                rates = match_rates(params, league, str(row.get("home") or ""), str(row.get("away") or ""))
                v098_full = None if market is None else _v098_probability(row, market, elo_home, elo_away, settings)
                record = {
                    "date": played.isoformat(),
                    "league": league,
                    "home": row.get("home"),
                    "away": row.get("away"),
                    "actual": actual,
                    "train_end": train_end.isoformat(),
                    "window_start": window_start.isoformat(),
                    "window_end": window_end.isoformat(),
                    "n_train": len(train),
                    "market_weight": market_weight,
                    "dc": _dc_probability(params, row),
                    "market": market,
                    "blend": None if market is None else _blend_probability(params, row, market_weight, market),
                    "v098": None if v098_full is None else v098_full["outcomes"],
                }
                if rates is not None and market is not None and v098_full is not None and record["dc"] and record["blend"]:
                    _add_scoreline(
                        scorelines,
                        row,
                        market,
                        market_weight,
                        rates,
                        v098_full,
                        naive,
                        league_scale,
                        elo_home,
                        elo_away,
                        cal_settings,
                        cal_keep_settings,
                    )
                predictions.append(record)
            windows.append(
                {
                    "league": league,
                    "train_end": train_end.isoformat(),
                    "window_start": window_start.isoformat(),
                    "window_end": window_end.isoformat(),
                    "n_train": len(train),
                    "n_test": len(test),
                    "market_weight": market_weight,
                    "lambda_scale": league_scale,
                    "rho": fitted.get("rho"),
                    "xi": fitted.get("xi"),
                    "home_advantage": fitted.get("home_advantage"),
                    "model_version": "0.10.0",
                    "dc_params_file": None,
                }
            )
            scale_choices.append(
                {
                    "league": league,
                    "window_start": window_start.isoformat(),
                    "lambda_scale": league_scale,
                }
            )
            window_start = window_end

    paired = [
        row for row in predictions
        if row.get("dc") and row.get("market") and row.get("blend") and row.get("v098")
    ]
    actual_draws = [1.0 if row["actual"] == "draw" else 0.0 for row in paired]
    weights_used = [float(row["market_weight"]) for row in windows]
    return {
        "model_version": "0.10.0",
        "baseline_model_version": str(settings.get("version") or "0.9.8"),
        "dc_params_file": None,
        "dc_params_mode": "refit_on_matches_before_each_window",
        "no_lookahead": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "step_days": step_days,
        "min_train": min_train,
        "val_days": val_days,
        "market_weight_definition": "lambda = market_weight * lambda_market + (1 - market_weight) * lambda_dc",
        "metrics": {
            "paired": {
                "dc": _score_rows(paired, "dc"),
                "market": _score_rows(paired, "market"),
                "blend": _score_rows(paired, "blend"),
                "v0.9.8": _score_rows(paired, "v098"),
            },
            "dc_all_out_of_sample": _score_rows(predictions, "dc"),
            "scoreline": scorelines.summary(),
        },
        "lambda_scales": scale_choices,
        "lambda_scale_objective": "per-league scoreline log-loss on the validation slice before the window",
        "actual_draw_rate": None if not actual_draws else round(sum(actual_draws) / len(actual_draws), 6),
        "last_market_weight": None if not weights_used else weights_used[-1],
        "market_weights": weights_used,
        "windows": windows,
        "predictions": predictions,
    }


def _table(report: dict[str, Any]) -> str:
    paired = report["metrics"]["paired"]
    lines = [
        "| Model | n | Brier | log-loss | RPS | mean predicted draw |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = (
        ("Dixon-Coles", "dc"),
        ("De-vigged closing market", "market"),
        ("Market/DC lambda blend", "blend"),
        ("v0.9.8 corrections", "v0.9.8"),
    )
    for label, key in labels:
        item = paired[key]
        lines.append(
            "| {label} | {count} | {brier} | {log_loss} | {rps} | {draw} |".format(
                label=label,
                count=item.get("count"),
                brier=item.get("brier"),
                log_loss=item.get("log_loss"),
                rps=item.get("rps"),
                draw=item.get("mean_predicted_draw"),
            )
        )
    draw_rate = report.get("actual_draw_rate")
    counts: dict[float, int] = {}
    for weight in report.get("market_weights") or []:
        counts[float(weight)] = counts.get(float(weight), 0) + 1
    weight_text = ", ".join(f"{weight:g}:{count}" for weight, count in sorted(counts.items())) or "n/a"
    lines.append("")
    lines.append(f"Actual draw rate on the paired matches: {draw_rate}")
    lines.append(f"Walk-forward market-weight counts (weight:windows): {weight_text}")
    lines.append("Lower Brier, log-loss, and RPS are better. These are historical out-of-sample scores.")
    scoreline = (report.get("metrics") or {}).get("scoreline")
    if isinstance(scoreline, dict) and scoreline:
        lines.append("")
        lines.append(
            "Correct-score and total-goals scores use the same paired matches. "
            "Scoreline log-loss is the selection metric. Top-1 and top-3 hit rates are reported beside it. "
            "The market row has 1X2 and over/under 2.5 only, so its correct-score cells are blank."
        )
        lines.append("")
        lines.append(format_scoreline_table(scoreline, SCORELINE_VARIANTS))
        lines.append("")
        lines.append(
            "Per-league lambda scales are chosen on each window's validation slice by scoreline log-loss, "
            "using Dixon-Coles rates fit only on matches before that slice."
        )
    return "\n".join(lines)


def run_history(
    *,
    seasons: tuple[str, ...] | None = None,
    step_days: int = 120,
    min_train: int = 200,
) -> dict[str, Any] | None:
    from src.data.public_history import load_historical_matches
    from src.fit_dc import default_seasons

    chosen = seasons if seasons else default_seasons()
    try:
        history = load_historical_matches(seasons=chosen)
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
        return None
    except OSError as exc:
        print(f"football-data.co.uk unreachable: {exc.__class__.__name__}")
        return None
    matches = history.get("matches") or []
    if not matches:
        print("football-data.co.uk returned no matches; walk-forward skipped")
        return None
    report = walk_forward(matches, step_days=step_days, min_train=min_train)
    report["dc_params_file"] = None
    report["history"] = {
        "source": history.get("source"),
        "n_matches": history.get("match_count"),
        "seasons": chosen,
        "download_errors": len(history.get("errors") or []),
    }
    return report


def write_report(report: dict[str, Any], directory: str = "data/reports") -> tuple[str, str]:
    day = report["generated_at"][:10]
    folder = BASE_DIR / directory
    folder.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in report.items() if key != "predictions"}
    json_path = folder / f"walkforward_{day}.json"
    md_path = folder / f"walkforward_{day}.md"
    save_json(payload, json_path)
    text = "\n".join(
        [
            f"# Walk-forward 1X2 scores {day}",
            "",
            f"Model version: {report.get('model_version')}",
            f"Baseline model version: {report.get('baseline_model_version')}",
            f"DC params file: {report.get('dc_params_file')}",
            f"DC params mode: {report.get('dc_params_mode')}",
            "",
            _table(report),
            "",
        ]
    )
    md_path.write_text(text, encoding="utf-8")
    return str(json_path), str(md_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Walk-forward Dixon-Coles, market, blend, and v0.9.8")
    parser.add_argument("--seasons", nargs="*", default=None)
    parser.add_argument("--step-days", type=int, default=120)
    parser.add_argument("--min-train", type=int, default=200)
    args = parser.parse_args(argv)
    seasons = tuple(args.seasons) if args.seasons else None
    try:
        report = run_history(seasons=seasons, step_days=args.step_days, min_train=args.min_train)
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
        return 0
    if report is None:
        return 0
    json_path, md_path = write_report(report)
    print(_table(report))
    print(f"wrote {json_path}")
    print(f"wrote {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
