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
import re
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


def _result_side(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "home"
    if home_goals == away_goals:
        return "draw"
    return "away"


def _normalized_outcomes(outcomes: Dict) -> Dict[str, float]:
    target: Dict[str, float] = {}
    for key in ("home", "draw", "away"):
        try:
            value = float(outcomes.get(key) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value) or value < 0.0:
            value = 0.0
        target[key] = value
    total = sum(target.values())
    if total <= 0.0:
        return {"home": 0.0, "draw": 1.0, "away": 0.0}
    return {key: value / total for key, value in target.items()}


def _goal_totals(matrix: Dict) -> Dict[int, float]:
    totals: Dict[int, float] = {}
    for (home_goals, away_goals), probability in matrix.items():
        goals = int(home_goals) + int(away_goals)
        totals[goals] = totals.get(goals, 0.0) + float(probability)
    return totals


def align_matrix_to_outcomes(matrix: Dict, outcomes: Dict) -> Dict:
    """Rescale home, draw, and away cells so the marginal matches ``outcomes``."""
    current = outcomes_from_matrix(matrix)
    target = _normalized_outcomes(outcomes)
    aligned: Dict[Tuple[int, int], float] = {}
    for (home_goals, away_goals), probability in matrix.items():
        key = _result_side(home_goals, away_goals)
        base = current.get(key) or 0.0
        scale = target[key] / base if base > 1e-15 else 0.0
        aligned[(home_goals, away_goals)] = max(0.0, probability * scale)
    total = sum(aligned.values()) or 1.0
    return {cell: value / total for cell, value in aligned.items()}


def reconcile_matrix_to_outcomes(
    matrix: Dict,
    outcomes: Dict,
    *,
    iterations: int = 80,
    tolerance: float = 1e-10,
) -> Tuple[Dict, bool]:
    """Match a 1X2 marginal and keep the total-goals shape when that is feasible.

    Iterative proportional fitting multiplies each cell by one factor for its
    result and one factor for its total goals. That is the minimum-KL change
    that hits both margins, so a market-calibrated total-goals distribution
    stays put while the reported 1X2 becomes the matrix marginal.

    Extra draw probability is taken from the home and away cells that share a
    total with a draw. The 0-0 cell is the whole of the 0-goal bin, so it does
    not move to make room for draws. When the target draw cannot fit inside
    the even-total bins, both margins cannot be hit. The last step then
    rescales the three result blocks, the 1X2 matches exactly, and the
    total-goals shape moves only as far as that exact match requires.

    Returns the reconciled matrix and whether the total-goals distribution was
    kept. False means the 1X2 was enforced by result-block scaling.
    """
    target = _normalized_outcomes(outcomes)
    work: Dict[Tuple[int, int], float] = {}
    for (home_goals, away_goals), probability in matrix.items():
        try:
            value = float(probability)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value) or value < 0.0:
            value = 0.0
        work[(int(home_goals), int(away_goals))] = value
    total = math.fsum(work.values())
    if total <= 0.0:
        return align_matrix_to_outcomes(matrix, target), False
    work = {cell: probability / total for cell, probability in work.items()}
    target_totals = _goal_totals(work)

    def _outcome_error(table: Dict) -> float:
        current = outcomes_from_matrix(table)
        return max(abs(current[key] - target[key]) for key in ("home", "draw", "away"))

    def _total_error(table: Dict) -> float:
        current = _goal_totals(table)
        keys = set(current) | set(target_totals)
        if not keys:
            return 0.0
        return max(abs(current.get(key, 0.0) - target_totals.get(key, 0.0)) for key in keys)

    def _unit(table: Dict) -> Dict[Tuple[int, int], float]:
        scale = math.fsum(table.values()) or 1.0
        return {cell: probability / scale for cell, probability in table.items()}

    if _outcome_error(work) <= tolerance and _total_error(work) <= tolerance:
        return work, True

    for _ in range(max(1, iterations)):
        current = outcomes_from_matrix(work)
        scaled: Dict[Tuple[int, int], float] = {}
        for cell, probability in work.items():
            side = _result_side(cell[0], cell[1])
            base = current[side]
            factor = target[side] / base if base > 1e-15 else 0.0
            scaled[cell] = probability * factor
        current_totals = _goal_totals(scaled)
        impossible = False
        refit: Dict[Tuple[int, int], float] = {}
        for cell, probability in scaled.items():
            goals = cell[0] + cell[1]
            base = current_totals.get(goals, 0.0)
            goal = target_totals.get(goals, 0.0)
            if goal > 1e-15 and base <= 1e-15:
                impossible = True
                factor = 0.0
            elif base <= 1e-15:
                factor = 1.0
            else:
                factor = goal / base
            refit[cell] = probability * factor
        work = refit
        if impossible:
            break
        if _outcome_error(work) <= tolerance and _total_error(work) <= tolerance:
            return _unit(work), True

    work = _unit(work)
    if _outcome_error(work) <= 1e-8:
        return work, _total_error(work) <= 1e-6
    return align_matrix_to_outcomes(work, target), False


