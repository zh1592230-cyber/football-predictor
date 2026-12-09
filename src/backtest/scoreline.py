"""Correct-score and total-goals scores for walk-forward forecasts.

Scoreline log-loss is the selection metric for the opt-in experiments.
Top-1 and top-3 hit rates are reported beside it. 1X2 Brier, log-loss, and
RPS stay on the same rows so a scoreline gain can be rejected when those
get worse. The de-vigged market has 1X2 and over/under 2.5 only: it has no
correct-score distribution in the football-data.co.uk files.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from src.backtest.metrics import unit_probabilities
from src.backtest.settle import score_probabilities
from src.model.devig import de_vig_over_under
from src.model.dixon_coles import match_rates
from src.pipeline import estimate_lambda
from src.predict import (
    apply_context,
    apply_extreme_total_decay,
    calibrate_lambdas_to_over,
    matrix_expected_goals,
    matrix_over_probability,
    outcomes_from_matrix,
    predict,
    reweight_by_totals,
    reweight_common_scores,
    score_matrix,
)

SCALE_GRID: tuple[float, ...] = (0.80, 0.90, 1.00, 1.10, 1.20, 1.30, 1.40)
_ONE_X_TWO = ("home", "draw", "away")

# Lower is a simpler opt-in. Ties on scoreline log-loss keep the simpler one.
VARIANT_COMPLEXITY = {
    "v098_lambda_cal": 2,
    "v098_lambda_cal_reweight": 3,
    "dc_lambda_cal": 3,
    "dc_league_scale": 3,
    "dc_league_scale_cal": 4,
    "clean_market_lambda": 2,
    "clean_market_lambda_cal": 3,
    "hybrid_dc": 2,
    "hybrid_dc_cal": 3,
    "hybrid_dc_scale": 3,
    "hybrid_clean_cal": 3,
}


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(math.fsum(values) / len(values), 6)


def _actual_side(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "home"
    if home_goals < away_goals:
        return "away"
    return "draw"


def top_score_keys(matrix: dict[tuple[int, int], float], k: int) -> list[tuple[int, int]]:
    """Highest-probability cells. Ties break toward fewer goals, then the home side."""
    return sorted(matrix, key=lambda cell: (-matrix[cell], cell[0] + cell[1], cell[0], cell[1]))[:k]


def cell_log_loss(matrix: dict[tuple[int, int], float], home_goals: int, away_goals: int) -> float:
    probability = matrix.get((home_goals, away_goals), 0.0)
    return -math.log(max(float(probability), 1e-15))


def empirical_forecast(rows: Sequence[dict[str, Any]], alpha: float = 0.5) -> dict[str, Any] | None:
    """League score frequencies from matches the caller already decided are in the past.

    The distribution is Laplace-smoothed on the observed scorelines plus one
    leftover atom for every unseen scoreline, so the probabilities sum to 1.
    Top-3 is the three most frequent exact scores, not the smoothed ranking.
    """
    counts: dict[tuple[int, int], int] = {}
    for row in rows:
        home_goals = row.get("home_goals")
        away_goals = row.get("away_goals")
        if isinstance(home_goals, bool) or isinstance(away_goals, bool):
            continue
        if not isinstance(home_goals, int) or not isinstance(away_goals, int):
            continue
        if home_goals < 0 or away_goals < 0:
            continue
        key = (home_goals, away_goals)
        counts[key] = counts.get(key, 0) + 1
    total = sum(counts.values())
    if total <= 0:
        return None
    kinds = len(counts)
    denominator = total + alpha * (kinds + 1)
    probabilities = {key: (count + alpha) / denominator for key, count in counts.items()}
    other = alpha / denominator
    ranked = sorted(counts, key=lambda cell: (-counts[cell], cell[0] + cell[1], cell[0], cell[1]))
    home = sum(count for (home_goals, away_goals), count in counts.items() if home_goals > away_goals) / total
    draw = sum(count for (home_goals, away_goals), count in counts.items() if home_goals == away_goals) / total
    away = sum(count for (home_goals, away_goals), count in counts.items() if home_goals < away_goals) / total
    mean_goals = sum((home_goals + away_goals) * count for (home_goals, away_goals), count in counts.items()) / total
    p_over = sum(count for (home_goals, away_goals), count in counts.items() if home_goals + away_goals >= 3) / total
    return {
        "probs": probabilities,
        "other": other,
        "top": ranked[:3],
        "outcomes": {"home": home, "draw": draw, "away": away},
        "mean_goals": mean_goals,
        "p_over": p_over,
        "n": total,
    }


def market_over_probability(row: dict[str, Any]) -> float | None:
    """De-vigged P(over 2.5) from closing prices. A one-sided price stays missing."""
    totals = row.get("closing_totals_odds")
    if not isinstance(totals, dict):
        return None
    return de_vig_over_under(totals.get("over"), totals.get("under"))


def choose_lambda_scale(
    params: dict[str, Any],
    league: str,
    rows: Sequence[dict[str, Any]],
    grid: Sequence[float] = SCALE_GRID,
    min_count: int = 30,
) -> float:
    """Pick a multiplicative rate scale on matches that are already in the past.

    The objective is mean scoreline log-loss of the Dixon-Coles matrix. 1.0
    stays in the grid, so a flat sample does not invent a scale.
    """
    best_scale = 1.0
    best_loss = float("inf")
    for scale in grid:
        losses: list[float] = []
        try:
            factor = float(scale)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(factor) or factor <= 0.0:
            continue
        for row in rows:
            rates = match_rates(params, league, str(row.get("home") or ""), str(row.get("away") or ""))
            if rates is None:
                continue
            lam, mu, rho = rates
            matrix = score_matrix(lam * factor, mu * factor, rho)
            home_goals = row.get("home_goals")
            away_goals = row.get("away_goals")
            if not isinstance(home_goals, int) or not isinstance(away_goals, int):
                continue
            losses.append(cell_log_loss(matrix, home_goals, away_goals))
        if len(losses) < min_count:
            continue
        loss = math.fsum(losses) / len(losses)
        if loss < best_loss - 1e-12:
            best_loss = loss
            best_scale = factor
    return best_scale


class _Accumulator:
    def __init__(self) -> None:
        self.brier: list[float] = []
        self.log_loss: list[float] = []
        self.rps: list[float] = []
        self.top1: list[float] = []
        self.top3: list[float] = []
        self.score_ll: list[float] = []
        self.ou: list[float] = []
        self.predicted_goals: list[float] = []
        self.actual_goals: list[float] = []
        self.p11: list[float] = []
        self.p00: list[float] = []

    def add_1x2(self, probabilities: dict[str, float] | None, actual: str) -> None:
        normalized = unit_probabilities(probabilities)
        if normalized is None:
            return
        scores = score_probabilities(normalized, actual)
        self.brier.append(scores["brier"])
        self.log_loss.append(scores["log_loss"])
        self.rps.append(scores["rps"])

    def add_matrix(self, matrix: dict[tuple[int, int], float], home_goals: int, away_goals: int) -> None:
        ranked = top_score_keys(matrix, 3)
        actual = (home_goals, away_goals)
        self.top1.append(1.0 if ranked and ranked[0] == actual else 0.0)
        self.top3.append(1.0 if actual in ranked else 0.0)
        self.score_ll.append(cell_log_loss(matrix, home_goals, away_goals))
        happened = 1.0 if home_goals + away_goals >= 3 else 0.0
        self.ou.append((matrix_over_probability(matrix) - happened) ** 2)
        self.predicted_goals.append(matrix_expected_goals(matrix))
        self.actual_goals.append(float(home_goals + away_goals))
        self.p11.append(float(matrix.get((1, 1), 0.0)))
        self.p00.append(float(matrix.get((0, 0), 0.0)))

    def add_empirical(self, forecast: dict[str, Any], home_goals: int, away_goals: int) -> None:
        actual = (home_goals, away_goals)
        top = list(forecast["top"])
        self.top1.append(1.0 if top and top[0] == actual else 0.0)
        self.top3.append(1.0 if actual in top[:3] else 0.0)
        probability = forecast["probs"].get(actual, forecast["other"])
        self.score_ll.append(-math.log(max(float(probability), 1e-15)))
        happened = 1.0 if home_goals + away_goals >= 3 else 0.0
        self.ou.append((float(forecast["p_over"]) - happened) ** 2)
        self.predicted_goals.append(float(forecast["mean_goals"]))
        self.actual_goals.append(float(home_goals + away_goals))
        self.p11.append(float(forecast["probs"].get((1, 1), forecast["other"])))
        self.p00.append(float(forecast["probs"].get((0, 0), forecast["other"])))

    def add_over(self, probability: float, home_goals: int, away_goals: int) -> None:
        happened = 1.0 if home_goals + away_goals >= 3 else 0.0
        self.ou.append((float(probability) - happened) ** 2)
        self.actual_goals.append(float(home_goals + away_goals))

    def as_dict(self) -> dict[str, Any]:
        return {
            "n": len(self.brier),
            "top1": _mean(self.top1),
            "top3": _mean(self.top3),
            "scoreline_log_loss": _mean(self.score_ll),
            "ou25_brier": _mean(self.ou),
            "ou25_n": len(self.ou),
            "mean_predicted_goals": _mean(self.predicted_goals),
            "mean_actual_goals": _mean(self.actual_goals),
            "brier": _mean(self.brier),
            "log_loss": _mean(self.log_loss),
            "rps": _mean(self.rps),
            "mean_p_1_1": _mean(self.p11),
            "mean_p_0_0": _mean(self.p00),
            "scoreline_n": len(self.score_ll),
        }


class ScorelineBatch:
    """Running correct-score and 1X2 scores for one walk-forward pass."""

    def __init__(self, names: Sequence[str]) -> None:
        self._rows = {name: _Accumulator() for name in names}

    def add_model(
        self,
        name: str,
        probabilities: dict[str, float] | None,
        matrix: dict[tuple[int, int], float] | None,
        home_goals: int,
        away_goals: int,
    ) -> None:
        bucket = self._rows[name]
        bucket.add_1x2(probabilities, _actual_side(home_goals, away_goals))
        if matrix is not None:
            bucket.add_matrix(matrix, home_goals, away_goals)

    def add_market(
        self,
        probabilities: dict[str, float] | None,
        over_probability: float | None,
        home_goals: int,
        away_goals: int,
    ) -> None:
        bucket = self._rows["market"]
        bucket.add_1x2(probabilities, _actual_side(home_goals, away_goals))
        bucket.actual_goals.append(float(home_goals + away_goals))
        if over_probability is not None:
            happened = 1.0 if home_goals + away_goals >= 3 else 0.0
            bucket.ou.append((float(over_probability) - happened) ** 2)

    def add_naive(self, forecast: dict[str, Any] | None, home_goals: int, away_goals: int) -> None:
        if forecast is None:
            return
        bucket = self._rows["naive"]
        bucket.add_1x2(forecast["outcomes"], _actual_side(home_goals, away_goals))
        bucket.add_empirical(forecast, home_goals, away_goals)

    def summary(self) -> dict[str, dict[str, Any]]:
        return {name: bucket.as_dict() for name, bucket in self._rows.items()}


def matrix_from_labels(labeled: dict[str, float]) -> dict[tuple[int, int], float]:
    matrix: dict[tuple[int, int], float] = {}
    for label, probability in labeled.items():
        home_goals, away_goals = str(label).split("-", 1)
        matrix[(int(home_goals), int(away_goals))] = float(probability)
    return matrix


def _mass(matrix: dict[tuple[int, int], float]) -> dict[str, float]:
    ranked = top_score_keys(matrix, 1)
    top = None if not ranked else f"{ranked[0][0]}-{ranked[0][1]}"
    return {
        "over_2_5": round(matrix_over_probability(matrix), 4),
        "p_1_1": round(float(matrix.get((1, 1), 0.0)), 4),
        "p_0_0": round(float(matrix.get((0, 0), 0.0)), 4),
        "top_score": top or "",
        "mean_goals": round(matrix_expected_goals(matrix), 4),
    }


def inflation_stages(
    lam_home: float,
    lam_away: float,
    context: str,
    market_probs: dict[str, float] | None,
    market_totals: dict[str, Any] | None,
    elo_home: float | None,
    elo_away: float | None,
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Over 2.5 and low-score mass after each v0.9.8 matrix step.

    ``totals_blend_weight`` rescales cells before the draw stack. The later
    alignment then rescales every draw cell, which is where 1-1 and 0-0 pick
    the mass back up.
    """
    rho = float(settings.get("base_rho", -0.105))
    is_intl = str(context).casefold() in {"unl", "friendly", "int", "international"}
    stages: list[tuple[str, dict[tuple[int, int], float]]] = []
    independent = score_matrix(lam_home, lam_away, 0.0)
    stages.append(("independent_poisson", independent))
    with_rho = score_matrix(lam_home, lam_away, rho)
    stages.append(("dixon_coles_rho", with_rho))
    decayed = apply_extreme_total_decay(with_rho, is_intl=is_intl, is_deep=False, settings=settings)
    stages.append(("extreme_total_decay", decayed))
    reweighted = reweight_by_totals(decayed, market_totals, float(settings.get("totals_blend_weight", 0.27)))
    stages.append(("totals_reweight", reweighted))
    common = reweight_common_scores(reweighted, strength=float(settings.get("common_score_strength", 0.27)))
    stages.append(("common_score_prior", common))
    full = predict(
        lam_home,
        lam_away,
        context=context,
        market_probs=market_probs,
        elo_home=elo_home,
        elo_away=elo_away,
        market_totals=market_totals,
        settings_override=settings,
        return_intermediate=True,
    )
    stages.append(("after_draw_alignment", matrix_from_labels(full["intermediate"]["matrix"])))
    rows = []
    for name, matrix in stages:
        item = {"stage": name}
        item.update(_mass(matrix))
        rows.append(item)
    draw_only = outcomes_from_matrix(common)
    boosted = apply_context(draw_only, context, settings)
    rows.append(
        {
            "stage": "league_draw_boost_on_1x2_only",
            "draw": round(boosted["draw"], 4),
            "draw_before": round(draw_only["draw"], 4),
            "league_multiplier": round(boosted["draw"] / draw_only["draw"], 4) if draw_only["draw"] else None,
        }
    )
    return rows


