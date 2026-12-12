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
from pathlib import Path
from typing import Any, Dict, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.config import BASE_DIR
from src.daily_slot import current_run_started_at, keep_existing_run, parse_run_started
from src.data.fixture_collector import FixtureCollector
from src.data.form_collector import FormCollector
from src.data.injury_collector import InjuryCollector
from src.data.manual_import import (
    classify_odds_row,
    lambda_adjustment_cap,
    load_manual_slate,
    merge_manual_lowest,
)
from src.data.odds_collector import OddsCollector, OddsSourceError
from src.data.public_http import PublicSourceError
from src.data.sentiment_collector import SentimentCollector
from src.data.jingcai_scope import (
    REASON_EMPTY,
    REASON_UNAVAILABLE,
    empty_jingcai_scope,
    jingcai_only_enabled,
    restrict_daily_fixtures,
)
from src.data.source_select import configured_data_source, resolve_pipeline_source
from src.model.dixon_coles import match_rates, match_rates_for_clubs, score_rho_for_fixture
from src.notify.pusher import ReportPusher
from src.predict import load_settings, predict
from src.runtime_config import (
    PIPELINE_VERSION,
    RELEASE_VERSION,
    git_short_sha,
    load_project_config,
    warn_if_code_older_than_config,
)
from src.utils import ensure_dir, get_data_dir, validate_date
from src.utils.team_names import teams_match

_EMPTY_PUBLIC = (
    "Daily run is Jingcai-only and needs a fresh Jingcai slate or snapshot. "
    "公开来源未读到，且没有未过期的竞彩快照，本份报告没有新的概率。"
    "不预测非竞彩联赛场次。\n\n"
    "云主机（包括 GitHub Actions）访问 sporttery.cn 时，经常得到 HTTP 567，读不到在售计算器。"
    "仓库里如果没有 36 小时内的 data/public/jingcai_calculator.json，公开来源这边就没有场次。\n\n"
    "请在能打开竞彩网的电脑上（例如中国大陆的本机）执行：\n\n"
    "```bash\n"
    "python scripts/refresh_jingcai_snapshot.py --commit --push\n"
    "```\n\n"
    "Windows 可以用 `py scripts/refresh_jingcai_snapshot.py --commit --push`。"
    "脚本只用 Python 标准库。写完后重新运行 `python -m src.pipeline`。\n"
)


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


def apply_explicit_lambda(
    lam_home: float,
    lam_away: float,
    injury_data: Optional[Dict],
    cap: float,
) -> tuple[float, float, Optional[Dict[str, Any]]]:
    """Apply a provenance-backed numeric λ adjustment and cap its magnitude."""
    if not isinstance(injury_data, dict):
        return lam_home, lam_away, None
    note = injury_data.get("lambda_adjustment")
    if not isinstance(note, dict) or "home" not in note or "away" not in note:
        return lam_home, lam_away, None
    try:
        requested_home = float(note["home"])
        requested_away = float(note["away"])
    except (TypeError, ValueError):
        return lam_home, lam_away, None
    applied_home = max(-cap, min(cap, requested_home))
    applied_away = max(-cap, min(cap, requested_away))
    final_home = round(max(0.4, lam_home + applied_home), 3)
    final_away = round(max(0.4, lam_away + applied_away), 3)
    return final_home, final_away, {
        "requested": {"home": requested_home, "away": requested_away},
        "applied_delta": {"home": round(applied_home, 3), "away": round(applied_away, 3)},
        "cap": cap,
        "capped": applied_home != requested_home or applied_away != requested_away,
        "source": note.get("source") or injury_data.get("source"),
        "captured_at": note.get("captured_at") or injury_data.get("captured_at"),
        "lambda_before": {"home": lam_home, "away": lam_away},
        "lambda_after": {"home": final_home, "away": final_away},
    }


def resolve_max_fixtures(project_config: Optional[Dict[str, Any]], override: Optional[int] = None) -> Optional[int]:
    """Positive cap, or None when every scheduled fixture should be scored."""
    if override is not None:
        if isinstance(override, bool) or not isinstance(override, int) or override < 1:
            raise ValueError("max_fixtures must be a positive integer")
        return override
    config = project_config if project_config is not None else load_project_config()
    pipeline_cfg = config.get("pipeline") if isinstance(config, dict) else None
    if not isinstance(pipeline_cfg, dict) or "max_fixtures" not in pipeline_cfg:
        return None
    raw = pipeline_cfg.get("max_fixtures")
    if raw in (None, ""):
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError("pipeline.max_fixtures must be a positive integer or null")
    return raw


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