_SCORE_EXPERIMENT_KEYS = (
    "score_matrix_without_draw_inflation",
    "keep_stacked_1x2",
    "calibrate_lambda_to_totals",
    "lambda_totals_weight",
    "lambda_scale",
    "lambda_scale_by_league",
    "correct_score_blend_weight",
    "score_matrix_source",
    "fallback_rho",
)
_CRS_CELL = re.compile(r"^s(\d{1,2})s(\d{1,2})$", re.IGNORECASE)
_CRS_OTHER = {"s-1sh": "home", "s-1sd": "draw", "s-1sa": "away"}


def _settings_without_score_experiments(settings: Dict) -> Dict:
    """Drop opt-in scoreline keys so a nested call follows the saved 1X2 path."""
    plain = dict(settings)
    for key in _SCORE_EXPERIMENT_KEYS:
        plain.pop(key, None)
    return plain


def matrix_over_probability(matrix: Dict) -> float:
    return sum(probability for (home_goals, away_goals), probability in matrix.items() if home_goals + away_goals >= 3)


def matrix_expected_goals(matrix: Dict) -> float:
    return sum((home_goals + away_goals) * probability for (home_goals, away_goals), probability in matrix.items())


def calibrate_lambdas_to_over(
    lam: float,
    mu: float,
    rho: float,
    market_over: float,
    weight: float = 1.0,
) -> Tuple[float, float]:
    """Scale both rates so P(total goals >= 3) moves toward ``market_over``.

    The ratio of the two rates stays put. ``weight`` 0 leaves the rates
    unchanged. ``weight`` 1 aims at the market total. The search is the same
    Dixon-Coles matrix the scoreline uses, so the target includes rho.
    """
    try:
        share = float(weight)
    except (TypeError, ValueError):
        return lam, mu
    share = min(1.0, max(0.0, share))
    try:
        target_market = float(market_over)
    except (TypeError, ValueError):
        return lam, mu
    if share <= 0.0 or not math.isfinite(target_market):
        return lam, mu
    target_market = min(0.99, max(0.01, target_market))

    def over_at(scale: float) -> float:
        matrix = score_matrix(max(0.05, lam * scale), max(0.05, mu * scale), rho)
        return matrix_over_probability(matrix)

    model_over = over_at(1.0)
    target = (1.0 - share) * model_over + share * target_market
    target = min(0.98, max(0.02, target))
    low, high = 0.35, 2.5
    over_low, over_high = over_at(low), over_at(high)
    if target <= over_low:
        scale = low
    elif target >= over_high:
        scale = high
    else:
        for _ in range(28):
            mid = 0.5 * (low + high)
            if over_at(mid) < target:
                low = mid
            else:
                high = mid
        scale = 0.5 * (low + high)
    return max(0.05, lam * scale), max(0.05, mu * scale)


