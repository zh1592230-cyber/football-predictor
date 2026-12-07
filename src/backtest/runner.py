#!/usr/bin/env python3
"""
自动回测闭环 (v0.9.7+)
赛后对比预测 vs 真实比分，生成命中率报告，并更新周度总结
"""

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Any, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.data.fixture_collector import FixtureCollector
from src.utils import ensure_dir, get_data_dir


def get_beijing_date(offset_days: int = 0) -> str:
    now = datetime.now(timezone(timedelta(hours=8))) + timedelta(days=offset_days)
    return now.strftime("%Y-%m-%d")


def load_report(date_str: str) -> Optional[Dict]:
    path = get_data_dir("reports", f"report_{date_str}.json")
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def fetch_finished_results(date_str: str) -> Dict[str, Dict]:
    """
    优先读取手动结果文件 data/raw/{date}/results_override.json
    否则尝试 football-data.org FINISHED
    返回 key = "Home vs Away" -> {"score": "2-1", "winner": "HOME_TEAM"|...}
    """
    results = {}
    # 1. 手动覆盖
    override_path = get_data_dir("raw", date_str, "results_override.json")
    if override_path.is_file():
        try:
            with override_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data.get("matches", []):
                key = item.get("match") or f"{item.get('home')} vs {item.get('away')}"
                score = item.get("score", "")
                home_g, away_g = None, None
                if "-" in score:
                    parts = score.split("-")
                    home_g, away_g = int(parts[0]), int(parts[1])
                winner = item.get("winner")
                if not winner and home_g is not None:
                    if home_g > away_g:
                        winner = "HOME_TEAM"
                    elif away_g > home_g:
                        winner = "AWAY_TEAM"
                    else:
                        winner = "DRAW"
                results[key] = {
                    "home": item.get("home"),
                    "away": item.get("away"),
                    "score": score,
                    "home_goals": home_g,
                    "away_goals": away_g,
                    "winner": winner,
                    "competition": item.get("competition"),
                    "source": "override",
                }
            if results:
                return results
        except Exception as e:
            print(f"[backtest] override load failed: {e}")

    # 2. API
    col = FixtureCollector()
    matches = col.get_matches(date_str, date_str, status="FINISHED")
    for m in matches or []:
        home = m["homeTeam"].get("shortName") or m["homeTeam"]["name"]
        away = m["awayTeam"].get("shortName") or m["awayTeam"]["name"]
        score = m.get("score", {}).get("fullTime", {})
        home_goals = score.get("home")
        away_goals = score.get("away")
        if home_goals is None or away_goals is None:
            continue
        winner = m.get("score", {}).get("winner")
        key = f"{home} vs {away}"
        results[key] = {
            "home": home,
            "away": away,
            "score": f"{home_goals}-{away_goals}",
            "home_goals": home_goals,
            "away_goals": away_goals,
            "winner": winner,
            "competition": m.get("competition", {}).get("code"),
            "source": "api",
        }
    return results



def evaluate_prediction(pred_item: Dict, actual: Dict) -> Dict:
    """Compare one stored pre-match distribution with the final score."""
    outcomes = pred_item.get("prediction", {}).get("outcomes", {})
    best = max(outcomes, key=outcomes.get) if outcomes else None
    actual_winner = actual.get("winner")
    mapping = {"HOME_TEAM": "home", "AWAY_TEAM": "away", "DRAW": "draw"}
    actual_side = mapping.get(actual_winner)

    hit_1x2 = (best == actual_side) if best and actual_side else False

    top_scores = pred_item.get("prediction", {}).get("top_scores", [])
    actual_score = actual.get("score")
    hit_score = any(s[0] == actual_score for s in top_scores[:3]) if top_scores else False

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
    }


def run_backtest_for_date(date_str: str) -> Dict[str, Any]:
    report = load_report(date_str)
    if not report:
        return {"date": date_str, "status": "no_report", "evaluations": []}

    results = fetch_finished_results(date_str)
    evaluations = []
    for p in report.get("predictions", []):
        match_name = p.get("match")
        # 尝试匹配
        actual = results.get(match_name)
        if not actual:
            # 模糊一点
            for k, v in results.items():
                if match_name.split(" vs ")[0] in k or match_name.split(" vs ")[-1] in k:
                    actual = v
                    break
        if not actual:
            evaluations.append({
                "match": match_name,
                "status": "no_result_yet",
            })
            continue
        ev = evaluate_prediction(p, actual)
        evaluations.append(ev)

    hits = [e for e in evaluations if e.get("hit_1x2") is True]
    total_evaluated = [e for e in evaluations if "hit_1x2" in e]
    hit_rate = len(hits) / len(total_evaluated) if total_evaluated else 0

    summary = {
        "date": date_str,
        "status": "completed",
        "total_predictions": len(report.get("predictions", [])),
        "evaluated": len(total_evaluated),
        "hit_1x2": len(hits),
        "hit_rate": round(hit_rate, 3),
        "evaluations": evaluations,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    return summary


def update_weekly_summary(week_id: str = None) -> str:
    """生成/更新周度总结 Markdown"""
    if week_id is None:
        now = datetime.now(timezone(timedelta(hours=8)))
        week_id = now.strftime("%Y-W%W")

    # 简单：扫描最近几天的报告并回测
    days = []
    for i in range(7):
        d = get_beijing_date(-i)
        bt = run_backtest_for_date(d)
        if bt.get("status") == "completed" and bt.get("evaluated", 0) > 0:
            days.append(bt)

    total_hit = sum(d["hit_1x2"] for d in days)
    total_eval = sum(d["evaluated"] for d in days)
    overall_rate = total_hit / total_eval if total_eval else 0

    md_path = ensure_dir(get_data_dir("reports")) / f"weekly_summary_{week_id}.md"
    with md_path.open("w", encoding="utf-8") as f:
        f.write(f"# 竞彩赛事前预测模型 周度总结报告\n")
        f.write(f"**周期**: {week_id}  \n")
        f.write(f"**生成时间**: {datetime.now(timezone.utc).isoformat()}  \n")
        f.write(f"**有效回测样本**: n={total_eval}  \n")
        f.write(f"**整体 1X2 命中率**: **{overall_rate:.1%}** ({total_hit}/{total_eval})\n\n")
        f.write("---\n\n")
        f.write("## 分日明细\n\n")
        for d in sorted(days, key=lambda x: x["date"]):
            f.write(f"### {d['date']}  (命中 {d['hit_1x2']}/{d['evaluated']} = {d['hit_rate']:.1%})\n\n")
            f.write("| 比赛 | 最高概率结果 | 概率 | 实际比分 | 1X2命中 | 比分Top3 |\n")
            f.write("|------|--------------|------|----------|---------|----------|\n")
            for e in d.get("evaluations", []):
                if "hit_1x2" not in e:
                    continue
                mark = "✅" if e["hit_1x2"] else "❌"
                score_mark = "✅" if e.get("hit_score_top3") else "❌"
                f.write(f"| {e['match']} | {e.get('predicted_best')} | {e.get('predicted_prob', 0):.1%} | {e.get('actual_score')} | {mark} | {score_mark} |\n")
            f.write("\n")
    return md_path


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=str, default=None)
    parser.add_argument("--weekly", action="store_true")
    args = parser.parse_args()

    if args.weekly:
        path = update_weekly_summary()
        print(f"周度总结已更新: {path}")
    else:
        date = args.date or get_beijing_date(-1)  # 默认昨天
        summary = run_backtest_for_date(date)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        # 保存单日回测
        out = ensure_dir(get_data_dir("reports")) / f"backtest_{date}.json"
        with out.open("w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"已保存: {out}")
