"""Match prediction settlement and proper scoring rules."""

from __future__ import annotations

import math
from typing import Any

from src.utils import get_data_dir, parse_timestamp, save_json, validate_date

_OUTCOMES = ("home", "draw", "away")


def _outcome(home_goals: Any, away_goals: Any) -> str:
    for value, name in ((home_goals, "home_goals"), (away_goals, "away_goals")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer.")
    if home_goals > away_goals:
        return "home"
    if home_goals < away_goals:
        return "away"
    return "draw"


def score_probabilities(probabilities: dict[str, float], actual: str) -> dict[str, float]:
    if actual not in _OUTCOMES:
        raise ValueError("actual_outcome must be home, draw, or away.")
    if not isinstance(probabilities, dict):
        raise ValueError("probabilities must be a home/draw/away object.")
    values: dict[str, float] = {}
    for outcome in _OUTCOMES:
        value = probabilities.get(outcome)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"probabilities.{outcome} must be finite and in [0, 1].")
        value = float(value)
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"probabilities.{outcome} must be finite and in [0, 1].")
        values[outcome] = value
    if not math.isclose(math.fsum(values.values()), 1.0, rel_tol=0, abs_tol=1e-6):
        raise ValueError("1X2 probabilities must sum to 1.")
    brier = math.fsum((values[outcome] - (1.0 if outcome == actual else 0.0)) ** 2 for outcome in _OUTCOMES)
    log_loss = -math.log(max(values[actual], 1e-15))
    return {"brier": brier, "log_loss": log_loss, "rps": ranked_probability_score(values, actual)}


def ranked_probability_score(probabilities: dict[str, float], actual: str) -> float:
    """Ranked probability score for ordered 1X2 (home, draw, away).

    RPS = 1/(r-1) * sum of squared CDF errors over the first r-1 outcomes.
    Lower is better. A perfect forecast scores 0.
    """
    observed_rank = {"home": 0, "draw": 1, "away": 2}[actual]
    cumulative = 0.0
    total = 0.0
    for index, outcome in enumerate(_OUTCOMES[:-1]):
        cumulative += probabilities[outcome]
        observed = 1.0 if observed_rank <= index else 0.0
        total += (cumulative - observed) ** 2
    return total / (len(_OUTCOMES) - 1)


def settle_predictions(
    predictions: list[dict[str, Any]], results: list[dict[str, Any]]
) -> dict[str, Any]:
    if not isinstance(predictions, list) or not isinstance(results, list):
        raise ValueError("predictions and results must be JSON arrays.")
    forecasts: dict[str, dict[str, Any]] = {}
    for prediction in predictions:
        if not isinstance(prediction, dict) or prediction.get("status") != "predicted":
            continue
        match_id = prediction.get("match_id")
        if not isinstance(match_id, str) or not match_id:
            raise ValueError("Each prediction requires a non-empty match_id.")
        if match_id in forecasts:
            raise ValueError(f"Duplicate prediction match_id: {match_id}")
        if not prediction.get("kickoff"):
            raise ValueError(f"Prediction {match_id} requires a timezone-aware kickoff.")
        if not prediction.get("generated_at"):
            raise ValueError(f"Prediction {match_id} requires generated_at for leakage checks.")
        kickoff = parse_timestamp(prediction["kickoff"], f"{match_id}.kickoff")
        generated_at = parse_timestamp(prediction["generated_at"], f"{match_id}.generated_at")
        if generated_at >= kickoff:
            raise ValueError(
                f"Prediction {match_id} was generated at or after kickoff; "
                "post-kickoff predictions cannot be backtested as pre-match forecasts."
            )
        if any(prediction.get(field) is not None for field in ("score", "home_goals", "away_goals")):
            raise ValueError(f"Prediction {match_id} contains final score fields (target leakage).")
        forecasts[match_id] = prediction
    actuals: dict[str, dict[str, Any]] = {}
    for result in results:
        if not isinstance(result, dict):
            raise ValueError("Each result must be a JSON object.")
        match_id = result.get("match_id")
        if not isinstance(match_id, str) or not match_id:
            raise ValueError("Each result requires a non-empty match_id.")
        if match_id in actuals:
            raise ValueError(f"Duplicate result match_id: {match_id}")
        if result.get("status") not in (None, "finished"):
            raise ValueError(f"Result {match_id} must have status='finished' when status is provided.")
        actuals[match_id] = result
    missing = forecasts.keys() - actuals.keys()
    extra = actuals.keys() - forecasts.keys()
    if missing or extra:
        raise ValueError(
            "Prediction/result match_id sets differ; "
            f"missing results={sorted(missing)}, unmatched results={sorted(extra)}."
        )
    settled: list[dict[str, Any]] = []
    for match_id, prediction in forecasts.items():
        result = actuals[match_id]
        actual = _outcome(result.get("home_goals"), result.get("away_goals"))
        scores = score_probabilities(prediction.get("probabilities"), actual)
        settled.append({
            "match_id": match_id,
            "date": prediction["kickoff"][:10],
            "kickoff": prediction["kickoff"],
            "generated_at": prediction["generated_at"],
            "league": prediction.get("league"),
            "home_team": prediction.get("home_team"),
            "away_team": prediction.get("away_team"),
            "actual_outcome": actual,
            "probabilities": prediction["probabilities"],
            "model_probabilities": prediction.get("model_probabilities", prediction["probabilities"]),
            "market_probabilities": prediction.get("market_probabilities"),
            "brier": scores["brier"],
            "log_loss": scores["log_loss"],
            "rps": scores["rps"],
            "home_goals": result["home_goals"],
            "away_goals": result["away_goals"],
        })
    count = len(settled)
    if count == 0:
        raise ValueError("No predicted matches with final results were available to settle.")
    return {
        "matches": settled,
        "metrics": {
            "count": count,
            "mean_brier": math.fsum(item["brier"] for item in settled) / count,
            "mean_log_loss": math.fsum(item["log_loss"] for item in settled) / count,
            "mean_rps": math.fsum(item["rps"] for item in settled) / count,
        },
    }


def write_backtest(
    date: str | None,
    predictions: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    target_date = validate_date(date)
    report = settle_predictions(predictions, results)
    path = get_data_dir("reports", f"backtest_{target_date}.json")
    save_json(report, path)
    return report, str(path)