def parse_correct_score_prices(pool: Optional[Dict]) -> Optional[Dict]:
    """Read Jingcai 比分 decimal prices.

    Named cells use ``s01s00`` for 1-0. ``s-1sh``, ``s-1sd`` and ``s-1sa`` are
    the home, draw, and away "other score" buckets. An empty pool stays None
    so a calculator snapshot that did not request 比分 keeps working.
    """
    if not isinstance(pool, dict) or not pool:
        return None
    if "scores" in pool or "other" in pool:
        scores = pool.get("scores") if isinstance(pool.get("scores"), dict) else {}
        other = pool.get("other") if isinstance(pool.get("other"), dict) else {}
        if len(scores) + len(other) < 2:
            return None
        return {"scores": dict(scores), "other": dict(other)}
    scores: Dict[str, float] = {}
    other: Dict[str, float] = {}
    for key, value in pool.items():
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            continue
        try:
            price = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 1.0:
            continue
        side = _CRS_OTHER.get(str(key).strip().lower())
        if side:
            other[side] = price
            continue
        matched = _CRS_CELL.match(str(key).strip())
        if not matched:
            continue
        scores[f"{int(matched.group(1))}-{int(matched.group(2))}"] = price
    if len(scores) + len(other) < 2:
        return None
    return {"scores": scores, "other": other}


def devig_correct_score(book: Optional[Dict]) -> Optional[Dict]:
    """Turn correct-score decimal prices into a unit distribution.

    The result has ``cells`` for named scorelines and ``other`` for the three
    leftover buckets. Fewer than two prices cannot be de-vigged.
    """
    parsed = parse_correct_score_prices(book)
    if not parsed:
        return None
    labels: List[Tuple[str, str]] = []
    prices: List[float] = []
    for label, price in parsed["scores"].items():
        try:
            number = float(price)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 1.0:
            labels.append(("cell", str(label)))
            prices.append(number)
    for side in ("home", "draw", "away"):
        raw = parsed["other"].get(side)
        if raw is None:
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 1.0:
            labels.append(("other", side))
            prices.append(number)
    if len(prices) < 2:
        return None
    inverse = [1.0 / price for price in prices]
    total = math.fsum(inverse)
    if total <= 0.0 or not math.isfinite(total):
        return None
    cells: Dict[Tuple[int, int], float] = {}
    other: Dict[str, float] = {}
    for (kind, label), weight in zip(labels, inverse):
        probability = weight / total
        if kind == "cell":
            home_goals, away_goals = label.split("-", 1)
            cells[(int(home_goals), int(away_goals))] = probability
        else:
            other[label] = probability
    return {"cells": cells, "other": other}


