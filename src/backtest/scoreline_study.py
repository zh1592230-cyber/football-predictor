#!/usr/bin/env python3
"""Walk-forward correct-score study and the opt-in v0.11.0-exp settings.

The production default stays v0.9.8. This module only reads it and writes
``configs/MODEL_settings_v0.11.0-exp.json`` plus a metrics report.
"""

from __future__ import annotations

import json
import statistics
from datetime import date
from typing import Any

from src.backtest.scoreline import (
    ablation_table,
    empirical_forecast,
    format_scoreline_table,
    inflation_stages,
    select_configuration,
)
from src.backtest.walkforward import SCORELINE_VARIANTS, walk_forward
from src.config import BASE_DIR
from src.data.public_history import load_historical_matches
from src.data.public_http import PublicSourceError
from src.data.results_collector import find_result, is_final, load_results
from src.fit_dc import default_seasons
from src.model.dixon_coles import match_rates_for_clubs, score_rho_for_fixture
from src.predict import load_settings, predict
from src.utils import save_json

DC_PARAMS = "configs/dc_params_2026-12-07.json"
# The 2026-12-07 walk-forward scored these eight leagues (10318 paired matches).
WALKFORWARD_LEAGUES = ("BL1", "DED", "ELC", "FL1", "PD", "PL", "PPL", "SA")
EXP_PATH = BASE_DIR / "configs" / "MODEL_settings_v0.11.0-exp.json"
REPORT_DIR = BASE_DIR / "data" / "reports"


def _rho_median(params: dict[str, Any]) -> float:
    values = []
    for block in (params.get("leagues") or {}).values():
        if isinstance(block, dict) and isinstance(block.get("rho"), (int, float)):
            values.append(float(block["rho"]))
    if not values:
        return -0.105
    return round(statistics.median(values), 6)


def _latest_scales(choices: list[dict[str, Any]]) -> dict[str, float]:
    latest: dict[str, float] = {}
    ordered = sorted(choices, key=lambda item: (str(item.get("window_start")), str(item.get("league"))))
    for item in ordered:
        league = str(item.get("league") or "")
        if not league:
            continue
        try:
            latest[league] = float(item.get("lambda_scale"))
        except (TypeError, ValueError):
            continue
    return latest


