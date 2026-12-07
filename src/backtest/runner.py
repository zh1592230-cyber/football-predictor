#!/usr/bin/env python3
"""Backtest v0.9.8 reports from the persisted final-score store.

Daily and weekly outputs both call ``run_backtest_for_date``, which reads
``data/results/YYYY-MM-DD.json`` and does not fetch scores itself.
``--sync`` and ``--sync-recent`` ingest local overrides. With
``DATA_SOURCE=auto`` (the default), a set ``FOOTBALL_DATA_API_KEY`` still
reads football-data.org. Without that key, scores are read from sporttery.cn.
``DATA_SOURCE=keys`` skips HTTP when the key is unset. A public source that
cannot be reached is logged and does not discard stored scores.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.data.results_collector import (
    collect_results,
    final_results,
    find_result,
    is_final,
    load_results,
)
from src.runtime_config import FOOTBALL_DATA_KEY_ENV
from src.utils import ensure_dir, get_data_dir, save_json, validate_date


def get_beijing_date(offset_days: int = 0) -> str:
    now = datetime.now(timezone(timedelta(hours=8))) + timedelta(days=offset_days)
    return now.strftime("%Y-%m-%d")


def iso_week_id(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def dates_in_iso_week(week_id: str) -> list[str]:
    try:
        year_text, week_text = week_id.split("-W", 1)
        monday = date.fromisocalendar(int(year_text), int(week_text), 1)
    except (ValueError, AttributeError) as error:
        raise ValueError("week must look like 2026-W49") from error
    return [(monday + timedelta(days=offset)).isoformat() for offset in range(7)]


def recent_dates(lookback: int = 7, end: str | None = None) -> list[str]:
    if lookback < 1 or lookback > 31:
        raise ValueError("lookback must be between 1 and 31")
    last = date.fromisoformat(validate_date(end) if end else get_beijing_date(-1))
    start = last - timedelta(days=lookback - 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(lookback)]


def load_report(date_str: str) -> dict[str, Any] | None:
    path = get_data_dir("reports", f"report_{validate_date(date_str)}.json")
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def evaluate_prediction(pred_item: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    """Compare one stored pre-match distribution with the final score."""
    outcomes = pred_item.get("prediction", {}).get("outcomes", {})
    best = max(outcomes, key=outcomes.get) if outcomes else None
    mapping = {"HOME_TEAM": "home", "AWAY_TEAM": "away", "DRAW": "draw"}
    actual_side = mapping.get(str(actual.get("winner") or ""))
    hit_1x2 = (best == actual_side) if best and actual_side else False
    top_scores = pred_item.get("prediction", {}).get("top_scores", [])
    actual_score = actual.get("score")
    hit_score = any(item[0] == actual_score for item in top_scores[:3]) if top_scores else False
    return {
        "match": pred_item.get("match"),
        "predicted_best": best,
        "predicted_prob": outcomes.get(best) if best else None,
        "actual_score": actual_score,
        "actual_side": actual_side,
        "hit_1x2": hit_1x2,
        "hit_score_top3": hit_score,
        "stakes": pred_item.get("stakes"),
        "confidence": pred_item.get("prediction", {}).get("confidence"),
        "result_source": actual.get("source"),
    }


def run_backtest_for_date(date_str: str) -> dict[str, Any]:
    """Score one report using only the persisted results store."""
    date_str = validate_date(date_str)
    report = load_report(date_str)
    if report is None:
        return {
            "date": date_str,
            "status": "no_report",
            "total_predictions": 0,
            "evaluated": 0,
            "hit_1x2": 0,
            "hit_rate": 0,
            "evaluations": [],
        }

    stored = load_results(date_str)["matches"]
    evaluations: list[dict[str, Any]] = []
    for prediction in report.get("predictions", []):
        match_name = str(prediction.get("match") or "")
        actual = find_result(match_name, stored)
        if actual is None or not is_final(actual):
            evaluations.append(
                {
                    "match": match_name,
                    "status": "not_final" if actual else "no_result_yet",
                    "result_status": None if actual is None else actual.get("status"),
                }
            )
            continue
        evaluations.append(evaluate_prediction(prediction, actual))

    hits = [item for item in evaluations if item.get("hit_1x2") is True]
    evaluated = [item for item in evaluations if "hit_1x2" in item]
    summary = {
        "date": date_str,
        "status": "completed",
        "total_predictions": len(report.get("predictions", [])),
        "evaluated": len(evaluated),
        "hit_1x2": len(hits),
        "hit_score_top3": sum(1 for item in evaluated if item.get("hit_score_top3")),
        "hit_rate": round(len(hits) / len(evaluated), 3) if evaluated else 0,
        "results_file": f"data/results/{date_str}.json",
        "final_results": len(final_results(date_str)),
        "evaluations": evaluations,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    return summary


def write_backtest(summary: dict[str, Any]) -> str:
    path = ensure_dir(get_data_dir("reports")) / f"backtest_{summary['date']}.json"
    save_json(summary, path)
    return str(path)


def _prob_text(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    return f"{value:.1%}"


def update_weekly_summary(week_id: str | None = None) -> dict[str, Any]:
    """Aggregate one ISO week from the same daily backtest function."""
    if week_id is None:
        week_id = iso_week_id(date.fromisoformat(get_beijing_date(-1)))
    days: list[dict[str, Any]] = []
    for day in dates_in_iso_week(week_id):
        collect_results(day, network=False)
        summary = run_backtest_for_date(day)
        if summary["status"] == "no_report":
            continue
        write_backtest(summary)
        days.append(summary)

    evaluated = sum(item["evaluated"] for item in days)
    hits = sum(item["hit_1x2"] for item in days)
    top3 = sum(item.get("hit_score_top3", 0) for item in days)
    rate = hits / evaluated if evaluated else 0
    week_dates = dates_in_iso_week(week_id)
    path = ensure_dir(get_data_dir("reports")) / f"weekly_summary_{week_id}.md"
    lines = [
        f"# 周度回测 {week_id}",
        "",
        f"周期: {week_dates[0]} 至 {week_dates[-1]}（ISO 周，周一至周日）",
        f"生成时间: {datetime.now(timezone.utc).isoformat()}",
        f"终场样本: n={evaluated}",
        f"最高概率结果与终场 1X2 一致: {hits}/{evaluated} ({rate:.1%})",
        f"比分前三覆盖: {top3}/{evaluated}",
        "",
        "分日数字来自 `data/results/` 与当日 `report_*.json`，并写入 `backtest_YYYY-MM-DD.json`。",
        "未完赛、延期、取消的场次不计入终场样本。",
        "",
        "## 分日",
        "",
    ]
    for summary in days:
        if summary["evaluated"]:
            lines.append(
                f"### {summary['date']}  ({summary['hit_1x2']}/{summary['evaluated']} = {summary['hit_rate']:.1%})"
            )
            lines.append("")
            lines.append("| 比赛 | 最高概率结果 | 概率 | 实际比分 | 1X2一致 | 比分前三 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for item in summary["evaluations"]:
                if "hit_1x2" not in item:
                    continue
                lines.append(
                    "| {match} | {best} | {prob} | {score} | {hit} | {top} |".format(
                        match=item.get("match"),
                        best=item.get("predicted_best") or "",
                        prob=_prob_text(item.get("predicted_prob")),
                        score=item.get("actual_score") or "",
                        hit="是" if item.get("hit_1x2") else "否",
                        top="是" if item.get("hit_score_top3") else "否",
                    )
                )
            pending = [item for item in summary["evaluations"] if "hit_1x2" not in item]
            if pending:
                lines.append("")
                lines.append("未计入终场样本:")
                for item in pending:
                    detail = item.get("result_status") or item.get("status")
                    lines.append(f"- {item.get('match')}: {detail}")
            lines.append("")
        else:
            lines.append(f"### {summary['date']}")
            lines.append("")
            lines.append(
                f"预测 {summary['total_predictions']} 场，结果库中没有终场比分。"
            )
            lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "week_id": week_id,
        "path": str(path),
        "evaluated": evaluated,
        "hit_1x2": hits,
        "hit_score_top3": top3,
        "hit_rate": round(rate, 3) if evaluated else 0,
        "days": days,
    }


def sync_dates(dates: list[str], *, network: bool = True) -> dict[str, Any]:
    collections = []
    backtests = []
    for day in dates:
        collections.append(collect_results(day, network=network))
        summary = run_backtest_for_date(day)
        if summary["status"] != "no_report":
            summary["backtest_path"] = write_backtest(summary)
        backtests.append(summary)
    weeks = []
    seen: set[str] = set()
    for day in dates:
        week_id = iso_week_id(date.fromisoformat(day))
        if week_id in seen:
            continue
        seen.add(week_id)
        weeks.append(update_weekly_summary(week_id))
    skipped = any(item["api_status"] == "skipped_missing_key" for item in collections)
    if skipped:
        print(
            f"{FOOTBALL_DATA_KEY_ENV} is unset; football-data.org fetch skipped. "
            "Backtests use data/results."
        )
    if any(item["api_status"] == "fetched_public" for item in collections):
        print("[results] final scores read from sporttery.cn where a score was published.")
    if any(item["api_status"] == "public_unavailable" for item in collections):
        print("[results] sporttery.cn was unreachable. Stored scores and overrides were kept.")
    return {
        "collections": collections,
        "backtests": backtests,
        "weeks": weeks,
        "api_skipped": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect final scores and backtest from data/results")
    parser.add_argument("--date", default=None, help="YYYY-MM-DD")
    parser.add_argument("--sync", action="store_true", help="Ingest results for --date, then backtest")
    parser.add_argument("--sync-recent", action="store_true", help="Sync the lookback ending yesterday")
    parser.add_argument("--weekly", action="store_true", help="Rewrite the ISO week summary from the store")
    parser.add_argument("--week", default=None, help="ISO week id, for example 2026-W49")
    parser.add_argument("--lookback", type=int, default=7)
    parser.add_argument("--no-network", action="store_true", help="Do not call football-data.org")
    args = parser.parse_args(argv)
    network = not args.no_network

    if args.sync_recent:
        payload = sync_dates(recent_dates(args.lookback), network=network)
        print(json.dumps(_public_sync(payload), ensure_ascii=False, indent=2))
        return 0
    if args.sync or (args.date and not args.weekly and not args.week):
        day = validate_date(args.date) if args.date else get_beijing_date(-1)
        payload = sync_dates([day], network=network)
        print(json.dumps(_public_sync(payload), ensure_ascii=False, indent=2))
        return 0
    if args.weekly or args.week:
        week_id = args.week or iso_week_id(date.fromisoformat(get_beijing_date(-1)))
        summary = update_weekly_summary(week_id)
        print(
            f"{summary['path']} n={summary['evaluated']} "
            f"1X2 {summary['hit_1x2']}/{summary['evaluated']}"
        )
        return 0
    day = get_beijing_date(-1)
    payload = sync_dates([day], network=network)
    print(json.dumps(_public_sync(payload), ensure_ascii=False, indent=2))
    return 0


def _public_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop per-match rows from stdout; the JSON files keep them."""
    return {
        "api_skipped": payload["api_skipped"],
        "dates": [
            {
                "date": item["date"],
                "api_status": item["api_status"],
                "final_count": item["final_count"],
            }
            for item in payload["collections"]
        ],
        "backtests": [
            {
                "date": item["date"],
                "status": item["status"],
                "evaluated": item["evaluated"],
                "hit_1x2": item["hit_1x2"],
                "hit_rate": item["hit_rate"],
            }
            for item in payload["backtests"]
        ],
        "weeks": [
            {
                "week_id": item["week_id"],
                "evaluated": item["evaluated"],
                "hit_1x2": item["hit_1x2"],
                "path": item["path"],
            }
            for item in payload["weeks"]
        ],
    }


if __name__ == "__main__":
    sys.exit(main())