def blend_matrix_with_correct_score(
    matrix: Dict,
    book: Optional[Dict],
    weight: float,
) -> Dict:
    """Mix a de-vigged 比分 book into the score matrix.

    Named prices land on their cells. Each "other" bucket is spread over the
    unnamed cells of that 1X2 side in proportion to the model. ``weight`` 0
    returns the model matrix unchanged.
    """
    try:
        share = float(weight)
    except (TypeError, ValueError):
        return matrix
    share = min(1.0, max(0.0, share))
    if share <= 0.0 or not book:
        return matrix
    devigged = devig_correct_score(book)
    if not devigged:
        return matrix
    named: Dict[Tuple[int, int], float] = {}
    extra = {"home": 0.0, "draw": 0.0, "away": 0.0}
    for (home_goals, away_goals), probability in devigged["cells"].items():
        if (home_goals, away_goals) in matrix:
            named[(home_goals, away_goals)] = probability
        elif home_goals > away_goals:
            extra["home"] += probability
        elif home_goals == away_goals:
            extra["draw"] += probability
        else:
            extra["away"] += probability
    for side, probability in devigged["other"].items():
        extra[side] = extra.get(side, 0.0) + probability
    market = {cell: 0.0 for cell in matrix}
    for cell, probability in named.items():
        market[cell] = probability

    def _spread(side: str, pool: List[Tuple[int, int]]) -> None:
        mass = extra.get(side) or 0.0
        if mass <= 0.0 or not pool:
            return
        base = [matrix[cell] for cell in pool]
        base_total = math.fsum(base)
        if base_total <= 0.0:
            share_each = mass / len(pool)
            for cell in pool:
                market[cell] += share_each
            return
        for cell, base_probability in zip(pool, base):
            market[cell] += mass * base_probability / base_total

    _spread("home", [cell for cell in matrix if cell[0] > cell[1] and cell not in named])
    _spread("draw", [cell for cell in matrix if cell[0] == cell[1] and cell not in named])
    _spread("away", [cell for cell in matrix if cell[0] < cell[1] and cell not in named])
    market_total = math.fsum(market.values())
    if market_total <= 0.0:
        return matrix
    market = {cell: probability / market_total for cell, probability in market.items()}
    mixed = {
        cell: (1.0 - share) * probability + share * market.get(cell, probability)
        for cell, probability in matrix.items()
    }
    mixed_total = math.fsum(mixed.values()) or 1.0
    return {cell: probability / mixed_total for cell, probability in mixed.items()}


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
    score_rates: Optional[Tuple[float, float, float]] = None,
    score_rho: Optional[float] = None,
    market_correct_scores: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Main pre-match probability entry point.

    The shipped default is v0.9.8. v0.10.0 sets ``use_stacked_draw_corrections``
    false so the only low-score adjustment is the Dixon-Coles rho carried in
    ``base_rho``. In both versions the reported 1X2 is the marginal of the
    score matrix that produces ``top_scores``.

    Opt-in keys (absent on v0.9.8, so the default path is unchanged):

    - ``calibrate_lambda_to_totals`` scales both rates toward the de-vigged
      over/under 2.5 price. It does not run unless that flag is true.
    - ``lambda_scale`` multiplies both rates. 1.0 is a no-op.
    - ``score_matrix_without_draw_inflation`` builds the reported score matrix
      from the Dixon-Coles tau only. ``keep_stacked_1x2`` still takes the
      v0.9.8 1X2 as the target, then reconciles the score matrix to that
      marginal so the reported 1X2, top scores, and over/under are one
      distribution. The reconciliation keeps the matrix's total-goals shape
      when both margins can be hit together.
    - ``correct_score_blend_weight`` mixes a de-vigged 比分 book into the
      score matrix. Weight 0 leaves the matrix alone.
    - ``ignore_market_inputs`` drops the 1X2 market blend, the over/under 2.5
      reweight, totals lambda calibration, and any correct-score blend for
      this call. Absent or false, those inputs follow the settings file.
    """
    settings = dict(SETTINGS)
    if settings_override:
        settings.update(settings_override)
    if settings.get("ignore_market_inputs"):
        market_probs = None
        market_totals = None
        market_correct_scores = None
        settings["market_blend_weight"] = 0.0
        settings["totals_blend_weight"] = 0.0
        settings["calibrate_lambda_to_totals"] = False
        settings["correct_score_blend_weight"] = 0.0
    supplied_home = lam_home
    supplied_away = lam_away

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

    clean_matrix = bool(settings.get("score_matrix_without_draw_inflation", False))
    calibrate = bool(settings.get("calibrate_lambda_to_totals", False))
    try:
        lambda_scale = float(settings.get("lambda_scale", 1.0) or 1.0)
    except (TypeError, ValueError):
        lambda_scale = 1.0
    if not math.isfinite(lambda_scale) or lambda_scale <= 0.0:
        lambda_scale = 1.0
    try:
        cs_weight = float(settings.get("correct_score_blend_weight") or 0.0)
    except (TypeError, ValueError):
        cs_weight = 0.0
    cs_weight = min(1.0, max(0.0, cs_weight))
    keep_stacked = bool(settings.get("keep_stacked_1x2", False))
    totals_preserved: Optional[bool] = None
    # Flags off: the block below is the historical v0.9.8 / v0.10.0 pipeline.
    rate_adjustment = calibrate or abs(lambda_scale - 1.0) > 1e-12
    if not clean_matrix and rate_adjustment and score_rates is None and score_rho is None:
        adjusted_home, adjusted_away = lam_home, lam_away
        if abs(lambda_scale - 1.0) > 1e-12:
            adjusted_home = max(0.05, adjusted_home * lambda_scale)
            adjusted_away = max(0.05, adjusted_away * lambda_scale)
        if calibrate:
            target_over = resolve_over_probability(market_totals)
            try:
                totals_weight = float(settings.get("lambda_totals_weight", 1.0))
            except (TypeError, ValueError):
                totals_weight = 1.0
            if target_over is not None and totals_weight > 0.0:
                adjusted_home, adjusted_away = calibrate_lambdas_to_over(
                    adjusted_home, adjusted_away, rho, target_over, totals_weight
                )
        lam_home, lam_away = adjusted_home, adjusted_away

    stacked_result = None
    if clean_matrix and keep_stacked and stacked:
        stacked_result = predict(
            supplied_home,
            supplied_away,
            context=context,
            market_probs=market_probs,
            elo_home=elo_home,
            elo_away=elo_away,
            stakes=stakes,
            market_totals=market_totals,
            is_deep_favorite=is_deep_favorite,
            settings_override=_settings_without_score_experiments(settings),
            dc_params_applied=dc_params_applied,
            return_intermediate=True,
        )

    if clean_matrix or score_rates is not None or score_rho is not None:
        if score_rates is not None:
            score_lam = max(0.05, float(score_rates[0]))
            score_mu = max(0.05, float(score_rates[1]))
            score_rho_value = float(score_rates[2])
        else:
            score_lam, score_mu = lam_home, lam_away
            score_rho_value = float(score_rho) if score_rho is not None else rho
        if abs(lambda_scale - 1.0) > 1e-12:
            score_lam = max(0.05, score_lam * lambda_scale)
            score_mu = max(0.05, score_mu * lambda_scale)
        if calibrate:
            target_over = resolve_over_probability(market_totals)
            try:
                totals_weight = float(settings.get("lambda_totals_weight", 1.0))
            except (TypeError, ValueError):
                totals_weight = 1.0
            if target_over is not None and totals_weight > 0.0:
                score_lam, score_mu = calibrate_lambdas_to_over(
                    score_lam, score_mu, score_rho_value, target_over, totals_weight
                )
        matrix = score_matrix(score_lam, score_mu, score_rho_value)
        if cs_weight > 0.0:
            matrix = blend_matrix_with_correct_score(matrix, market_correct_scores, cs_weight)
        if stacked_result is not None:
            # Fit to the unrounded stacked marginal. Rounding that marginal is
            # what v0.9.8 reports, so the rounded 1X2 stays on those digits.
            target_matrix: Dict[Tuple[int, int], float] = {}
            for label, probability in stacked_result["intermediate"]["matrix"].items():
                home_goals, away_goals = str(label).split("-", 1)
                target_matrix[(int(home_goals), int(away_goals))] = float(probability)
            matrix, totals_preserved = reconcile_matrix_to_outcomes(
                matrix, outcomes_from_matrix(target_matrix)
            )
            outcomes = outcomes_from_matrix(matrix)
            elo_applied = stacked_result.get("elo_blend") == "applied"
        else:
            outcomes = outcomes_from_matrix(matrix)
            elo_applied = False
        lam_home, lam_away = score_lam, score_mu
        rho = score_rho_value
    else:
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
        if cs_weight > 0.0:
            matrix = blend_matrix_with_correct_score(matrix, market_correct_scores, cs_weight)
        outcomes = outcomes_from_matrix(matrix)

    # Top scores come from the reported score matrix.
    # With keep_stacked_1x2 the 1X2 marginal is the separate stacked call.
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
        if totals_preserved is not None:
            result["intermediate"]["matrix_reconciled"] = True
            result["intermediate"]["totals_shape_preserved"] = bool(totals_preserved)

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