def build_experiment_settings(
    name: str,
    baseline: dict[str, Any],
    scales: dict[str, float],
    fallback_rho: float,
) -> dict[str, Any]:
    """Settings for one opt-in variant. v0.9.8 draw keys stay unless the variant turns them off."""
    settings = dict(baseline)
    settings["version"] = "0.11.0-exp"
    settings["parent"] = str(baseline.get("version") or "0.9.8")
    settings["released"] = "2026-12-09"
    settings["updated"] = "2026-12-09"
    settings["correct_score_blend_weight"] = 0.0
    settings["selected_variant"] = name
    notes = [
        "Opt-in research settings. Production remains v0.9.8 until this file is selected with FOOTBALL_MODEL_SETTINGS or model.settings_file.",
        f"Walk-forward selection chose {name} by scoreline log-loss among variants whose 1X2 Brier, log-loss, and RPS were not worse than v0.9.8.",
        "When keep_stacked_1x2 is true, the score matrix is reconciled to the v0.9.8 1X2. Iterative proportional fitting keeps the market-calibrated total-goals distribution when both margins can be hit. Otherwise the three result blocks are rescaled so the 1X2 is exact.",
        "dc_params_file is loaded for the daily score matrix even while stacked draw corrections stay on. Both clubs in one league use that rho. A cross-league match uses the mean of the two domestic rhos, or the one club that resolves. fallback_rho is only for a club pair that is not in the file. Attack rates are not mixed across leagues.",
        "correct_score_blend_weight is 0. Jingcai 比分 prices can be blended when a future snapshot contains them. They are not in the historical walk-forward.",
        "These are research probabilities. They are not a recommendation.",
    ]
    uses_dc = name in {
        "dc",
        "blend",
        "dc_lambda_cal",
        "dc_league_scale",
        "dc_league_scale_cal",
        "clean_market_lambda",
        "clean_market_lambda_cal",
        "hybrid_dc",
        "hybrid_dc_cal",
        "hybrid_dc_scale",
        "hybrid_clean_cal",
    }
    uses_scale = name in {"dc_league_scale", "dc_league_scale_cal", "hybrid_dc_scale"}
    calibrates = name in {
        "v098_lambda_cal",
        "v098_lambda_cal_reweight",
        "dc_lambda_cal",
        "dc_league_scale_cal",
        "clean_market_lambda_cal",
        "hybrid_dc_cal",
        "hybrid_clean_cal",
    }
    clean = name not in {"v098_lambda_cal", "v098_lambda_cal_reweight"}
    keep_stacked = name.startswith("hybrid_")
    if name == "v098_lambda_cal":
        settings["totals_blend_weight"] = 0.0
    if calibrates:
        settings["calibrate_lambda_to_totals"] = True
        settings["lambda_totals_weight"] = 1.0
    if clean:
        settings["score_matrix_without_draw_inflation"] = True
        settings["keep_stacked_1x2"] = keep_stacked
    if name in {"dc", "blend", "dc_lambda_cal", "dc_league_scale", "dc_league_scale_cal", "hybrid_dc", "hybrid_dc_cal", "hybrid_dc_scale"}:
        settings["score_matrix_source"] = "dixon_coles"
    if name in {"clean_market_lambda", "clean_market_lambda_cal", "hybrid_clean_cal"}:
        settings["score_matrix_source"] = "market_lambda_dc_rho"
    if uses_dc:
        settings["dc_params_file"] = DC_PARAMS
        settings["fallback_rho"] = fallback_rho
    if uses_scale and scales:
        settings["lambda_scale_by_league"] = {**scales, "default": round(statistics.median(scales.values()), 4)}
        settings["lambda_scale"] = settings["lambda_scale_by_league"]["default"]
    if not keep_stacked and clean and name not in {"v098_lambda_cal", "v098_lambda_cal_reweight"}:
        settings["use_stacked_draw_corrections"] = False
        settings["common_score_strength"] = 0.0
        settings["totals_blend_weight"] = 0.0
        settings["market_blend_weight"] = 0.0
        settings["elo_blend_weight"] = 0.0
        settings["draw_protect"] = 1.0
        settings["upset_floor"] = 0.0
        settings["league_draw_boost"] = {}
    settings["summary"] = (
        "Opt-in scoreline experiment. The reported score matrix does not stack the v0.9.8 draw corrections "
        "when score_matrix_without_draw_inflation is true. When keep_stacked_1x2 is true the matrix is "
        "reconciled to that 1X2, keeping the market-calibrated total-goals shape when both margins fit."
    )
    settings["notes"] = notes
    return settings


def _scale_for(settings: dict[str, Any], context: str) -> dict[str, Any]:
    table = settings.get("lambda_scale_by_league")
    if not isinstance(table, dict) or not table:
        return settings
    folded = {str(key).casefold(): value for key, value in table.items()}
    chosen = folded.get(str(context).casefold(), folded.get("default", settings.get("lambda_scale", 1.0)))
    cloned = dict(settings)
    cloned["lambda_scale"] = chosen
    return cloned