def _price_pair(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= 1:
        return None
    return number


def market_totals_from_odds(totals: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Prefer two-way prices so the model can remove the overround.

    A pre-computed ``over_implied`` is used only when one of the prices is
    missing. Sporttery totals are already de-vigged across the goal buckets
    and do not carry decimal over/under prices.
    """
    if not isinstance(totals, dict):
        return None
    over_avg = _price_pair(totals.get("over_avg"))
    under_avg = _price_pair(totals.get("under_avg"))
    if over_avg is not None and under_avg is not None:
        return {"over_odds": over_avg, "under_odds": under_avg}
    implied = totals.get("over_implied")
    if isinstance(implied, bool) or not isinstance(implied, (int, float)):
        return None
    probability = float(implied)
    if 0.0 < probability < 1.0:
        return {"over_2.5": probability}
    return None


def blend_with_dc(
    lam_home: float,
    lam_away: float,
    settings: Dict[str, Any],
    dc_params: Optional[Dict[str, Any]],
    league: str,
    home: str,
    away: str,
    home_short: str,
    away_short: str,
) -> tuple[float, float, Dict[str, Any], bool]:
    """Mix market-implied lambdas with Dixon-Coles rates when both clubs were fit.

    The market share is the league's walk-forward weight when the params file
    has one, otherwise ``lambda_blend_market_weight`` from the settings.
    """
    if not dc_params:
        return lam_home, lam_away, settings, False
    rates = match_rates(dc_params, league, home, away)
    if rates is None:
        rates = match_rates(dc_params, league, home_short, away_short)
    if rates is None:
        return lam_home, lam_away, settings, False
    lam_dc, mu_dc, rho = rates
    block = (dc_params.get("leagues") or {}).get(league) or {}
    raw_weight = block.get("lambda_blend_market_weight", settings.get("lambda_blend_market_weight", 0.5))
    try:
        weight = float(raw_weight)
    except (TypeError, ValueError):
        weight = 0.5
    weight = min(1.0, max(0.0, weight))
    mixed_settings = dict(settings)
    mixed_settings["base_rho"] = rho
    return (
        weight * lam_home + (1.0 - weight) * lam_dc,
        weight * lam_away + (1.0 - weight) * mu_dc,
        mixed_settings,
        True,
    )


def _load_dc_params(settings: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Load the versioned Dixon-Coles file named by the active settings.

    A missing or unreadable file is logged and left unused. No strengths are
    invented in its place.
    """
    relative = settings.get("dc_params_file")
    if not isinstance(relative, str) or not relative.strip():
        return None, None
    path = Path(relative)
    if not path.is_absolute():
        path = BASE_DIR / path
    if not path.is_file():
        print(f"  → DC参数文件不存在，本次不用拟合强度: {relative}")
        return None, relative
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"  → DC参数文件不可读，本次不用拟合强度: {relative}")
        return None, relative
    if not isinstance(payload, dict) or not isinstance(payload.get("leagues"), dict):
        print(f"  → DC参数文件没有联赛参数，本次不用拟合强度: {relative}")
        return None, relative
    return payload, relative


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


def _form_before(utc_date: str | None, target_date: str) -> str:
    """Exclusive cutoff: the kickoff's UTC calendar date.

    football-data.co.uk stores the league's local date. A European evening
    kickoff is still that local day in UTC, and already the next day in
    Beijing. Cutting on the Beijing date would keep the match's own row.
    A missing kickoff uses the sales day.
    """
    text = (utc_date or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).date().isoformat()
    return target_date


def _without_this_fixture(rows: list, home_names: list[str], away_names: list[str], utc_day: str) -> list:
    """Drop this pairing on the local day before the UTC date.

    An Americas evening kickoff is dated the previous calendar day in the
    CSV. Older meetings of the same clubs stay in the form.
    """
    try:
        earliest = (datetime.fromisoformat(utc_day).date() - timedelta(days=1)).isoformat()
    except ValueError:
        return list(rows)
    homes = [name for name in home_names if name]
    aways = [name for name in away_names if name]
    kept = []
    for row in rows:
        if not isinstance(row, dict):
            kept.append(row)
            continue
        day = str(row.get("date") or "")
        if len(day) != 10 or day < earliest:
            kept.append(row)
            continue
        home = str(row.get("home") or "")
        away = str(row.get("away") or "")
        home_hit = any(teams_match(name, side) for name in homes for side in (home, away) if side)
        away_hit = any(teams_match(name, side) for name in aways for side in (home, away) if side)
        if home_hit and away_hit:
            continue
        kept.append(row)
    return kept


def _recent_side(rows: list, name: str, short: str, before: str) -> Dict[str, Any]:
    from src.data.public_history import recent_form

    found = recent_form(rows, name, before=before)
    if not found["form_string"] and short and short != name:
        found = recent_form(rows, short, before=before)
    return found


def _public_form(
    rows: list,
    home_name: str,
    home_short: str,
    away_name: str,
    away_short: str,
    utc_date: str | None,
    target_date: str,
) -> Dict[str, Any]:
    """Recent W/D/L from football-data.co.uk rows. Clubs with no row stay blank."""
    before = _form_before(utc_date, target_date)
    usable = _without_this_fixture(rows, [home_name, home_short], [away_name, away_short], before)
    home = _recent_side(usable, home_name, home_short, before)
    away = _recent_side(usable, away_name, away_short, before)
    present = bool(home["form_string"] or away["form_string"])
    return {
        "home": {"form_string": home["form_string"], "recent": home["recent"]},
        "away": {"form_string": away["form_string"], "recent": away["recent"]},
        "source": "football-data.co.uk",
        "status": "ok" if present else "missing",
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }


def _save_form(data: Dict[str, Any], match_key: str, date_str: str) -> None:
    out_dir = ensure_dir(get_data_dir("raw", date_str))
    path = out_dir / f"form_{match_key}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _lookup_pair(home_name: str, home_short: str, away_name: str, away_short: str, table: Dict[str, Any]):
    if not table:
        return None, None
    from src.data.public_history import lookup_elo

    home = lookup_elo(home_name, table)
    if home is None:
        home = lookup_elo(home_short, table)
    away = lookup_elo(away_name, table)
    if away is None:
        away = lookup_elo(away_short, table)
    return home, away


def _public_meta(slate: Dict[str, Any] | None, error: str | None = None) -> Dict[str, Any]:
    if slate is None:
        blocked = bool(error) and ("567" in error or "403" in error)
        return {
            "live_fetch": "blocked" if blocked else "failed",
            "live_error": error,
            "schedule_fallback": None,
        }
    return {
        "live_fetch": slate.get("live_fetch"),
        "live_error": slate.get("live_error"),
        "schedule_fallback": slate.get("schedule_fallback"),
        "fallback_fetched_at": slate.get("fallback_fetched_at"),
        "fallback_age_seconds": slate.get("fallback_age_seconds"),
    }


def _collect_public(target_date: str, project_config: Dict[str, Any] | None):
    """Read sporttery.cn once, then football-data.co.uk history. Fail soft."""
    from src.data.public_history import elo_ratings, estimate_rho, load_historical_matches
    from src.data.public_sporttery import collect_slate

    history_meta: Dict[str, Any] = {"source": "missing", "match_count": 0, "rho": None, "applied": False}
    elo_table: Dict[str, Any] = {}
    history_rows: list = []
    try:
        slate = collect_slate(target_date)
    except PublicSourceError as exc:
        print(f"  → 公开赛程不可达，已跳过: {exc}")
        empty_fixtures = {
            "target_date": target_date,
            "count": 0,
            "source": "sporttery.cn",
            "matches": [],
        }
        empty_odds = {"source": "sporttery.cn", "matches": []}
        return (
            empty_fixtures,
            empty_odds,
            str(exc),
            None,
            history_meta,
            elo_table,
            _public_meta(None, str(exc)),
            history_rows,
        )

    fixtures = slate["fixtures"]
    odds_data = slate["odds"]
    fixture_col = FixtureCollector(project_config)
    odds_col = OddsCollector(project_config)
    fixture_path = fixture_col.save(fixtures, target_date)
    odds_path = odds_col.save(odds_data, target_date)
    snap_path = odds_col.record_snapshot(odds_data, target_date, tag="prematch")
    print(f"  → {fixtures['count']} 场, 已保存 {fixture_path}")
    print(f"  → 公开 SP 已保存 {odds_path}")
    print(f"  → 赔率快照已记录: {snap_path}")
    try:
        history = load_historical_matches()
        history_rows = list(history["matches"])
        elo_table = elo_ratings(history_rows)
        fit = estimate_rho(history_rows)
        history_meta = {
            "source": history["source"],
            "match_count": history["match_count"],
            "leagues": history["leagues"],
            "errors": history["errors"],
            "rho": fit.get("rho"),
            "applied": False,
        }
        if history["errors"]:
            print(f"  → 部分历史文件未读到: {len(history['errors'])} 个")
        print(f"  → football-data.co.uk 历史场次 {history['match_count']}")
    except PublicSourceError as exc:
        print(f"  → football-data.co.uk 不可用，Elo 记为缺失: {exc}")
    except Exception as exc:
        print(f"  → football-data.co.uk 不可用，Elo 记为缺失: {exc.__class__.__name__}")
    public_meta = _public_meta(slate)
    if public_meta.get("schedule_fallback"):
        print(
            "  → 赛程使用已保存快照 "
            f"{public_meta['schedule_fallback']}，时间 {public_meta.get('fallback_fetched_at')}，"
            "本次 sporttery.cn 未返回在售 JSON"
        )
    return fixtures, odds_data, None, slate.get("freshness"), history_meta, elo_table, public_meta, history_rows


def _source_block(
    pipeline_source: str,
    history_meta: Dict[str, Any],
    public_freshness: str | None,
    public_meta: Dict[str, Any] | None = None,
    jingcai_only: bool = False,
    odds_label: str | None = None,
) -> Dict[str, Any]:
    if pipeline_source == "offline":
        return {
            "schedule": "offline",
            "odds": "offline",
            "form": "offline",
            "history": "not_used",
            "fixture_scope": "offline",
        }
    if pipeline_source == "manual":
        block = {"schedule": "manual", "odds": "manual", "form": "missing", "history": "not_used"}
        block["fixture_scope"] = "manual"
        if jingcai_only:
            block["jingcai_only"] = True
        return block
    if pipeline_source == "keys" and jingcai_only:
        block = {
            "schedule": "sporttery.cn",
            "odds": odds_label or "sporttery.cn",
            "form": "football-data.org",
            "history": "not_used",
            "fixture_scope": "jingcai",
            "jingcai_only": True,
        }
        for key in (
            "live_fetch",
            "live_error",
            "schedule_fallback",
            "fallback_fetched_at",
            "fallback_age_seconds",
        ):
            if not public_meta or public_meta.get(key) is None:
                continue
            block[key] = public_meta[key]
        if public_freshness:
            block["freshness"] = public_freshness
        return block
    if pipeline_source == "keys":
        return {
            "schedule": "football-data.org",
            "odds": "the-odds-api",
            "form": "football-data.org",
            "history": "not_used",
            "fixture_scope": "football-data.org",
        }
    history_source = history_meta.get("source") or "missing"
    block = {
        "schedule": "sporttery.cn",
        "odds": "sporttery.cn",
        "form": "football-data.co.uk" if history_source == "football-data.co.uk" else "missing",
        "history": history_source,
        "history_matches": history_meta.get("match_count", 0),
        "freshness": public_freshness,
        "dixon_coles_rho_estimate": history_meta.get("rho"),
        "dixon_coles_rho_applied": False,
    }
    for key in (
        "live_fetch",
        "live_error",
        "schedule_fallback",
        "fallback_fetched_at",
        "fallback_age_seconds",
    ):
        if not public_meta or public_meta.get(key) is None:
            continue
        block[key] = public_meta[key]
    block["fixture_scope"] = "jingcai"
    if jingcai_only:
        block["jingcai_only"] = True
    return block


def _fixture_label(fx: Dict[str, Any]) -> tuple[str, str, str, str]:
    home = fx.get("homeTeam") or {}
    away = fx.get("awayTeam") or {}
    home_name = home.get("name") or ""
    away_name = away.get("name") or ""
    home_short = home.get("shortName") or home_name
    away_short = away.get("shortName") or away_name
    return home_name, away_name, home_short, away_short


def _skipped_fixture(fx: Dict[str, Any], reason: str, matched: Dict[str, Any] | None = None) -> Dict[str, Any]:
    _home_name, _away_name, home_short, away_short = _fixture_label(fx)
    competition = fx.get("competition") or {}
    payload: Dict[str, Any] = {
        "match": f"{home_short} vs {away_short}",
        "competition": competition.get("code"),
        "utcDate": fx.get("utcDate"),
        "reason": reason,
    }
    if isinstance(matched, dict):
        described = classify_odds_row(matched, str(matched.get("source") or "unspecified"))
        payload["odds_type"] = described["odds_type"]
        payload["odds_label"] = described["odds_label"]
    return payload


def _align_odds(home_name: str, away_name: str, home_short: str, away_short: str, odds_matches: list):
    """Prefer a same-direction row that actually has 1X2 prices."""
    names = [(home_name, away_name)]
    if (home_short, away_short) != (home_name, away_name):
        names.append((home_short, away_short))
    directional: list = []
    swapped = False
    for home, away in names:
        for row in odds_matches:
            odds_home = str(row.get("home_team") or "")
            odds_away = str(row.get("away_team") or "")
            if teams_match(home, odds_home) and teams_match(away, odds_away):
                directional.append(row)
            elif teams_match(home, odds_away) and teams_match(away, odds_home):
                swapped = True
    if directional:
        for row in directional:
            if row.get("implied_probs"):
                return row, None
        return directional[0], None
    if swapped:
        return None, "home_away_swapped"
    return None, None


def _coverage(form_data: Dict[str, Any], elo_record: Dict[str, Any], matched_odds: Dict[str, Any]) -> Dict[str, bool]:
    home_form = str((form_data.get("home") or {}).get("form_string") or "").strip()
    away_form = str((form_data.get("away") or {}).get("form_string") or "").strip()
    return {
        "odds_present": bool(matched_odds.get("implied_probs")),
        "form_present": bool(home_form or away_form),
        "history_present": elo_record.get("blend") == "applied",
    }


def _provenance(fx: Dict[str, Any], matched_odds: Dict[str, Any], fallback_source: str) -> Dict[str, Any]:
    described = classify_odds_row(matched_odds, fallback_source)
    described["fixture_source"] = fx.get("source") or fallback_source
    described["fixture_captured_at"] = fx.get("captured_at")
    described["odds_captured_at"] = matched_odds.get("captured_at") or described.get("odds_captured_at")
    return described


def _odds_quota_for_report(meta: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Compact quota block for the saved report. Omits per-call bodies."""
    if not isinstance(meta, dict):
        return None
    quota = meta.get("quota") if isinstance(meta.get("quota"), dict) else {}
    return {
        "requests_remaining": quota.get("requests_remaining"),
        "requests_used": quota.get("requests_used"),
        "requests_last": quota.get("requests_last"),
        "regions": meta.get("regions"),
        "markets": meta.get("markets"),
        "credits_per_odds_call": meta.get("credits_per_odds_call"),
        "odds_calls": meta.get("odds_calls"),
        "configured_sports": meta.get("configured_sports"),
        "skipped_inactive": meta.get("skipped_inactive") or [],
        "skipped_no_events": meta.get("skipped_no_events") or [],
        "stopped_reason": meta.get("stopped_reason"),
        "unusable_reason": meta.get("unusable_reason"),
    }


def _odds_route(used: str) -> Dict[str, Any]:
    return {
        "used": used,
        "requested": used,
        "fallback": False,
        "reason": None,
    }


def _saved_report_has_predictions(target_date: str) -> bool:
    """True when this date already has a report that scored at least one match."""
    existing = _read_json(get_data_dir("reports", f"report_{target_date}.json"))
    return isinstance(existing, dict) and bool(existing.get("predictions"))


def _jingcai_odds_label(odds_data: Dict[str, Any], scope: Dict[str, Any]) -> str:
    if scope.get("withhold_non_jingcai"):
        return "not_applied"
    rows = odds_data.get("matches") or []
    enriched = any(isinstance(row, dict) and row.get("enriched_from") for row in rows)
    if enriched:
        return "sporttery.cn+the-odds-api"
    return "sporttery.cn"


def _scope_keys_to_jingcai(
    target_date: str,
    project_config: Dict[str, Any],
    api_odds: Dict[str, Any],
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Any], str | None]:
    """Keep keys-mode predictions on the Jingcai sales day.

    The Odds API rows already collected are matched onto that slate. football-data.org
    is queried only so those same matches can pick up team ids for form. A missing,
    stale, or empty slate returns zero matches and does not score the API list.
    """
    from src.data.public_sporttery import collect_slate

    api_rows = [row for row in (api_odds.get("matches") or []) if isinstance(row, dict)]
    try:
        slate = collect_slate(target_date)
    except PublicSourceError as exc:
        print(f"  → {REASON_UNAVAILABLE}")
        print(f"  → 竞彩赛程不可用: {exc}")
        scope = empty_jingcai_scope(
            target_date,
            status="unavailable",
            reason=REASON_UNAVAILABLE,
            api_odds=api_rows,
        )
        scope["enabled"] = True
        scope["fixture_scope"] = "jingcai"
        return scope["fixtures"], scope["odds"], scope, {}, None

    public_meta = _public_meta(slate)
    freshness = slate.get("freshness")
    if public_meta.get("schedule_fallback"):
        print(
            "  → 赛程使用已保存快照 "
            f"{public_meta['schedule_fallback']}，时间 {public_meta.get('fallback_fetched_at')}，"
            "本次 sporttery.cn 未返回在售 JSON"
        )
    slate_matches = slate["fixtures"].get("matches") or []
    if not slate_matches:
        print(f"  → {REASON_EMPTY}")
        scope = empty_jingcai_scope(
            target_date,
            status="empty",
            reason=REASON_EMPTY,
            api_odds=api_rows,
        )
        scope["enabled"] = True
        scope["fixture_scope"] = "jingcai"
        return scope["fixtures"], scope["odds"], scope, public_meta, freshness

    fixture_col = FixtureCollector(project_config)
    api_fixtures = fixture_col.collect_today(target_date)
    api_fixture_rows: list = []
    if api_fixtures.get("api_status") in ("error", "unavailable"):
        print(
            "  → football-data.org 赛程失败，竞彩场次仍保留，战绩不对齐 "
            f"status={api_fixtures.get('api_status')} "
            f"HTTP {api_fixtures.get('http_status')}: {api_fixtures.get('error')}"
        )
    else:
        api_fixture_rows = list(api_fixtures.get("matches") or [])
    restricted = restrict_daily_fixtures(
        slate["fixtures"],
        slate["odds"],
        api_fixture_rows,
        api_rows,
    )
    scope = {
        "enabled": True,
        "fixture_scope": "jingcai",
        "status": "ok",
        "reason": None,
        "excluded_non_jingcai": restricted["excluded_non_jingcai"],
        "enriched": restricted["enriched"],
        "withhold_non_jingcai": False,
        "slate_count": restricted["fixtures"].get("count", 0),
    }
    print(
        f"  → 竞彩销售日 {scope['slate_count']} 场；"
        f"外部场次未纳入 {len(scope['excluded_non_jingcai'])} 条"
    )
    return restricted["fixtures"], restricted["odds"], scope, public_meta, freshness


def run_pipeline(
    target_date: str | None = None,
    save_report: bool = True,
    offline: bool = False,
    max_fixtures: int | None = None,
) -> Dict[str, Any]:
    """Run collection and v0.9.8 scoring for one Beijing calendar date."""
    if target_date is None:
        target_date = get_beijing_date()
    else:
        target_date = validate_date(target_date)

    print(f"=== 赛前分析流水线 v{PIPELINE_VERSION} | 目标日期: {target_date} ===")
    project_config = load_project_config()
    jingcai_only_flag = jingcai_only_enabled(project_config)
    apply_jingcai_scope = jingcai_only_flag and not offline
    jingcai_scope: Dict[str, Any] = {
        "enabled": apply_jingcai_scope,
        "fixture_scope": "offline" if offline else None,
        "status": "offline" if offline else None,
        "reason": None,
        "excluded_non_jingcai": [],
        "enriched": [],
        "withhold_non_jingcai": False,
    }
    if offline:
        print("赛程范围: offline，重放已保存的赛程和赔率")
    elif apply_jingcai_scope:
        print("赛程范围: 竞彩足球销售日 businessDate（jingcai_only）")
    warn_if_code_older_than_config(project_config)
    settings = load_settings()
    print(f"模型版本: {settings.get('version')} | 代码版本: {RELEASE_VERSION}")
    # v0.9.8 names no dc_params_file, so this stays empty and its probabilities
    # do not change. A file is loaded even when stacked draw corrections stay
    # on: v0.11.0-exp uses those corrections for the 1X2 target and still asks
    # for a per-league rho on the score matrix.
    relative_dc = settings.get("dc_params_file")
    if isinstance(relative_dc, str) and relative_dc.strip():
        dc_params, dc_params_file = _load_dc_params(settings)
    else:
        dc_params, dc_params_file = None, None
    if dc_params_file:
        print(f"DC参数: {dc_params_file}")
    pipeline_source = "offline" if offline else resolve_pipeline_source(project_config)
    print(f"数据来源: {pipeline_source}")
    if offline:
        odds_route = _odds_route("offline")
    elif pipeline_source == "keys":
        odds_route = _odds_route("the-odds-api")
    elif pipeline_source == "manual":
        odds_route = _odds_route("manual")
    else:
        odds_route = _odds_route("sporttery.cn")
    odds_quota_report = None

    public_error = None
    public_freshness = None
    public_meta: Dict[str, Any] = {}
    history_meta: Dict[str, Any] = {"source": "not_used", "match_count": 0, "rho": None, "applied": False}
    elo_table: Dict[str, Any] = {}
    history_rows: list = []
    manual_meta: Dict[str, Any] = {
        "applied": False,
        "mode": None,
        "added_fixtures": 0,
        "added_odds": 0,
        "rejected": [],
        "files": [],
    }
    lambda_cap = lambda_adjustment_cap(project_config)
    fixtures: Dict[str, Any] = {"target_date": target_date, "count": 0, "matches": []}
    odds_data: Dict[str, Any] = {"matches": []}

    print("\n[1/5] 采集赛程...")
    if offline:
        fixtures = _read_json(get_data_dir("raw", target_date, "fixtures.json"))
        if fixtures is None:
            raise FileNotFoundError(
                f"Offline mode needs data/raw/{target_date}/fixtures.json"
            )
        print(f"  → offline fixtures: {fixtures.get('count', len(fixtures.get('matches', [])))} 场")
    elif pipeline_source == "keys":
        print("  → 密钥路径先确认 The Odds API，可用后再请求 football-data.org")
    elif pipeline_source == "manual":
        fixtures, odds_data, manual_meta = load_manual_slate(target_date)
        print(f"  → manual fixtures: {fixtures.get('count', 0)} 场")
    else:
        (
            fixtures,
            odds_data,
            public_error,
            public_freshness,
            history_meta,
            elo_table,
            public_meta,
            history_rows,
        ) = _collect_public(target_date, project_config)

    print("\n[2/5] 采集赔率...")
    if offline:
        odds_data = _read_json(get_data_dir("raw", target_date, "odds.json"))
        if odds_data is None:
            raise FileNotFoundError(
                f"Offline mode needs data/raw/{target_date}/odds.json"
            )
        print(f"  → offline odds: {len(odds_data.get('matches', []))} 场")
    elif pipeline_source == "manual":
        print(f"  → manual odds: {len(odds_data.get('matches', []))} 场")
    elif pipeline_source == "keys":
        odds_col = OddsCollector(project_config)
        odds_data = odds_col.collect_today_major(target_date=target_date)
        meta_path = odds_col.save_meta(odds_data, target_date)
        print(f"  → 赔率额度已保存 {meta_path}")
        meta = odds_data.get("meta") if isinstance(odds_data.get("meta"), dict) else {}
        odds_quota_report = _odds_quota_for_report(meta)
        usable = bool(odds_data.get("matches"))
        reason = meta.get("unusable_reason") or "zero_odds"
        if not usable and configured_data_source(project_config) == "auto":
            print(f"[pipeline] 密钥路径没有可用赔率（{reason}），auto 改用公开来源")
            odds_route = {
                "used": "sporttery.cn",
                "requested": "the-odds-api",
                "fallback": True,
                "reason": reason,
            }
            pipeline_source = "public"
            (
                fixtures,
                odds_data,
                public_error,
                public_freshness,
                history_meta,
                elo_table,
                public_meta,
                history_rows,
            ) = _collect_public(target_date, project_config)
        elif not usable:
            odds_path = odds_col.save(odds_data, target_date)
            print(f"  → {len(odds_data.get('matches', []))} 场赔率, 已保存 {odds_path}")
            if reason == "no_events":
                quota = (odds_quota_report or {})
                print(
                    "[pipeline] no_events: configured leagues have no events on "
                    f"{target_date}. DATA_SOURCE=keys does not fall back to public sources. "
                    "Clean exit."
                )
                print(
                    "[pipeline] odds quota remaining="
                    f"{quota.get('requests_remaining')} used={quota.get('requests_used')} "
                    f"last={quota.get('requests_last')}"
                )
                print("\n=== 流水线结束：当日无赛程 ===")
                return {
                    "date": target_date,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "model_version": settings.get("version"),
                    "pipeline_version": PIPELINE_VERSION,
                    "offline": False,
                    "data_source": "keys",
                    "odds_route": odds_route,
                    "status": "no_events",
                    "predictions": [],
                    "predictions_count": 0,
                    "fixtures_count": 0,
                    "sources": {"odds_quota": odds_quota_report} if odds_quota_report else {},
                }
            raise OddsSourceError(
                "The Odds API returned no usable odds "
                f"({reason}). DATA_SOURCE=keys does not fall back to public sources."
            )
        else:
            fixture_col = FixtureCollector(project_config)
            preserve_saved_raw = False
            if apply_jingcai_scope:
                print("  → 每日预测只保留竞彩足球销售日，外部赔率与战绩只对齐已有场次")
                scoped_fixtures, scoped_odds, jingcai_scope, scoped_meta, scoped_freshness = _scope_keys_to_jingcai(
                    target_date,
                    project_config,
                    odds_data,
                )
                fixtures = scoped_fixtures
                odds_data = scoped_odds
                if scoped_meta:
                    public_meta = scoped_meta
                if scoped_freshness:
                    public_freshness = scoped_freshness
                # A blocked slate keeps the previous report when that report
                # already has probabilities. Leave its raw files in place so
                # --offline still replays the same matches.
                preserve_saved_raw = bool(jingcai_scope.get("withhold_non_jingcai")) and _saved_report_has_predictions(
                    target_date
                )
            else:
                fixtures = fixture_col.collect_today(target_date)
                if fixtures.get("api_status") in ("error", "unavailable"):
                    print(
                        "  → football-data.org 赛程失败 "
                        f"status={fixtures.get('api_status')} "
                        f"HTTP {fixtures.get('http_status')}: {fixtures.get('error')}"
                    )
            if preserve_saved_raw:
                print("  → 竞彩赛程不可用，保留已有赛程和赔率，供离线重放对照已有报告")
            else:
                fixture_path = fixture_col.save(fixtures, target_date)
                print(f"  → {fixtures['count']} 场, 已保存 {fixture_path}")
                odds_path = odds_col.save(odds_data, target_date)
                print(f"  → {len(odds_data.get('matches', []))} 场赔率, 已保存 {odds_path}")
                if odds_data.get("matches"):
                    snap_path = odds_col.record_snapshot(odds_data, target_date, tag="prematch")
                    print(f"  → 赔率快照已记录: {snap_path}")
    elif public_error:
        print(f"  → 公开赔率未采集: {public_error}")
    else:
        print(f"  → {len(odds_data.get('matches', []))} 场公开 SP, freshness={public_freshness}")

    if odds_route.get("fallback"):
        if public_error:
            print(f"  → 公开赔率未采集: {public_error}")
        else:
            print(f"  → {len(odds_data.get('matches', []))} 场公开 SP, freshness={public_freshness}")

    if not offline and pipeline_source != "manual" and configured_data_source(project_config) == "auto":
        fixtures, odds_data, manual_meta = merge_manual_lowest(
            target_date,
            fixtures,
            odds_data,
            allow_new_fixtures=not apply_jingcai_scope,
        )

    if apply_jingcai_scope and jingcai_scope.get("status") is None:
        if pipeline_source == "manual":
            jingcai_scope = {
                "enabled": True,
                "fixture_scope": "manual",
                "status": "manual",
                "reason": None,
                "excluded_non_jingcai": [],
                "enriched": [],
                "withhold_non_jingcai": False,
            }
        elif public_error:
            jingcai_scope = {
                "enabled": True,
                "fixture_scope": "jingcai",
                "status": "unavailable",
                "reason": REASON_UNAVAILABLE,
                "excluded_non_jingcai": [],
                "enriched": [],
                "withhold_non_jingcai": True,
            }
        elif not (fixtures.get("matches") or []):
            jingcai_scope = {
                "enabled": True,
                "fixture_scope": "jingcai",
                "status": "empty",
                "reason": REASON_EMPTY,
                "excluded_non_jingcai": [],
                "enriched": [],
                "withhold_non_jingcai": True,
            }
        else:
            jingcai_scope = {
                "enabled": True,
                "fixture_scope": "jingcai",
                "status": "ok",
                "reason": None,
                "excluded_non_jingcai": [],
                "enriched": [],
                "withhold_non_jingcai": False,
            }

    print("\n[3/5] 战绩 + 伤停采集 + 模型预测...")
    form_col = FormCollector(project_config) if pipeline_source == "keys" else None
    injury_col = InjuryCollector()
    sentiment_col = SentimentCollector()
    predictions = []
    skipped_fixtures = []
    odds_matches = odds_data.get("matches", [])
    scheduled = [
        fx for fx in fixtures.get("matches", [])
        if fx.get("status") in (None, "TIMED", "SCHEDULED")
    ]
    fixture_limit = resolve_max_fixtures(project_config, max_fixtures)
    if public_error:
        considered: list = []
        overflow: list = []
    elif fixture_limit is None:
        considered = list(scheduled)
        overflow = []
    else:
        considered = list(scheduled[:fixture_limit])
        overflow = list(scheduled[fixture_limit:])

    for fx in considered:
        home_name, away_name, home_short, away_short = _fixture_label(fx)
        home_id = fx["homeTeam"]["id"]
        away_id = fx["awayTeam"]["id"]
        comp_code = fx["competition"]["code"]

        matched_odds, align_reason = _align_odds(
            home_name, away_name, home_short, away_short, odds_matches
        )
        if align_reason == "home_away_swapped":
            print(f"  ✗ 跳过 {home_short} vs {away_short}: home_away_swapped")
            skipped_fixtures.append(_skipped_fixture(fx, "home_away_swapped"))
            continue

        if not matched_odds or not matched_odds.get("implied_probs"):
            reason = "no_odds"
            if isinstance(matched_odds, dict) and matched_odds.get("unusable_reason"):
                reason = str(matched_odds.get("unusable_reason"))
            print(f"  ✗ 数据不足，不输出概率: {home_short} vs {away_short}: {reason}")
            skipped_fixtures.append(_skipped_fixture(fx, reason, matched_odds if isinstance(matched_odds, dict) else None))
            continue

        form_key = f"{home_short}_vs_{away_short}".replace(" ", "")
        if offline:
            form_data = _read_json(get_data_dir("raw", target_date, f"form_{form_key}.json"))
            if form_data is None:
                form_data = _empty_form()
        elif pipeline_source == "public" and history_rows:
            form_data = _public_form(
                history_rows,
                home_name,
                home_short,
                away_name,
                away_short,
                fx.get("utcDate"),
                target_date,
            )
            _save_form(form_data, form_key, target_date)
        elif form_col is not None and isinstance(fx.get("external_team_ids"), dict):
            external_ids = fx["external_team_ids"]
            home_external = external_ids.get("home")
            away_external = external_ids.get("away")
            if home_external in (None, "") or away_external in (None, ""):
                form_data = _empty_form()
                form_data["status"] = "missing"
                form_data["source"] = None
            else:
                form_data = form_col.collect_for_match(
                    home_external,
                    away_external,
                    competition_code=external_ids.get("competition") or comp_code,
                )
                form_data["source"] = external_ids.get("source") or "football-data.org"
                form_col.save(form_data, form_key, target_date)
        elif form_col is None or apply_jingcai_scope:
            form_data = _empty_form()
            form_data["status"] = "missing"
            form_data["source"] = None
        else:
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
        lam_h, lam_a, lambda_note = apply_explicit_lambda(lam_h, lam_a, injury_data, lambda_cap)
        if injury_data.get("rejected_override"):
            print(f"  → λ 调整未采用 {home_short} vs {away_short}: {injury_data.get('rejected_override')}")
        stakes = determine_stakes(
            form_data.get("home", {}).get("form_string", ""),
            form_data.get("away", {}).get("form_string", ""),
            injury_data,
        )

        market_probs = matched_odds["implied_probs"]
        market_totals = market_totals_from_odds(matched_odds.get("totals"))

        context = comp_code if comp_code else "domestic"
        score_source = str(settings.get("score_matrix_source") or "")
        score_rates = None
        score_rho = None
        score_rho_source = None
        if score_source in {"dixon_coles", "market_lambda_dc_rho"}:
            home_names = [home_name, home_short]
            away_names = [away_name, away_short]
            looked = match_rates_for_clubs(dc_params, context, home_names, away_names)
            fitted_rho, score_rho_source = score_rho_for_fixture(
                dc_params,
                context,
                home_names,
                away_names,
                settings.get("fallback_rho", settings.get("base_rho")),
            )
            if score_source == "dixon_coles" and looked is not None:
                # Full Dixon-Coles rates only when both clubs share a league.
                # Attack parameters from two leagues are not on one scale.
                score_rates = looked
            else:
                score_rho = fitted_rho
            dc_applied = looked is not None or score_rho_source != "fallback"
            # The 1X2 lambdas stay on the market estimate. Fitted rates, when
            # both clubs share a league, feed only the score matrix.
            lam_h, lam_a, match_settings = lam_h, lam_a, dict(settings)
        else:
            lam_h, lam_a, match_settings, dc_applied = blend_with_dc(
                lam_h,
                lam_a,
                settings,
                dc_params,
                context,
                home_name,
                away_name,
                home_short,
                away_short,
            )
        scale_table = match_settings.get("lambda_scale_by_league")
        if isinstance(scale_table, dict) and scale_table:
            folded = {str(key).casefold(): value for key, value in scale_table.items()}
            chosen = folded.get(str(context).casefold(), folded.get("default", match_settings.get("lambda_scale", 1.0)))
            match_settings = dict(match_settings)
            match_settings["lambda_scale"] = chosen
        elo_home, elo_away = _lookup_pair(home_name, home_short, away_name, away_short, elo_table)
        elo_ready = elo_home is not None and elo_away is not None
        elo_record = {
            "home": elo_home,
            "away": elo_away,
            "source": "football-data.co.uk" if elo_ready else "missing",
            "blend": "applied" if elo_ready else "skipped",
            "reason": None if elo_ready else "missing_elo",
        }
        predict_kwargs: Dict[str, Any] = {}
        if elo_ready:
            predict_kwargs["elo_home"] = elo_home
            predict_kwargs["elo_away"] = elo_away
        pred = predict(
            lam_h, lam_a,
            context=context,
            market_probs=market_probs,
            market_totals=market_totals,
            stakes=stakes,
            settings_override=match_settings,
            dc_params_applied=dc_applied,
            score_rates=score_rates,
            score_rho=score_rho,
            market_correct_scores=matched_odds.get("correct_score"),
            **predict_kwargs,
        )
        pred.pop("confidence", None)
        if pipeline_source == "keys":
            odds_fallback = "the-odds-api"
        elif offline:
            odds_fallback = "offline"
        elif pipeline_source == "manual":
            odds_fallback = "manual"
        else:
            odds_fallback = "sporttery.cn"
        provenance = _provenance(fx, matched_odds, odds_fallback)
        if matched_odds.get("enriched_from"):
            provenance["enriched_from"] = matched_odds.get("enriched_from")
        if matched_odds.get("jingcai_fixture") or fx.get("jingcai"):
            provenance["jingcai_fixture"] = True
        coverage = _coverage(form_data, elo_record, matched_odds)

        item = {
            "match": f"{home_short} vs {away_short}",
            "competition": comp_code,
            "utcDate": fx.get("utcDate"),
            "lambda": {"home": lam_h, "away": lam_a},
            "market_probs": market_probs,
            "form": {
                "home": form_data.get("home", {}).get("form_string"),
                "away": form_data.get("away", {}).get("form_string"),
                "source": form_data.get("source"),
            },
            "injury": {
                "status": injury_data.get("status"),
                "impact_summary": injury_data.get("impact_summary"),
                "home_out": len(injury_data.get("home", {}).get("out", [])),
                "away_out": len(injury_data.get("away", {}).get("out", [])),
                "home_key_absences": injury_data.get("home", {}).get("key_absences", []),
                "away_key_absences": injury_data.get("away", {}).get("key_absences", []),
                "source": injury_data.get("source"),
                "captured_at": injury_data.get("captured_at"),
                "rejected_override": injury_data.get("rejected_override"),
            },
            "sentiment": {
                "status": sentiment_data.get("status"),
                "heat_score": sentiment_data.get("heat_score", 0),
                "sentiment": sentiment_data.get("sentiment"),
            },
            "stakes": stakes,
            "elo": elo_record,
            "avg_odds": matched_odds.get("avg_odds"),
            "market_totals": market_totals,
            "odds_source": provenance.get("odds_source"),
            "provenance": provenance,
            "data_coverage": coverage,
            "lambda_adjustment": lambda_note,
            "prediction": pred,
        }
        if score_rho_source:
            used_rho = score_rates[2] if score_rates is not None else score_rho
            item["score_rho"] = None if used_rho is None else round(float(used_rho), 6)
            item["score_rho_source"] = score_rho_source
        predictions.append(item)
        outcomes = pred["outcomes"]
        print(
            f"  ✓ {item['match']} → "
            f"主{outcomes['home']:.1%} 平{outcomes['draw']:.1%} 客{outcomes['away']:.1%} "
            f"| stakes={stakes} | injury={injury_data.get('status')}"
        )

    for fx in overflow:
        _, _, home_short, away_short = _fixture_label(fx)
        print(f"  ✗ 跳过 {home_short} vs {away_short}: fixture_cap")
        skipped_fixtures.append(_skipped_fixture(fx, "fixture_cap"))

    print("\n[4/5] 生成报告...")
    started = current_run_started_at()
    sources = _source_block(
        pipeline_source,
        history_meta,
        public_freshness,
        public_meta,
        jingcai_only=apply_jingcai_scope,
        odds_label=_jingcai_odds_label(odds_data, jingcai_scope) if apply_jingcai_scope else None,
    )
    if odds_quota_report is not None:
        sources["odds_quota"] = odds_quota_report
    config_version = ""
    project = project_config.get("project") if isinstance(project_config, dict) else None
    if isinstance(project, dict) and project.get("version") is not None:
        config_version = str(project.get("version")).strip()
    model_version = str(settings.get("version") or RELEASE_VERSION)
    commit = git_short_sha()
    if not predictions and public_error:
        empty_reason = _EMPTY_PUBLIC
        report_status = "skipped_public_unavailable"
    elif not predictions and jingcai_scope.get("withhold_non_jingcai"):
        empty_reason = str(jingcai_scope.get("reason") or REASON_UNAVAILABLE)
        report_status = "jingcai_slate_unavailable"
    elif not predictions and pipeline_source == "manual" and not fixtures.get("matches"):
        empty_reason = (
            "DATA_SOURCE=manual，但 data/manual/这一天没有通过校验的赛程，所以没有概率。"
            "每一行都要有 source 和带时区的 captured_at；赔率还要有 market 和 bookmaker。\n"
        )
        report_status = "completed"
    elif not predictions:
        empty_reason = "这一天没有写出概率。缺胜平负赔率或主客方向对不上的场次见「数据不足，不输出概率」。\n"
        report_status = "completed"
    else:
        empty_reason = None
        report_status = "completed"
    report = {
        "date": target_date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_started_at": started,
        "model_version": model_version,
        "dc_params_file": dc_params_file,
        "dc_params_applied": any(
            bool((item.get("prediction") or {}).get("dc_params_applied")) for item in predictions
        ),
        "pipeline_version": PIPELINE_VERSION,
        "git_commit": commit,
        "versions": {
            "source": "src.runtime_config.RELEASE_VERSION",
            "code": RELEASE_VERSION,
            "config": config_version or RELEASE_VERSION,
            "model": model_version,
            "pipeline": PIPELINE_VERSION,
            "git_commit": commit,
            "aligned_with_config": (config_version or RELEASE_VERSION) == RELEASE_VERSION,
        },
        "offline": offline,
        "jingcai_only": bool(jingcai_only_flag),
        "jingcai_scope": jingcai_scope,
        "data_source": pipeline_source,
        "odds_route": odds_route,
        "sources": sources,
        "manual_import": manual_meta,
        "status": report_status,
        "fixtures_count": fixtures.get("count", len(fixtures.get("matches", []))),
        "max_fixtures": fixture_limit,
        "predictions_count": len(predictions),
        "skipped_count": len(skipped_fixtures),
        "skipped_fixtures": skipped_fixtures,
        "insufficient_data": skipped_fixtures,
        "predictions": predictions,
        "uncalibrated_until_forward_samples": 200,
        "empty_reason": empty_reason,
    }
    if public_error:
        report["public_error"] = public_error

    if save_report:
        existing_path = get_data_dir("reports", f"report_{target_date}.json")
        existing = _read_json(existing_path) if existing_path.is_file() else None
        if isinstance(existing, dict) and keep_existing_run(
            parse_run_started(existing.get("run_started_at")),
            parse_run_started(started),
        ):
            print("  → 已有较新的同日报告，不覆盖")
            print("\n=== 流水线完成 ===")
            return existing
        slate_blocked = bool(public_error) or bool(jingcai_scope.get("withhold_non_jingcai"))
        if slate_blocked and existing and existing.get("predictions"):
            if public_error:
                print("  → 公开来源不可达，保留已有报告，不覆盖")
            else:
                print("  → 竞彩赛程不可用，保留已有报告，不覆盖")
            print("\n=== 流水线完成 ===")
            return existing

    if save_report:
        report_dir = ensure_dir(get_data_dir("reports"))
        report_path = report_dir / f"report_{target_date}.json"
        with report_path.open("w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print(f"  → JSON报告已保存: {report_path}")

        md_path = report_dir / f"report_{target_date}.md"
        with md_path.open("w", encoding="utf-8") as handle:
            handle.write(f"# 赛前概率报告 {target_date}\n\n")
            dc_label = report.get("dc_params_file") or "未使用"
            git_label = f" | git: `{commit}`" if commit else ""
            handle.write(
                f"模型版本: **{model_version}** | "
                f"DC参数: `{dc_label}` | 流水线: **v{PIPELINE_VERSION}**{git_label}  \n"
            )
            if config_version and config_version != RELEASE_VERSION:
                handle.write(
                    f"配置版本: **{config_version}**（与正在运行的代码 {RELEASE_VERSION} 不一致）  \n"
                )
            handle.write(f"数据来源: `{report['data_source']}`  \n")
            handle.write(f"生成时间: {report['generated_at']}\n")
            handle.write(f"run_started_at: {report['run_started_at']}\n\n")
            sources = report.get("sources") or {}
            handle.write(
                "采集: "
                f"赛程 `{sources.get('schedule')}` / "
                f"赔率 `{sources.get('odds')}` / "
                f"战绩 `{sources.get('form')}` / "
                f"历史 `{sources.get('history')}`\n\n"
            )
            scope = report.get("jingcai_scope") or {}
            if scope.get("enabled"):
                handle.write("赛程范围: 竞彩足球销售日 businessDate。\n\n")
                if scope.get("reason") and not (public_error and not predictions):
                    handle.write(str(scope.get("reason")) + "\n\n")
                excluded = scope.get("excluded_non_jingcai") or []
                if excluded:
                    handle.write(f"未纳入非竞彩场次 {len(excluded)} 条。\n\n")
                    for row in excluded:
                        handle.write(
                            f"- {row.get('match')}: {row.get('reason')} ({row.get('source')})\n"
                        )
                    handle.write("\n")
            if sources.get("schedule_fallback"):
                handle.write(
                    "赛程与胜平负 SP 来自已保存的竞彩快照"
                    f"（{sources.get('schedule_fallback')}，时间 {sources.get('fallback_fetched_at')}，"
                    f"距今 {sources.get('fallback_age_seconds')} 秒）。"
                    f"本次 sporttery.cn 未成功：{sources.get('live_error') or 'unknown'}。"
                    "快照中的场次和 SP 是当时读到的公开数据。\n\n"
                )
            elif public_error and not predictions:
                handle.write(report.get("empty_reason") or _EMPTY_PUBLIC)
                handle.write("\n")
            elif public_error and predictions:
                handle.write(
                    "本次 sporttery.cn 没有返回在售 JSON。"
                    "已经写出的概率里，若某场来自手工导入，以该场的赔率类型和出处为准。\n\n"
                )
            route = report.get("odds_route") or {}
            if route.get("fallback"):
                handle.write(
                    f"赔率实际使用 `{route.get('used')}`。"
                    f"原计划 `{route.get('requested')}`，原因 `{route.get('reason')}`。\n\n"
                )
            elif route.get("used"):
                handle.write(f"赔率实际使用 `{route.get('used')}`。\n\n")
            quota = sources.get("odds_quota") or {}
            if quota.get("requests_remaining") is not None or quota.get("requests_used") is not None:
                handle.write(
                    "The Odds API 额度: "
                    f"remaining={quota.get('requests_remaining')} "
                    f"used={quota.get('requests_used')} "
                    f"last={quota.get('requests_last')}\n\n"
                )
            handle.write(f"共分析 **{len(predictions)}** 场\n\n")
            scope_reason_written = bool(scope.get("enabled") and scope.get("reason") and not (public_error and not predictions))
            if empty_reason and not public_error and not scope_reason_written:
                handle.write(empty_reason)
                handle.write("\n")
            if skipped_fixtures or (manual_meta.get("rejected") or []):
                handle.write("## 数据不足，不输出概率\n\n")
                if skipped_fixtures:
                    handle.write(f"未写入概率 **{len(skipped_fixtures)}** 场\n\n")
                    for skipped in skipped_fixtures:
                        extra = f"（{skipped['odds_label']}）" if skipped.get("odds_label") else ""
                        handle.write(f"- {skipped['match']}: {skipped['reason']}{extra}\n")
                    handle.write("\n")
                for rejected in manual_meta.get("rejected") or []:
                    handle.write(
                        f"- {rejected.get('file')} 第 {rejected.get('row')}: {rejected.get('reason')}\n"
                    )
                handle.write("\n")
            handle.write("本报告只记录赛前概率，供研究复盘。\n\n")
            handle.write(
                "概率尚未校准。在大约 200 场向前样本积累之前，这些数字只供事后回看。\n\n"
            )
            handle.write("## 调整出处\n\n")
            adjustments = [item for item in predictions if item.get("lambda_adjustment")]
            rejections = [
                item for item in predictions if (item.get("injury") or {}).get("rejected_override")
            ]
            if not adjustments and not rejections:
                handle.write("没有采用带数字的 λ 调整。\n\n")
            for item in adjustments:
                note = item["lambda_adjustment"]
                requested = note.get("requested") or {}
                applied = note.get("applied_delta") or {}
                handle.write(
                    f"- {item['match']}: 请求 λ 主 {requested.get('home')} / 客 {requested.get('away')}，"
                    f"采用 {applied.get('home')} / {applied.get('away')}（上限 {note.get('cap')}）；"
                    f"出处 {note.get('source')}；captured_at {note.get('captured_at')}\n"
                )
            for item in rejections:
                handle.write(
                    f"- {item['match']}: 未采用 λ 调整（{item['injury'].get('rejected_override')}）\n"
                )
            if adjustments or rejections:
                handle.write("\n")
            handle.write("---\n\n")
            for item in predictions:
                out = item["prediction"]["outcomes"]
                handle.write(f"## {item['match']} ({item['competition']})\n\n")
                handle.write(f"- **时间**: {item['utcDate']}\n")
                form_source = (item.get("form") or {}).get("source")
                form_label = f"（{form_source}）" if form_source else ""
                handle.write(
                    f"- **近期状态**: 主 {item['form']['home']} / 客 {item['form']['away']}{form_label}\n"
                )
                handle.write(f"- **λ**: {item['lambda']['home']} / {item['lambda']['away']}\n")
                if item.get("score_rho_source"):
                    handle.write(
                        f"- **Dixon-Coles ρ**: {item.get('score_rho')} ({item.get('score_rho_source')})\n"
                    )
                elo = item.get("elo") or {}
                if elo.get("blend") == "applied":
                    handle.write(f"- **Elo**: {elo.get('home')} / {elo.get('away')}\n")
                else:
                    handle.write("- **Elo**: 缺失，未做 Elo 融合\n")
                handle.write(f"- **stakes**: `{item['stakes']}`\n")
                provenance = item.get("provenance") or {}
                handle.write(
                    f"- **赛程出处**: {provenance.get('fixture_source')} "
                    f"{provenance.get('fixture_captured_at') or ''}\n"
                )
                handle.write(
                    f"- **赔率出处**: {provenance.get('odds_source')} / "
                    f"{provenance.get('bookmaker') or '未填庄家'} / "
                    f"{provenance.get('odds_captured_at') or ''}\n"
                )
                handle.write(f"- **赔率类型**: {provenance.get('odds_label')}\n")
                market = item.get("market_probs") or {}
                handle.write(
                    f"- **模型 1X2**: 主胜 **{out['home']:.1%}** | "
                    f"平局 **{out['draw']:.1%}** | 客胜 **{out['away']:.1%}**\n"
                )
                if market:
                    handle.write(
                        f"- **市场隐含 1X2**: 主胜 {market.get('home', 0):.1%} | "
                        f"平局 {market.get('draw', 0):.1%} | 客胜 {market.get('away', 0):.1%}\n"
                    )
                totals = (item.get("prediction") or {}).get("totals") or {}
                if totals:
                    handle.write(
                        f"- **模型总进球 2.5**: 大 {totals.get('over_2_5', 0):.1%} | "
                        f"小 {totals.get('under_2_5', 0):.1%}\n"
                    )
                if item.get("market_totals"):
                    handle.write(f"- **市场总进球**: {item.get('market_totals')}\n")
                coverage = item.get("data_coverage") or {}
                handle.write(
                    "- **数据完整度**: "
                    f"赔率={'有' if coverage.get('odds_present') else '无'}；"
                    f"近期战绩={'有' if coverage.get('form_present') else '无'}；"
                    f"历史={'有' if coverage.get('history_present') else '无'}\n"
                )
                top = item["prediction"].get("top_scores", [])[:3]
                if top:
                    handle.write(
                        "- **比分概率前三**: "
                        + ", ".join(f"{score[0]}({score[1]:.1%})" for score in top)
                        + "\n"
                    )
                if item.get("lambda_adjustment"):
                    note = item["lambda_adjustment"]
                    applied = note.get("applied_delta") or {}
                    handle.write(
                        f"- **λ 调整**: 主 {applied.get('home')} / 客 {applied.get('away')}；"
                        f"出处 {note.get('source')}；captured_at {note.get('captured_at')}\n"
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
    parser.add_argument(
        "--max-fixtures",
        type=int,
        default=None,
        help="只分析前 N 场已排期比赛。默认不限制。",
    )
    args = parser.parse_args(argv)
    run_pipeline(
        target_date=args.date,
        save_report=not args.no_save,
        offline=args.offline,
        max_fixtures=args.max_fixtures,
    )


if __name__ == "__main__":
    main()
