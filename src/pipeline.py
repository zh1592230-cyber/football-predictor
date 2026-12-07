#!/usr/bin/env python3
"""
Pre-match analysis pipeline.

Collects fixtures, prices, recent form, availability notes, and sentiment
placeholders, then scores each match with the v0.9.8 model.

Usage:
  python -m src.pipeline
  python -m src.pipeline --date 2026-12-06
  python -m src.pipeline --date 2026-12-06 --offline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.data.fixture_collector import FixtureCollector
from src.data.form_collector import FormCollector
from src.data.injury_collector import InjuryCollector
from src.data.odds_collector import OddsCollector
from src.data.sentiment_collector import SentimentCollector
from src.notify.pusher import ReportPusher
from src.predict import load_settings, predict
from src.runtime_config import PIPELINE_VERSION, load_project_config
from src.utils import ensure_dir, get_data_dir, validate_date
from src.utils.team_names import match_fixture_to_odds


def get_beijing_date() -> str:
    now = datetime.now(timezone(timedelta(hours=8)))
    return now.strftime("%Y-%m-%d")


def estimate_lambda(
    implied_probs: Dict[str, float],
    form_home: str = "",
    form_away: str = "",
    home_standing: Optional[Dict] = None,
    away_standing: Optional[Dict] = None,
    injury_data: Optional[Dict] = None,
) -> tuple:
    """
    简易λ估算（整改项：自动估算λ）
    基础：市场隐含概率反推 + 近期状态微调 + 伤停粗调
    """
    p_h = implied_probs.get("home", 0.4)
    p_d = implied_probs.get("draw", 0.28)
    p_a = implied_probs.get("away", 0.32)

    base_total = 2.55
    home_adv = 0.18
    lam_h = base_total * (p_h + 0.5 * p_d) + home_adv
    lam_a = base_total * (p_a + 0.5 * p_d) - home_adv * 0.6

    def form_mult(form: str) -> float:
        if not form:
            return 1.0
        mult = 1.0
        for c in form[:5]:
            if c == "W":
                mult *= 1.04
            elif c == "L":
                mult *= 0.96
        return max(0.85, min(1.15, mult))

    lam_h *= form_mult(form_home)
    lam_a *= form_mult(form_away)

    if home_standing and away_standing:
        pos_h = home_standing.get("position", 10)
        pos_a = away_standing.get("position", 10)
        if pos_h < pos_a - 3:
            lam_h *= 1.03
        elif pos_a < pos_h - 3:
            lam_a *= 1.03

    # 伤停粗调：关键缺阵适当降λ
    if injury_data and injury_data.get("status") in ("override", "partial"):
        home_out = len(injury_data.get("home", {}).get("out", []))
        away_out = len(injury_data.get("away", {}).get("out", []))
        home_key = len(injury_data.get("home", {}).get("key_absences", []))
        away_key = len(injury_data.get("away", {}).get("key_absences", []))
        # 每有一个关键缺阵约降 4-6%
        lam_h *= max(0.82, 1.0 - 0.05 * home_key - 0.02 * home_out)
        lam_a *= max(0.82, 1.0 - 0.05 * away_key - 0.02 * away_out)

    return round(max(0.4, lam_h), 3), round(max(0.4, lam_a), 3)


def determine_stakes(form_home: str, form_away: str, injury_data: Optional[Dict] = None) -> str:
    """根据近期状态与伤停粗判战意标签"""
    if injury_data and injury_data.get("status") == "override":
        home_key = len(injury_data.get("home", {}).get("key_absences", []))
        away_key = len(injury_data.get("away", {}).get("key_absences", []))
        if home_key >= 2 or away_key >= 2:
            return "weakened"
    if form_home.startswith("WWW") or form_away.startswith("WWW"):
        return "in_form"
    return "normal"


def _read_json(path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _empty_form() -> Dict[str, Any]:
    return {"home": {"form_string": ""}, "away": {"form_string": ""}}


def run_pipeline(
    target_date: str | None = None,
    save_report: bool = True,
    offline: bool = False,
) -> Dict[str, Any]:
    """Run collection and v0.9.8 scoring for one Beijing calendar date."""
    if target_date is None:
        target_date = get_beijing_date()
    else:
        target_date = validate_date(target_date)

    print(f"=== 赛前分析流水线 v{PIPELINE_VERSION} | 目标日期: {target_date} ===")
    settings = load_settings()
    print(f"模型版本: {settings.get('version')}")
    project_config = None if offline else load_project_config()

    print("\n[1/5] 采集赛程...")
    if offline:
        fixtures = _read_json(get_data_dir("raw", target_date, "fixtures.json"))
        if fixtures is None:
            raise FileNotFoundError(
                f"Offline mode needs data/raw/{target_date}/fixtures.json"
            )
        print(f"  → offline fixtures: {fixtures.get('count', len(fixtures.get('matches', [])))} 场")
    else:
        fixture_col = FixtureCollector(project_config)
        fixtures = fixture_col.collect_today(target_date)
        fixture_path = fixture_col.save(fixtures, target_date)
        print(f"  → {fixtures['count']} 场, 已保存 {fixture_path}")

    print("\n[2/5] 采集赔率...")
    if offline:
        odds_data = _read_json(get_data_dir("raw", target_date, "odds.json"))
        if odds_data is None:
            raise FileNotFoundError(
                f"Offline mode needs data/raw/{target_date}/odds.json"
            )
        print(f"  → offline odds: {len(odds_data.get('matches', []))} 场")
    else:
        odds_col = OddsCollector(project_config)
        odds_data = odds_col.collect_today_major()
        odds_path = odds_col.save(odds_data, target_date)
        print(f"  → {len(odds_data['matches'])} 场赔率, 已保存 {odds_path}")
        snap_path = odds_col.record_snapshot(odds_data, target_date, tag="prematch")
        print(f"  → 赔率快照已记录: {snap_path}")

    print("\n[3/5] 战绩 + 伤停采集 + 模型预测...")
    form_col = None if offline else FormCollector(project_config)
    injury_col = InjuryCollector()
    sentiment_col = SentimentCollector()
    predictions = []
    odds_matches = odds_data.get("matches", [])

    for fx in fixtures.get("matches", [])[:15]:
        home_name = fx["homeTeam"]["name"]
        away_name = fx["awayTeam"]["name"]
        home_short = fx["homeTeam"].get("shortName") or home_name
        away_short = fx["awayTeam"].get("shortName") or away_name
        home_id = fx["homeTeam"]["id"]
        away_id = fx["awayTeam"]["id"]
        comp_code = fx["competition"]["code"]

        matched_odds = match_fixture_to_odds(home_name, away_name, odds_matches)
        if not matched_odds:
            matched_odds = match_fixture_to_odds(home_short, away_short, odds_matches)

        if not matched_odds or not matched_odds.get("implied_probs"):
            print(f"  ✗ 未匹配到赔率: {home_short} vs {away_short}")
            continue

        form_key = f"{home_short}_vs_{away_short}".replace(" ", "")
        if offline:
            form_data = _read_json(get_data_dir("raw", target_date, f"form_{form_key}.json"))
            if form_data is None:
                form_data = _empty_form()
        else:
            assert form_col is not None
            form_data = form_col.collect_for_match(home_id, away_id, competition_code=comp_code)
            form_col.save(form_data, form_key, target_date)

        injury_data = injury_col.collect_for_match(
            home_short, away_short, competition=comp_code,
            match_key=form_key, date_str=target_date,
        )
        injury_col.save(injury_data, form_key, target_date)

        sentiment_path = get_data_dir("raw", target_date, f"sentiment_{form_key}.json")
        sentiment_data = _read_json(sentiment_path) if offline else None
        if sentiment_data is None:
            sentiment_data = sentiment_col.collect_for_match(home_short, away_short)
            sentiment_col.save(sentiment_data, form_key, target_date)

        lam_h, lam_a = estimate_lambda(
            matched_odds["implied_probs"],
            form_data.get("home", {}).get("form_string", ""),
            form_data.get("away", {}).get("form_string", ""),
            form_data.get("home", {}).get("standing"),
            form_data.get("away", {}).get("standing"),
            injury_data=injury_data,
        )
        stakes = determine_stakes(
            form_data.get("home", {}).get("form_string", ""),
            form_data.get("away", {}).get("form_string", ""),
            injury_data,
        )

        market_probs = matched_odds["implied_probs"]
        market_totals = None
        if matched_odds.get("totals", {}).get("over_implied"):
            market_totals = {"over_2.5": matched_odds["totals"]["over_implied"]}

        context = comp_code if comp_code else "domestic"
        pred = predict(
            lam_h, lam_a,
            context=context,
            market_probs=market_probs,
            market_totals=market_totals,
            stakes=stakes,
            settings_override=settings,
        )

        item = {
            "match": f"{home_short} vs {away_short}",
            "competition": comp_code,
            "utcDate": fx.get("utcDate"),
            "lambda": {"home": lam_h, "away": lam_a},
            "market_probs": market_probs,
            "form": {
                "home": form_data.get("home", {}).get("form_string"),
                "away": form_data.get("away", {}).get("form_string"),
            },
            "injury": {
                "status": injury_data.get("status"),
                "impact_summary": injury_data.get("impact_summary"),
                "home_out": len(injury_data.get("home", {}).get("out", [])),
                "away_out": len(injury_data.get("away", {}).get("out", [])),
                "home_key_absences": injury_data.get("home", {}).get("key_absences", []),
                "away_key_absences": injury_data.get("away", {}).get("key_absences", []),
            },
            "sentiment": {
                "status": sentiment_data.get("status"),
                "heat_score": sentiment_data.get("heat_score", 0),
                "sentiment": sentiment_data.get("sentiment"),
            },
            "stakes": stakes,
            "prediction": pred,
        }
        predictions.append(item)
        outcomes = pred["outcomes"]
        print(
            f"  ✓ {item['match']} → "
            f"主{outcomes['home']:.1%} 平{outcomes['draw']:.1%} 客{outcomes['away']:.1%} "
            f"| stakes={stakes} | injury={injury_data.get('status')}"
        )

    print("\n[4/5] 生成报告...")
    report = {
        "date": target_date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_version": settings.get("version"),
        "pipeline_version": PIPELINE_VERSION,
        "offline": offline,
        "fixtures_count": fixtures.get("count", len(fixtures.get("matches", []))),
        "predictions_count": len(predictions),
        "predictions": predictions,
    }

    if save_report:
        report_dir = ensure_dir(get_data_dir("reports"))
        report_path = report_dir / f"report_{target_date}.json"
        with report_path.open("w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print(f"  → JSON报告已保存: {report_path}")

        md_path = report_dir / f"report_{target_date}.md"
        with md_path.open("w", encoding="utf-8") as handle:
            handle.write(f"# 赛前概率报告 {target_date}\n\n")
            handle.write(f"模型版本: **{settings.get('version')}** | 流水线: **v{PIPELINE_VERSION}**  \n")
            handle.write(f"生成时间: {report['generated_at']}\n\n")
            handle.write(f"共分析 **{len(predictions)}** 场\n\n")
            handle.write("本报告只记录赛前概率，供研究复盘。\n\n")
            handle.write("---\n\n")
            for item in predictions:
                out = item["prediction"]["outcomes"]
                handle.write(f"## {item['match']} ({item['competition']})\n\n")
                handle.write(f"- **时间**: {item['utcDate']}\n")
                handle.write(f"- **近期状态**: 主 {item['form']['home']} / 客 {item['form']['away']}\n")
                handle.write(f"- **λ**: {item['lambda']['home']} / {item['lambda']['away']}\n")
                handle.write(f"- **战意标签**: `{item['stakes']}`\n")
                handle.write(
                    f"- **1X2 概率**: 主胜 **{out['home']:.1%}** | "
                    f"平局 **{out['draw']:.1%}** | 客胜 **{out['away']:.1%}**\n"
                )
                handle.write(f"- **置信度**: {item['prediction'].get('confidence', 'n/a')}\n")
                top = item["prediction"].get("top_scores", [])[:3]
                if top:
                    handle.write(
                        "- **比分概率前三**: "
                        + ", ".join(f"{score[0]}({score[1]:.1%})" for score in top)
                        + "\n"
                    )
                injury = item.get("injury", {})
                handle.write(
                    f"- **伤停状态**: {injury.get('status')} — {injury.get('impact_summary', '')}\n"
                )
                if injury.get("home_key_absences") or injury.get("away_key_absences"):
                    handle.write(f"  - 主队关键缺阵: {injury.get('home_key_absences') or '无'}\n")
                    handle.write(f"  - 客队关键缺阵: {injury.get('away_key_absences') or '无'}\n")
                sentiment = item.get("sentiment", {})
                handle.write(
                    f"- **舆情**: status={sentiment.get('status')}, 热度={sentiment.get('heat_score', 0)}\n"
                )
                if sentiment.get("sentiment"):
                    tone = sentiment["sentiment"]
                    handle.write(
                        "  - 正/中/负: "
                        f"{tone.get('positive', 0):.0%} / {tone.get('neutral', 0):.0%} / "
                        f"{tone.get('negative', 0):.0%}\n"
                    )
                handle.write("\n")
        print(f"  → Markdown报告已保存: {md_path}")

    print("\n[5/5] 写入本地报告副本...")
    try:
        pusher = ReportPusher({"enabled": False, "channels": ["local"]})
        push_result = pusher.push(report)
        print(f"  → 本地副本: {push_result.get('local')}")
    except Exception as exc:
        print(f"  → 本地副本跳过: {exc}")

    print("\n=== 流水线完成 ===")
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="赛前分析流水线 v0.9.8")
    parser.add_argument("--date", type=str, default=None, help="目标日期 YYYY-MM-DD")
    parser.add_argument("--no-save", action="store_true", help="不保存报告")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="只读取 data/raw/<date> 下已有赛程和赔率，不访问外部 API",
    )
    args = parser.parse_args(argv)
    run_pipeline(target_date=args.date, save_report=not args.no_save, offline=args.offline)


if __name__ == "__main__":
    main()
