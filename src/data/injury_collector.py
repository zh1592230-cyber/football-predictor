#!/usr/bin/env python3
"""
伤停与首发预测采集模块 (v0.9.7+)
当前阶段：结构化骨架 + 半自动支持 + 本地缓存覆盖
计划数据源：Sofascore / Flashscore / Transfermarkt / 新闻 LLM 抽取
"""

import json
from typing import Dict, List, Optional, Any
from datetime import datetime, timezone

from src.data.manual_import import injury_for_teams, validate_injury_record
from src.utils import ensure_dir, get_data_dir


class InjuryCollector:
    """
    伤停采集器

    使用方式：
    1. 自动模式：collect_for_match() 返回结构化结果（当前为增强占位）
    2. 半自动：先用外部工具/新闻获取文本，再调用 parse_from_text()
    3. 手动覆盖：把 JSON 放到 data/raw/{date}/injury_override_{key}.json
    """

    def __init__(self):
        self.sources = ["local_override", "placeholder", "future_sofascore"]

    def _load_override(self, match_key: str, date_str: str) -> Optional[Dict]:
        """Load a manual override. λ changes without provenance are rejected."""
        path = get_data_dir("raw", date_str, f"injury_override_{match_key}.json")
        if not path.is_file():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  → 伤停覆盖已拒绝 {path.name}: unreadable {exc.__class__.__name__}")
            return {"_rejected": f"unreadable {exc.__class__.__name__}"}
        if not isinstance(data, dict):
            print(f"  → 伤停覆盖已拒绝 {path.name}: not an object")
            return {"_rejected": "not an object"}
        accepted, reason = validate_injury_record(data)
        if accepted is None:
            print(f"  → 伤停覆盖已拒绝 {path.name}: {reason}")
            return {"_rejected": reason or "rejected"}
        accepted["status"] = accepted.get("status") or "override"
        return accepted

    def collect_for_match(
        self,
        home_team: str,
        away_team: str,
        competition: str = None,
        match_key: str = None,
        date_str: str = None,
    ) -> Dict[str, Any]:
        """
        主采集接口

        返回结构：
        {
            "home": {
                "out": [{"player": "...", "reason": "...", "since": "..."}],
                "doubtful": [...],
                "predicted_xi": [...],
                "key_absences": [...],   # 关键缺阵
                "note": "..."
            },
            "away": {...},
            "impact_summary": "双方伤停整体影响简述",
            "source": "...",
            "collected_at": "...",
            "status": "override | placeholder | partial"
        }
        """
        if date_str is None:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if match_key is None:
            match_key = f"{home_team}_vs_{away_team}".replace(" ", "")

        # 1. 优先手动覆盖。缺少出处的 λ 调整会被拒绝。
        override = self._load_override(match_key, date_str)
        rejected = None
        if override and override.get("_rejected"):
            rejected = str(override.get("_rejected"))
            override = None
        if override:
            return override

        manual, manual_reason = injury_for_teams(date_str, home_team, away_team)
        if manual_reason and manual is None:
            print(f"  → 伤停笔记已拒绝 {home_team} vs {away_team}: {manual_reason}")
            rejected = rejected or manual_reason
        elif manual:
            manual = dict(manual)
            manual["status"] = manual.get("status") or "override"
            return manual

        # 2. 当前返回增强占位（可被后续真实源替换）
        # 预留字段，方便 pipeline 和报告直接使用
        result = {
            "home": {
                "out": [],
                "doubtful": [],
                "predicted_xi": [],
                "key_absences": [],
                "note": "暂无自动伤停源，请使用 injury_override_*.json 手动补充或后续接入 Sofascore",
            },
            "away": {
                "out": [],
                "doubtful": [],
                "predicted_xi": [],
                "key_absences": [],
                "note": "暂无自动伤停源，请使用 injury_override_*.json 手动补充或后续接入 Sofascore",
            },
            "impact_summary": "伤停数据暂缺，模型按正常阵容处理",
            "source": "placeholder_v0.9.7",
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "status": "placeholder",
            "match": f"{home_team} vs {away_team}",
            "competition": competition,
        }
        if rejected:
            result["rejected_override"] = rejected
        return result

    def parse_from_text(
        self,
        text: str,
        home_team: str,
        away_team: str,
    ) -> Dict[str, Any]:
        """
        半自动：从新闻/摘要文本中粗略抽取伤停信息（关键词规则）
        后续可替换为 LLM 调用
        """
        text_lower = text.lower()
        home_out, away_out = [], []
        home_doubt, away_doubt = [], []

        # 简单关键词规则（可扩展）
        injury_keywords = ["injury", "injured", "out", "doubt", "doubtful", "suspended",
                           "伤", "停赛", "缺阵", "伤缺", "伤病", "无法出场"]
        # 这里只做占位解析，真实场景建议用 LLM
        has_signal = any(k in text_lower for k in injury_keywords)

        result = {
            "home": {
                "out": home_out,
                "doubtful": home_doubt,
                "predicted_xi": [],
                "key_absences": [],
                "note": "从文本半自动解析" if has_signal else "文本中未检测到明显伤停信号",
            },
            "away": {
                "out": away_out,
                "doubtful": away_doubt,
                "predicted_xi": [],
                "key_absences": [],
                "note": "从文本半自动解析" if has_signal else "文本中未检测到明显伤停信号",
            },
            "impact_summary": "半自动解析结果，建议人工复核",
            "source": "text_parse",
            "raw_text_snippet": text[:300],
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "status": "partial",
            "match": f"{home_team} vs {away_team}",
        }
        return result

    def save(self, data: Dict, match_key: str, date_str: str = None) -> str:
        if date_str is None:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = out_dir / f"injury_{match_key}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


if __name__ == "__main__":
    c = InjuryCollector()
    print(json.dumps(c.collect_for_match("Tottenham", "Fulham"), ensure_ascii=False, indent=2))