def _replay(
    item: dict[str, Any],
    settings: dict[str, Any],
    params: dict[str, Any] | None,
) -> dict[str, Any]:
    context = str(item.get("competition") or "domestic")
    lam = item.get("lambda") or {}
    elo = item.get("elo") or {}
    kwargs: dict[str, Any] = {}
    if elo.get("home") is not None and elo.get("away") is not None:
        kwargs["elo_home"] = elo["home"]
        kwargs["elo_away"] = elo["away"]
    source = str(settings.get("score_matrix_source") or "")
    home, _, away = str(item.get("match") or "").partition(" vs ")
    looked = None
    if params and source:
        looked = match_rates_for_clubs(params, context, [home], [away])
    score_rates = looked if source == "dixon_coles" and looked is not None else None
    resolved_rho = None
    resolved_source = None
    if source:
        resolved_rho, resolved_source = score_rho_for_fixture(
            params,
            context,
            [home],
            [away],
            settings.get("fallback_rho", settings.get("base_rho")),
        )
    if str(settings.get("selected_variant") or "") == "blend" and looked is not None and isinstance(params, dict):
        home_name, _, away_name = str(item.get("match") or "").partition(" vs ")
        weight = 0.5
        for league_name, block in (params.get("leagues") or {}).items():
            if not isinstance(block, dict):
                continue
            if match_rates_for_clubs(params, str(league_name), [home_name], [away_name]) is None:
                continue
            try:
                weight = min(1.0, max(0.0, float(block.get("lambda_blend_market_weight", 0.5))))
            except (TypeError, ValueError):
                weight = 0.5
            break
        score_rates = (
            weight * float(lam.get("home")) + (1.0 - weight) * looked[0],
            weight * float(lam.get("away")) + (1.0 - weight) * looked[1],
            looked[2],
        )
    score_rho = None
    if source == "dixon_coles" and looked is None:
        score_rho = resolved_rho
    elif source == "market_lambda_dc_rho":
        score_rho = resolved_rho
    dc_applied = bool(score_rates is not None or (resolved_source not in {None, "fallback"}))
    result = predict(
        float(lam.get("home")),
        float(lam.get("away")),
        context=context,
        market_probs=item.get("market_probs"),
        market_totals=item.get("market_totals"),
        stakes=str(item.get("stakes") or "normal"),
        settings_override=_scale_for(settings, context),
        score_rates=score_rates,
        score_rho=score_rho,
        market_correct_scores=item.get("correct_score"),
        return_intermediate=True,
        dc_params_applied=dc_applied,
        **kwargs,
    )
    if resolved_source:
        result["score_rho_source"] = resolved_source
    return result


def _goals(actual: dict[str, Any]) -> tuple[int, int] | None:
    home_goals = actual.get("home_goals")
    away_goals = actual.get("away_goals")
    if isinstance(home_goals, bool) or isinstance(away_goals, bool):
        return None
    if not isinstance(home_goals, int) or not isinstance(away_goals, int):
        return None
    return home_goals, away_goals


def _parse_day(value: Any) -> date | None:
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _top_parts(entry: Any) -> tuple[str, float | None]:
    """Label and probability from a list pair or a ``{"score", "probability"}`` object."""
    label = ""
    raw: Any = None
    if isinstance(entry, dict):
        label = str(entry.get("score") or "")
        raw = entry.get("probability", entry.get("prob"))
    elif isinstance(entry, (list, tuple)) and entry:
        label = str(entry[0])
        raw = entry[1] if len(entry) > 1 else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return label, None
    number = float(raw)
    if number != number:
        return label, None
    return label, number


