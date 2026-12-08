#!/usr/bin/env python3
"""
Football match prediction model v0.9.8.

Dixon-Coles core, Elo assist, market fusion, totals reweight, and a
common-score prior. Production parameters live in
configs/MODEL_settings_v0.9.8.json. Notable moves from v0.9.7 are
common_score_strength (0.22 -> 0.27) and extreme_total_decay.domestic.6
(0.58 -> 0.62).
"""

import json
import math
import os
from typing import Dict, Tuple, List, Optional, Any

from src.model.devig import de_vig_over_under
from src.runtime_config import MODEL_VERSION, PRODUCTION_SETTINGS_PATH, configured_settings_path


def settings_path() -> str:
    return str(configured_settings_path())


def load_settings(path: Optional[str] = None) -> Dict:
    """Load model settings.

    The default path must be production v0.9.8. An explicit path may point at
    a historical settings file for comparison.
    """
    target = path or settings_path()
    with open(target, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    version = str(data.get("version", "")).strip()
    if not version:
        raise ValueError(f"Model settings in {target} have no version")
    produced = os.path.abspath(target)
    production = os.path.abspath(PRODUCTION_SETTINGS_PATH)
    if path is None and produced == production and version != MODEL_VERSION:
        raise ValueError(
            f"Expected model settings version {MODEL_VERSION}, found {version!r} in {target}"
        )
    return data

SETTINGS = load_settings()


def poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0 or k < 0:
        return 1.0 if k == 0 else 0.0
    try:
        return math.exp(-lam) * (lam ** k) / math.factorial(k)
    except OverflowError:
        return 0.0


def dixon_coles_tau(x: int, y: int, lam: float, mu: float, rho: float) -> float:
    if x == 0 and y == 0:
        return max(0.0, 1 - lam * mu * rho)
    elif x == 0 and y == 1:
        return 1 + lam * rho
    elif x == 1 and y == 0:
        return 1 + mu * rho
    elif x == 1 and y == 1:
        return max(0.0, 1 - rho)
    return 1.0


def score_matrix(lam: float, mu: float, rho: float, max_goals: int = 8) -> Dict[Tuple[int, int], float]:
    matrix = {}
    total = 0.0
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            p = poisson_pmf(i, lam) * poisson_pmf(j, mu) * dixon_coles_tau(i, j, lam, mu, rho)
            matrix[(i, j)] = max(0.0, p)
            total += matrix[(i, j)]
    if total <= 0:
        # Fallback uniform-ish
        n = (max_goals + 1) ** 2
        return {(i, j): 1.0 / n for i in range(max_goals + 1) for j in range(max_goals + 1)}
    return {k: v / total for k, v in matrix.items()}


def outcomes_from_matrix(matrix: Dict) -> Dict[str, float]:
    home = draw = away = 0.0
    for (i, j), p in matrix.items():
        if i > j:
            home += p
        elif i == j:
            draw += p
        else:
            away += p
    return {"home": home, "draw": draw, "away": away}


_INTERNATIONAL = frozenset({"unl", "friendly", "int", "international"})


def canonical_context(context: Optional[str]) -> str:
    text = str(context).strip() if context else ""
    return text or "domestic"


def context_is_international(context: str) -> bool:
    return context.casefold() in _INTERNATIONAL


def league_draw_multiplier(context: str, settings: Dict) -> float:
    """Look up a league draw boost without requiring a single case.

    v0.9.8 stores ``domestic`` in lower case and ``PL`` in upper case. An
    earlier ``str.upper()`` made ``domestic`` miss the table and fall through
    to 1.0.
    """
    table = settings.get("league_draw_boost") or {}
    if not isinstance(table, dict) or not table:
        return 1.0
    if context in table:
        try:
            return float(table[context])
        except (TypeError, ValueError):
            return 1.0
    folded = {str(key).casefold(): value for key, value in table.items()}
    try:
        return float(folded.get(context.casefold(), 1.0))
    except (TypeError, ValueError):
        return 1.0


def align_matrix_to_outcomes(matrix: Dict, outcomes: Dict) -> Dict:
    """Rescale home, draw, and away cells so the marginal matches ``outcomes``."""
    current = outcomes_from_matrix(matrix)
    aligned: Dict[Tuple[int, int], float] = {}
    for (home_goals, away_goals), probability in matrix.items():
        if home_goals > away_goals:
            key = "home"
        elif home_goals == away_goals:
            key = "draw"
        else:
            key = "away"
        base = current.get(key) or 0.0
        target = float(outcomes.get(key) or 0.0)
        scale = target / base if base > 1e-15 else 0.0
        aligned[(home_goals, away_goals)] = max(0.0, probability * scale)
    total = sum(aligned.values()) or 1.0
    return {cell: value / total for cell, value in aligned.items()}


def resolve_over_probability(market_totals: Optional[Dict]) -> Optional[float]:
    """De-vig a two-way total when both prices are present.

    A probability already in ``over_2.5`` is used only when prices are absent.
    A single over price is not treated as a probability.
    """
    if not market_totals:
        return None
    over_odds = market_totals.get("over_odds", market_totals.get("over"))
    under_odds = market_totals.get("under_odds", market_totals.get("under"))
    if over_odds is not None and under_odds is not None:
        return de_vig_over_under(over_odds, under_odds)
    raw = market_totals.get("over_2.5", market_totals.get("o25"))
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    number = float(raw)
    if math.isfinite(number) and 0.0 < number < 1.0:
        return number
    return None


def apply_context(outcomes: Dict, context: str, settings: Dict) -> Dict:
    boost = league_draw_multiplier(context, settings)
    outcomes = dict(outcomes)
    outcomes["draw"] *= boost
    total = sum(outcomes.values()) or 1.0
    return {k: v / total for k, v in outcomes.items()}


def blend_with_market(model_out: Dict, market_out: Dict, weight: float) -> Dict:
    if not market_out or weight <= 0:
        return model_out
    blended = {}
    for k in ["home", "draw", "away"]:
        m = model_out.get(k, 0.0)
        mk = market_out.get(k, m)
        # Soft clamp market influence
        mk = max(0.02, min(0.95, mk))
        blended[k] = (1 - weight) * m + weight * mk
    total = sum(blended.values()) or 1.0
    return {k: v / total for k, v in blended.items()}


def apply_extreme_total_decay(
    matrix: Dict,
    is_intl: bool = False,
    is_deep: bool = False,
    settings: Dict = None,
) -> Dict:
    settings = settings or SETTINGS
    decay = settings.get("extreme_total_decay", {})
    table = decay.get("international" if is_intl else "domestic", {"6": 0.50, "7": 0.32, "8": 0.18})
    extra = settings.get("deep_extreme_extra", 0.80)
    out = {}
    for (i, j), p in matrix.items():
        goals = i + j
        mult = 1.0
        if goals >= 8:
            mult *= float(table.get("8", 0.18))
        elif goals >= 7:
            mult *= float(table.get("7", 0.32))
        elif goals >= 6:
            mult *= float(table.get("6", 0.50))
        if is_deep and goals >= 6:
            mult *= extra
        out[(i, j)] = p * mult
    s = sum(out.values()) or 1.0
    return {k: v / s for k, v in out.items()}


def reweight_by_totals(
    matrix: Dict,
    market_totals: Optional[Dict] = None,
    weight: float = 0.28,
) -> Dict:
    if not market_totals or weight <= 0:
        return matrix
    resolved = resolve_over_probability(market_totals)
    if resolved is None:
        return matrix
    o25 = float(resolved)
    if o25 <= 0 or o25 >= 1:
        return matrix
    model_o25 = sum(p for (i, j), p in matrix.items() if i + j >= 3) or 1e-9
    out = {}
    for (i, j), p in matrix.items():
        goals = i + j
        if goals >= 3:
            ratio = o25 / model_o25
            factor = (1 - weight) + weight * min(max(ratio, 0.50), 1.80)
        else:
            under_ratio = (1 - o25) / max(1 - model_o25, 1e-9)
            factor = (1 - weight) + weight * min(max(under_ratio, 0.50), 1.80)
        out[(i, j)] = p * factor
    s = sum(out.values()) or 1.0
    return {k: v / s for k, v in out.items()}



def reweight_common_scores(
    matrix: Dict,
    strength: float = 0.22,
) -> Dict:
    """
    用历史常见比分先验提升 top-3 命中率。
    常见比分（英超/五大联赛经验频率）获得适度 boost，极端比分相对压制。
    strength 0.15~0.30 较稳。
    """
    # 经验相对频率（归一化前的权重，基于长期五大联赛观察）
    prior = {
        (1, 1): 1.35, (1, 0): 1.28, (0, 1): 1.22, (2, 1): 1.30, (1, 2): 1.25,
        (2, 0): 1.18, (0, 2): 1.12, (0, 0): 1.20, (2, 2): 1.15, (3, 1): 1.10,
        (1, 3): 1.08, (3, 0): 1.05, (0, 3): 1.02, (3, 2): 1.08, (2, 3): 1.06,
        (4, 1): 0.95, (1, 4): 0.92, (4, 0): 0.90, (0, 4): 0.88,
        (3, 3): 0.98, (4, 2): 0.92, (2, 4): 0.90,
    }
    out = {}
    for (i, j), p in matrix.items():
        mult = prior.get((i, j), 0.85)  # 少见比分略降
        # 总进球 >=6 额外轻微压制（与 extreme_decay 协同）
        if i + j >= 6:
            mult *= 0.92
        out[(i, j)] = p * ((1 - strength) + strength * mult)
    s = sum(out.values()) or 1.0
    return {k: v / s for k, v in out.items()}


def apply_stakes(lam_home: float, lam_away: float, stakes: str, settings: Dict) -> Tuple[float, float]:
    # Injury totals are already reduced on the affected side in the pipeline.
    # The weakened label must not scale both lambdas again.
    if stakes == "weakened":
        return lam_home, lam_away
    mults = settings.get("stakes_multipliers", {})
    m = mults.get(stakes, {"home": 1.0, "away": 1.0})
    return lam_home * m.get("home", 1.0), lam_away * m.get("away", 1.0)


def predict(
    lam_home: float,
    lam_away: float,
    context: str = "domestic",
    market_probs: Optional[Dict] = None,
    elo_home: Optional[float] = None,
    elo_away: Optional[float] = None,
    stakes: str = "normal",
    market_totals: Optional[Dict] = None,
    is_deep_favorite: bool = False,
    return_intermediate: bool = False,
    settings_override: Optional[Dict] = None,
    dc_params_applied: bool = False,
) -> Dict[str, Any]:
    """Main pre-match probability entry point.

    The shipped default is v0.9.8. v0.10.0 sets ``use_stacked_draw_corrections``
    false so the only low-score adjustment is the Dixon-Coles rho carried in
    ``base_rho``. In both versions the reported 1X2 is the marginal of the
    score matrix that produces ``top_scores``.
    """
    settings = dict(SETTINGS)
    if settings_override:
        settings.update(settings_override)

    # Input validation
    lam_home = max(0.05, float(lam_home))
    lam_away = max(0.05, float(lam_away))
    context = canonical_context(context)
    stacked = bool(settings.get("use_stacked_draw_corrections", True))

    rho = float(settings.get("base_rho", -0.115))
    is_intl = context_is_international(context)
    if stacked and is_intl:
        rho *= 1.04
        var_mult = settings.get("international_variance_multiplier", 1.32)
        scale = var_mult ** 0.5
        lam_home *= scale
        lam_away *= scale

    # Stakes adjustment
    lam_home, lam_away = apply_stakes(lam_home, lam_away, stakes, settings)

    # Matrix pipeline
    matrix = score_matrix(lam_home, lam_away, rho)
    matrix = apply_extreme_total_decay(matrix, is_intl=is_intl, is_deep=is_deep_favorite, settings=settings)
    matrix = reweight_by_totals(matrix, market_totals, settings.get("totals_blend_weight", 0.28))
    # 常见比分先验，提升 top-3 命中率
    matrix = reweight_common_scores(matrix, strength=float(settings.get("common_score_strength", 0.27)))

    outcomes = outcomes_from_matrix(matrix)
    # Elo blend only when both ratings were supplied. A missing rating is not 1500.
    elo_applied = bool(stacked and elo_home is not None and elo_away is not None)
    if stacked:
        outcomes = apply_context(outcomes, context, settings)
        if elo_applied:
            elo_diff = (float(elo_home) - float(elo_away)) / 400.0
            elo_home_p = 1 / (1 + 10 ** (-elo_diff))
            elo_draw_p = 0.24
            elo_away_p = max(0.0, 1 - elo_home_p - elo_draw_p)
            elo_out = {"home": elo_home_p, "draw": elo_draw_p, "away": elo_away_p}
            outcomes = blend_with_market(outcomes, elo_out, settings.get("elo_blend_weight", 0.14))
        if market_probs:
            outcomes = blend_with_market(outcomes, market_probs, settings.get("market_blend_weight", 0.24))
        outcomes["draw"] *= settings.get("draw_protect", 1.18)
        total = sum(outcomes.values()) or 1.0
        outcomes = {k: v / total for k, v in outcomes.items()}
        floor = settings.get("upset_floor", 0.160)
        if is_deep_favorite:
            floor += settings.get("deep_favorite_floor_extra", 0.030)
        for side in ["home", "away"]:
            if outcomes[side] < floor:
                outcomes[side] = floor
        total = sum(outcomes.values()) or 1.0
        outcomes = {k: v / total for k, v in outcomes.items()}
        matrix = align_matrix_to_outcomes(matrix, outcomes)
    elif market_probs and float(settings.get("market_blend_weight") or 0) > 0:
        outcomes = blend_with_market(outcomes, market_probs, settings.get("market_blend_weight", 0))
        matrix = align_matrix_to_outcomes(matrix, outcomes)
    outcomes = outcomes_from_matrix(matrix)

    # Top scores come from the same matrix as the 1X2 marginal.
    top_scores_raw = sorted(matrix.items(), key=lambda x: -x[1])[:6]
    top_scores = [(f"{i}-{j}", round(p, 4)) for (i, j), p in top_scores_raw]

    over_2_5 = sum(probability for (home_goals, away_goals), probability in matrix.items() if home_goals + away_goals >= 3)
    under_2_5 = max(0.0, 1.0 - over_2_5)

    result = {
        "outcomes": {k: round(v, 4) for k, v in outcomes.items()},
        "top_scores": top_scores,
        "totals": {"over_2_5": round(over_2_5, 4), "under_2_5": round(under_2_5, 4)},
        "context": context,
        "stakes": stakes,
        "version": settings.get("version", "0.9.2"),
        "lambda": {"home": round(lam_home, 3), "away": round(lam_away, 3)},
        "elo_blend": "applied" if elo_applied else "skipped",
        "dc_params_file": settings.get("dc_params_file"),
        "dc_params_applied": bool(dc_params_applied),
    }

    if return_intermediate:
        result["intermediate"] = {
            "rho": round(rho, 4),
            "is_intl": is_intl,
            "is_deep": is_deep_favorite,
            "matrix_sum_check": round(sum(matrix.values()), 4),
            "matrix": {f"{home_goals}-{away_goals}": probability for (home_goals, away_goals), probability in matrix.items()},
        }

    return result


if __name__ == "__main__":
    demo = predict(
        2.4, 0.6,
        context="UNL",
        market_probs={"home": 0.78, "draw": 0.14, "away": 0.08},
        stakes="normal",
        market_totals={"over_2.5": 0.80, "over_3.5": 0.62},
        is_deep_favorite=True,
        return_intermediate=True,
    )
    print(json.dumps(demo, indent=2, ensure_ascii=False))