def ablation_table(
    matches: Sequence[dict[str, Any]],
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Mean over-2.5 and 1-1/0-0 mass with one draw knob removed at a time."""
    specs: list[tuple[str, dict[str, Any]]] = [("v0.9.8", {})]
    specs.append(("draw_protect_1", {"draw_protect": 1.0}))
    specs.append(("no_league_draw_boost", {"league_draw_boost": {}}))
    specs.append(("rho_0", {"base_rho": 0.0}))
    specs.append(("no_common_score", {"common_score_strength": 0.0}))
    specs.append(("no_totals_reweight", {"totals_blend_weight": 0.0}))
    specs.append(("no_elo_blend", {"elo_blend_weight": 0.0}))
    specs.append(("no_market_blend", {"market_blend_weight": 0.0}))
    specs.append(
        (
            "no_stacked_draw_corrections",
            {
                "use_stacked_draw_corrections": False,
                "common_score_strength": 0.0,
                "totals_blend_weight": 0.0,
                "score_matrix_without_draw_inflation": True,
            },
        )
    )
    specs.append(
        (
            "lambda_calibrated_clean_matrix",
            {
                "score_matrix_without_draw_inflation": True,
                "calibrate_lambda_to_totals": True,
                "lambda_totals_weight": 1.0,
                "totals_blend_weight": 0.0,
                "common_score_strength": 0.0,
            },
        )
    )
    rows = []
    for name, override in specs:
        merged = dict(settings)
        merged.update(override)
        overs: list[float] = []
        p11: list[float] = []
        p00: list[float] = []
        for match in matches:
            elo = match.get("elo") or {}
            result = predict(
                float(match["lambda"]["home"]),
                float(match["lambda"]["away"]),
                context=str(match.get("competition") or "domestic"),
                market_probs=match.get("market_probs"),
                market_totals=match.get("market_totals"),
                elo_home=elo.get("home"),
                elo_away=elo.get("away"),
                stakes=str(match.get("stakes") or "normal"),
                settings_override=merged,
                return_intermediate=True,
            )
            matrix = matrix_from_labels(result["intermediate"]["matrix"])
            overs.append(matrix_over_probability(matrix))
            p11.append(float(matrix.get((1, 1), 0.0)))
            p00.append(float(matrix.get((0, 0), 0.0)))
        market = [
            float(match["market_totals"]["over_2.5"])
            for match in matches
            if isinstance(match.get("market_totals"), dict) and match["market_totals"].get("over_2.5") is not None
        ]
        rows.append(
            {
                "variant": name,
                "n": len(overs),
                "mean_over_2_5": _mean(overs),
                "mean_p_1_1": _mean(p11),
                "mean_p_0_0": _mean(p00),
                "mean_market_over_2_5": _mean(market),
            }
        )
    return rows


def select_configuration(metrics: dict[str, dict[str, Any]], baseline: str = "v098") -> str | None:
    """Best opt-in variant by scoreline log-loss whose 1X2 scores are not worse.

    Market and the historical-frequency baseline are context, not candidates.
    Lower Brier, log-loss, and RPS are better.
    """
    base = metrics.get(baseline) or {}
    eligible: list[str] = []
    for name, row in metrics.items():
        if name in {"market", "naive", baseline}:
            continue
        if row.get("scoreline_log_loss") is None:
            continue
        worse = False
        for key in ("brier", "log_loss", "rps"):
            if row.get(key) is None or base.get(key) is None:
                worse = True
                break
            if float(row[key]) > float(base[key]) + 1e-6:
                worse = True
                break
        if not worse:
            eligible.append(name)
    if not eligible:
        return None

    def _rank(name: str) -> tuple[float, float, int, str]:
        row = metrics[name]
        ou = row.get("ou25_brier")
        return (
            float(row["scoreline_log_loss"]),
            9.0 if ou is None else float(ou),
            VARIANT_COMPLEXITY.get(name, 50),
            name,
        )

    return min(eligible, key=_rank)


def format_scoreline_table(metrics: dict[str, dict[str, Any]], order: Sequence[str] | None = None) -> str:
    labels = {
        "market": "De-vigged market (1X2 and totals only)",
        "naive": "Naive historical top scores",
        "v098": "v0.9.8",
        "blend": "Market/DC lambda blend",
        "dc": "Dixon-Coles",
        "v098_lambda_cal": "v0.9.8 + lambda scaled to market total",
        "v098_lambda_cal_reweight": "v0.9.8 + lambda scale and totals reweight",
        "dc_lambda_cal": "Dixon-Coles + lambda scaled to market total",
        "dc_league_scale": "Dixon-Coles + per-league lambda scale",
        "dc_league_scale_cal": "Dixon-Coles + per-league scale + market total",
        "clean_market_lambda": "Market lambda, league rho, no draw stack",
        "clean_market_lambda_cal": "Market lambda scaled to total, league rho, no draw stack",
        "hybrid_dc": "v0.9.8 1X2, Dixon-Coles score matrix",
        "hybrid_dc_cal": "v0.9.8 1X2, Dixon-Coles matrix scaled to total",
        "hybrid_dc_scale": "v0.9.8 1X2, Dixon-Coles matrix with league scale",
        "hybrid_clean_cal": "v0.9.8 1X2, calibrated market-lambda matrix",
    }
    names = list(order) if order is not None else list(metrics)
    lines = [
        "| Variant | n | top1 | top3 | scoreline log-loss | O/U2.5 Brier | mean predicted goals | mean actual goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    def _cell(value: Any) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.6f}"
        return str(value)

    for name in names:
        row = metrics.get(name) or {}
        lines.append(
            "| {label} | {n} | {top1} | {top3} | {ll} | {ou} | {pred} | {actual} | {brier} | {log_loss} | {rps} |".format(
                label=labels.get(name, name),
                n=row.get("n"),
                top1=_cell(row.get("top1")),
                top3=_cell(row.get("top3")),
                ll=_cell(row.get("scoreline_log_loss")),
                ou=_cell(row.get("ou25_brier")),
                pred=_cell(row.get("mean_predicted_goals")),
                actual=_cell(row.get("mean_actual_goals")),
                brier=_cell(row.get("brier")),
                log_loss=_cell(row.get("log_loss")),
                rps=_cell(row.get("rps")),
            )
        )
    return "\n".join(lines)


def not_worse_than(candidate: dict[str, Any], baseline: dict[str, Any]) -> bool:
    for key in ("brier", "log_loss", "rps"):
        if candidate.get(key) is None or baseline.get(key) is None:
            return False
        if float(candidate[key]) > float(baseline[key]) + 1e-6:
            return False
    return candidate.get("scoreline_log_loss") is not None