def _closing_row(item: dict[str, Any], history_rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """football-data.co.uk row for this fixture, used only for the closing total."""
    from src.utils.team_names import teams_match

    home, _, away = str(item.get("match") or "").partition(" vs ")
    if not home or not away:
        return None
    kick = _parse_day(item.get("utcDate"))
    best: tuple[int, dict[str, Any]] | None = None
    for row in history_rows:
        if not teams_match(home, str(row.get("home") or "")) or not teams_match(away, str(row.get("away") or "")):
            continue
        played = _parse_day(row.get("date"))
        distance = 99 if kick is None or played is None else abs((played - kick).days)
        if distance > 2:
            continue
        if best is None or distance < best[0]:
            best = (distance, row)
    return None if best is None else best[1]


def _joined_totals(item: dict[str, Any], history_row: dict[str, Any] | None) -> dict[str, Any] | None:
    stored = item.get("market_totals")
    if isinstance(stored, dict) and (stored.get("over_2.5") is not None or stored.get("over_odds") is not None):
        return stored
    if not isinstance(history_row, dict):
        return None
    prices = history_row.get("closing_totals_odds")
    if not isinstance(prices, dict):
        return None
    over = prices.get("over")
    under = prices.get("under")
    if over is None or under is None:
        return None
    return {"over_odds": over, "under_odds": under}


def score_forward_samples(
    history_rows: list[dict[str, Any]],
    variant_settings: dict[str, dict[str, Any]],
    params: dict[str, Any] | None,
    scales: dict[str, float],
) -> dict[str, Any]:
    """Replay stored pre-match inputs. No parameter is fit on these results.

    The stored Jingcai reports do not keep total-goals prices. Closing
    over/under 2.5 from football-data.co.uk is joined on the club names and
    a kickoff within two days, which is the same public total used in the
    walk-forward. Dixon-Coles rates still come from the frozen params file.
    """
    from src.backtest.scoreline import ScorelineBatch, market_over_probability, matrix_from_labels

    batch = ScorelineBatch(SCORELINE_VARIANTS)
    compared = 0
    max_gap = 0.0
    used = 0
    joined_totals = 0
    issued_top1 = 0
    issued_top3 = 0
    versions: dict[str, int] = {}
    core_rows = [row for row in history_rows if str(row.get("league") or "") in WALKFORWARD_LEAGUES]
    reports = sorted(REPORT_DIR.glob("report_20*.json"))
    for path in reports:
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
        version = str(report.get("model_version") or "0.9.8")
        for item in report.get("predictions") or []:
            if not isinstance(item, dict):
                continue
            actual = find_result(str(item.get("match") or ""), stored)
            if actual is None or not is_final(actual):
                continue
            goals = _goals(actual)
            if goals is None:
                continue
            home_goals, away_goals = goals
            used += 1
            versions[version] = versions.get(version, 0) + 1
            history_row = _closing_row(item, history_rows)
            totals = _joined_totals(item, history_row)
            if totals is not None:
                joined_totals += 1
            replay_item = dict(item)
            replay_item["market_totals"] = totals
            market = item.get("market_probs") if isinstance(item.get("market_probs"), dict) else None
            over = None
            if isinstance(totals, dict):
                if isinstance(totals.get("over_2.5"), (int, float)) and not isinstance(totals.get("over_2.5"), bool):
                    over = float(totals["over_2.5"])
                else:
                    over = market_over_probability({"closing_totals_odds": {"over": totals.get("over_odds"), "under": totals.get("under_odds")}})
            batch.add_market(market, over, home_goals, away_goals)
            league = str(item.get("competition") or "")
            before = [
                row for row in core_rows
                if str(row.get("date") or "") < day and str(row.get("league") or "") == league
            ]
            if len(before) < 30:
                before = [row for row in core_rows if str(row.get("date") or "") < day]
            batch.add_naive(empirical_forecast(before), home_goals, away_goals)
            stored_top = (item.get("prediction") or {}).get("top_scores") or []
            actual_label = f"{home_goals}-{away_goals}"
            labels = [_top_parts(entry)[0] for entry in stored_top]
            labels = [label for label in labels if label]
            if labels and labels[0] == actual_label:
                issued_top1 += 1
            if actual_label in labels[:3]:
                issued_top3 += 1
            for name, settings in variant_settings.items():
                if name in {"market", "naive"}:
                    continue
                result = _replay(replay_item, settings, params)
                matrix = matrix_from_labels(result["intermediate"]["matrix"])
                batch.add_model(name, result["outcomes"], matrix, home_goals, away_goals)
            current = _replay(replay_item, variant_settings["v098"], params)
            stored_label, stored_prob = _top_parts(stored_top[0]) if stored_top else ("", None)
            replay_top = current.get("top_scores") or []
            replay_label, replay_prob = _top_parts(replay_top[0]) if replay_top else ("", None)
            if stored_label and stored_label == replay_label:
                compared += 1
                if stored_prob is not None and replay_prob is not None:
                    max_gap = max(max_gap, abs(stored_prob - replay_prob))
    return {
        "metrics": batch.summary(),
        "n_matches": used,
        "joined_closing_totals": joined_totals,
        "issued_top1": None if used == 0 else round(issued_top1 / used, 6),
        "issued_top3": None if used == 0 else round(issued_top3 / used, 6),
        "issued_versions": versions,
        "replay_top_score_matches": compared,
        "max_abs_top_score_gap": round(max_gap, 6),
        "dc_params_file": DC_PARAMS,
        "dc_params_overlap_note": (
            "Stored reports do not keep the Jingcai total-goals price. "
            "Forward over/under prices are the football-data.co.uk closing 2.5 line joined on club names "
            "when the dates are within two days. "
            "Dixon-Coles rho comes from configs/dc_params_2026-12-07.json, whose samples end between "
            "2026-11-29 and 2026-12-03. Those rates are not a pure holdout for matches on or before that end date. "
            "The walk-forward table is the selection sample. "
            "A match whose clubs share one league block uses that block's rho. "
            "A cross-league match uses the mean of the two domestic rhos, or the one club that resolves. "
            "fallback_rho is used only when neither club is in the file. "
            "Attack rates are not mixed across leagues, so the score matrix otherwise keeps the stored lambda."
        ),
        "lambda_scales_applied": scales,
    }


def diagnose_totals(report_path: str, settings: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads((BASE_DIR / report_path).read_text(encoding="utf-8"))
    champions = [
        item for item in payload.get("predictions") or []
        if item.get("competition") == "欧冠" and isinstance(item.get("market_totals"), dict)
    ]
    stages = []
    for item in champions:
        elo = item.get("elo") or {}
        stages.append(
            {
                "match": item.get("match"),
                "lambda": item.get("lambda"),
                "market_over_2_5": item["market_totals"].get("over_2.5"),
                "reported_over_2_5": (item.get("prediction") or {}).get("totals", {}).get("over_2_5"),
                "stages": inflation_stages(
                    float(item["lambda"]["home"]),
                    float(item["lambda"]["away"]),
                    str(item.get("competition") or "欧冠"),
                    item.get("market_probs"),
                    item.get("market_totals"),
                    elo.get("home"),
                    elo.get("away"),
                    settings,
                ),
            }
        )
    return {
        "n_champions_league": len(champions),
        "matches": stages,
        "ablation": ablation_table(champions, settings),
        "mechanism": [
            "estimate_lambda uses a fixed base total of 2.55 and the 1X2 prices only. Market over/under never enters that function.",
            "Public mode does have a de-vigged over 2.5 at predict time: sporttery total-goals prices become over_implied, then market_totals_from_odds stores over_2.5, and the pipeline passes that dict into predict.",
            "totals_blend_weight rescales score-matrix cells. It does not change lambda. The ratio is clamped to [0.5, 1.8] and mixed with weight 0.27, and this step runs before the draw alignment.",
            "draw_protect multiplies the draw probability. align_matrix_to_outcomes then scales every draw cell, including 0-0 and 1-1, up to that probability. That puts mass back on low scores and pulls over 2.5 down.",
            "base_rho -0.105 raises the Dixon-Coles factors on 0-0 and 1-1. The common-score prior multiplies 1-1 by 1.35 and 0-0 by 1.20 before the alignment.",
            "league_draw_boost has no 欧冠 key, so that multiplier is 1.0 on these fixtures. The continental 1.07 entry is not used.",
            "The fixed Elo draw of 0.24 is blended at elo_blend_weight 0.16 when both ratings exist, which on a near-even tie adds another draw push before draw_protect.",
        ],
    }


def _fmt_stage_table(diagnosis: dict[str, Any]) -> str:
    lines = [
        "| Stage | mean over 2.5 | mean P(1-1) | mean P(0-0) |",
        "| --- | ---: | ---: | ---: |",
    ]
    buckets: dict[str, list[dict[str, Any]]] = {}
    for match in diagnosis["matches"]:
        for stage in match["stages"]:
            if "over_2_5" not in stage:
                continue
            buckets.setdefault(stage["stage"], []).append(stage)
    for name, rows in buckets.items():
        over = sum(row["over_2_5"] for row in rows) / len(rows)
        p11 = sum(row["p_1_1"] for row in rows) / len(rows)
        p00 = sum(row["p_0_0"] for row in rows) / len(rows)
        lines.append(f"| {name} | {over:.4f} | {p11:.4f} | {p00:.4f} |")
    market = [
        float(match["market_over_2_5"])
        for match in diagnosis["matches"]
        if isinstance(match.get("market_over_2_5"), (int, float))
    ]
    if market:
        lines.append("")
        lines.append(
            f"Mean market over 2.5 on these {len(market)} Champions League fixtures: {sum(market) / len(market):.4f}."
        )
    lines.append("")
    lines.append("| Ablation | mean over 2.5 | mean P(1-1) | mean P(0-0) |")
    lines.append("| --- | ---: | ---: | ---: |")
    for row in diagnosis["ablation"]:
        lines.append(
            f"| {row['variant']} | {row['mean_over_2_5']} | {row['mean_p_1_1']} | {row['mean_p_0_0']} |"
        )
    return "\n".join(lines)


def _metric_cell(row: dict[str, Any] | None, key: str) -> str:
    value = None if not isinstance(row, dict) else row.get(key)
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def _revision_lines(payload: dict[str, Any]) -> list[str]:
    """Method note and the pre-reconciliation comparison, when that file is present."""
    lines = [
        "## One distribution",
        "",
        "Hybrid variants keep the v0.9.8 1X2 as the target and move the score matrix onto that marginal. "
        "The adjustment is iterative proportional fitting: each score is scaled by a factor for its result "
        "and a factor for its total goals. That is the smallest change, in Kullback-Leibler divergence, "
        "that hits both margins. The market-calibrated total-goals shape, including over/under 2.5, stays "
        "put when the target draw fits inside the even-total bins. Extra draw probability is taken from "
        "the home and away cells that share a total with a draw, so 0-0, which is the entire 0-goal bin, "
        "does not move. Scaling the three result blocks instead would keep the conditional scoreline given "
        "the result and would put the extra draw mass on 0-0 and 1-1, pulling over 2.5 off the market total. "
        "When the draw target cannot fit, the last step matches the 1X2 exactly and lets the total-goals shape move.",
        "",
        "Per-league rho is loaded whenever the settings name a Dixon-Coles file, including when stacked draw "
        "corrections stay on. Both clubs in one league use that league's rho. A cross-league fixture uses the "
        "mean of the two clubs' domestic rhos. A club fit in more than one league uses the block with the "
        "latest sample end. One resolved club uses that rho. `fallback_rho` remains only when neither club "
        "is in the file. Attack and defence rates are not averaged across leagues.",
        "",
    ]
    previous_path = REPORT_DIR / "scoreline_2026-12-09.json"
    if not previous_path.is_file():
        return lines
    try:
        previous = json.loads(previous_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return lines
    if not isinstance(previous, dict):
        return lines
    lines.extend(
        [
            "## Before and after",
            "",
            "Before is the 2026-12-09 study, when a hybrid score matrix was not fit to the reported 1X2. "
            "After is this run. These are research scores, not a recommendation. "
            "The earlier walk-forward scored 10395 rows through 2026-12-07. "
            "This run reads the current football-data.co.uk files and scores through 2026-12-09, "
            "so v0.9.8 and the naive baseline move with the extra rows. "
            "The hybrid scoreline change on top of that sample shift is the reconciliation.",
            "",
            "| Sample | Stage | Variant | n | top3 | scoreline log-loss | mean predicted goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    samples = (
        ("Walk-forward", (previous.get("walk_forward") or {}), payload.get("walk_forward") or {}),
        ("Forward", ((previous.get("forward") or {}).get("metrics") or {}), (payload.get("forward") or {}).get("metrics") or {}),
    )
    labels = {"naive": "Naive historical top scores", "v098": "v0.9.8", "hybrid_clean_cal": "hybrid_clean_cal"}
    for sample, before, after in samples:
        for stage, table in (("before", before), ("after", after)):
            for name, label in labels.items():
                row = table.get(name) if isinstance(table, dict) else None
                lines.append(
                    "| {sample} | {stage} | {label} | {n} | {top3} | {ll} | {goals} | {brier} | {log_loss} | {rps} |".format(
                        sample=sample,
                        stage=stage,
                        label=label,
                        n=_metric_cell(row, "n"),
                        top3=_metric_cell(row, "top3"),
                        ll=_metric_cell(row, "scoreline_log_loss"),
                        goals=_metric_cell(row, "mean_predicted_goals"),
                        brier=_metric_cell(row, "brier"),
                        log_loss=_metric_cell(row, "log_loss"),
                        rps=_metric_cell(row, "rps"),
                    )
                )
    lines.append("")
    return lines


def write_study(payload: dict[str, Any]) -> tuple[str, str]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    day = str(payload.get("generated_at") or "")[:10] or date.today().isoformat()
    json_path = REPORT_DIR / f"scoreline_{day}.json"
    md_path = REPORT_DIR / f"scoreline_{day}.md"
    save_json(payload, json_path)
    walk = payload["walk_forward"]
    forward = payload["forward"]
    chosen = payload.get("selected_variant")
    lines = [
        f"# Correct-score walk-forward {day}",
        "",
        "Research probabilities only. Production default remains v0.9.8.",
        "",
        f"Selected opt-in variant: `{chosen}`.",
        f"Settings file: `{payload.get('settings_file')}`.",
        "",
    ]
    lines.extend(_revision_lines(payload))
    lines.append("## Why the total-goals blend does not move lambda")
    lines.append("")
    for sentence in payload["diagnosis"]["mechanism"]:
        lines.append(f"- {sentence}")
    lines.append("")
    lines.append(
        f"Champions League fixtures in the 2026-12-09 report: n={payload['diagnosis']['n_champions_league']}."
    )
    lines.append("")
    lines.append(_fmt_stage_table(payload["diagnosis"]))
    lines.append("")
    lines.append("## Walk-forward")
    lines.append("")
    lines.append(
        f"Leagues: {', '.join(payload.get('history', {}).get('leagues') or [])}. "
        f"Matches in those files: {payload.get('history', {}).get('n_matches')}. "
        f"Paired out-of-sample rows are the n column. "
        f"Scored dates: {payload.get('history', {}).get('scored_start')} .. {payload.get('history', {}).get('scored_end')}."
    )
    lines.append("")
    lines.append(format_scoreline_table(walk, SCORELINE_VARIANTS))
    lines.append("")
    lines.append("## Settled forward samples")
    lines.append("")
    lines.append(forward.get("dc_params_overlap_note") or "")
    lines.append("")
    lines.append(
        f"Settled matches: {forward.get('n_matches')}. "
        f"Issued score labels, from the stored top scores across model versions {forward.get('issued_versions')}: "
        f"top1 {forward.get('issued_top1')}, top3 {forward.get('issued_top3')}. "
        f"Closing totals joined from football-data.co.uk: {forward.get('joined_closing_totals')}. "
        f"A v0.9.8 replay of the stored lambdas matched the stored top-score label on "
        f"{forward.get('replay_top_score_matches')} matches "
        f"(max absolute probability gap {forward.get('max_abs_top_score_gap')}). "
        "The replay gap is expected where the stored report used an earlier settings file."
    )
    lines.append("")
    lines.append(format_scoreline_table(forward.get("metrics") or {}, SCORELINE_VARIANTS))
    lines.append("")
    lines.append("## Later, once about 200 forward samples exist")
    lines.append("")
    lines.append(payload.get("later") or "")
    lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return str(json_path), str(md_path)


def run_study() -> dict[str, Any]:
    import os
    from datetime import datetime, timezone

    os.environ["FOOTBALL_WALKFORWARD_PROGRESS"] = "1"

    baseline = load_settings(str(BASE_DIR / "configs" / "MODEL_settings_v0.9.8.json"))
    diagnosis = diagnose_totals("data/reports/report_2026-12-09.json", baseline)
    try:
        history = load_historical_matches(seasons=default_seasons())
    except (PublicSourceError, OSError) as exc:
        raise SystemExit(f"football-data.co.uk unreachable: {exc}") from exc
    all_matches = history.get("matches") or []
    matches = [row for row in all_matches if str(row.get("league") or "") in WALKFORWARD_LEAGUES]
    report = walk_forward(matches)
    metrics = report["metrics"]["scoreline"]
    chosen = select_configuration(metrics)
    scales = _latest_scales(report.get("lambda_scales") or [])
    try:
        params = json.loads((BASE_DIR / DC_PARAMS).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        params = None
    fallback_rho = _rho_median(params or {})
    variant_settings = {
        name: build_experiment_settings(name, baseline, scales, fallback_rho)
        for name in SCORELINE_VARIANTS
        if name not in {"market", "naive"}
    }
    variant_settings["v098"] = dict(baseline)
    if chosen:
        settings = variant_settings[chosen]
        save_json(settings, EXP_PATH)
        settings_file = str(EXP_PATH.relative_to(BASE_DIR))
    else:
        settings_file = None
    forward = score_forward_samples(all_matches, variant_settings, params, scales)
    dates = [
        str(row.get("date"))
        for row in report.get("predictions") or []
        if row.get("v098") and row.get("dc") and row.get("market") and row.get("blend")
    ]
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "selected_variant": chosen,
        "settings_file": settings_file,
        "selection_rule": "minimum scoreline log-loss subject to 1X2 Brier, log-loss, and RPS not worse than v0.9.8",
        "diagnosis": diagnosis,
        "walk_forward": metrics,
        "lambda_scales": scales,
        "forward": forward,
        "history": {
            "source": history.get("source"),
            "n_matches": len(matches),
            "n_matches_all_files": history.get("match_count"),
            "leagues": list(WALKFORWARD_LEAGUES),
            "seasons": list(default_seasons()),
            "download_errors": len(history.get("errors") or []),
            "scored_start": min(dates) if dates else None,
            "scored_end": max(dates) if dates else None,
            "paired_n": len(dates),
        },
        "later": (
            "Do not make the opt-in file the default from the 34 settled reports alone. "
            "Keep v0.9.8 until a later walk-forward, refit only on matches before each window, "
            "still prefers an opt-in file on scoreline log-loss without a worse 1X2 Brier, log-loss, or RPS, "
            "and the forward sample is large enough to show the same direction. "
            "The Jingcai 比分 blend cannot be judged on the football-data.co.uk history. "
            "Revisit that weight when about 200 settled forward samples have stored 比分 prices. "
            "Until then leave correct_score_blend_weight at 0."
        ),
    }
    # The per-match predictions are not part of the saved study file.
    json_path, md_path = write_study(payload)
    payload["wrote"] = {"json": json_path, "markdown": md_path}
    return payload


def main() -> int:
    payload = run_study()
    print(format_scoreline_table(payload["walk_forward"], SCORELINE_VARIANTS))
    print("selected", payload.get("selected_variant"))
    print("wrote", payload.get("wrote"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
