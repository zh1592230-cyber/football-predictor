#!/usr/bin/env python3
"""
X舆情 / 球迷观点采集模块 (v0.9.7+)
使用 x_keyword_search / x_semantic_search 获取原始帖子后，调用 aggregate() 做统计
"""

import json
import re
from typing import Dict, List, Optional, Any
from datetime import datetime, timezone
from collections import Counter

from src.utils import ensure_dir, get_data_dir


class SentimentCollector:
    """
    舆情采集器

    使用顺序：
    1. 外部（pipeline 或 agent）用 x_keyword_search 获取 posts
    2. 调用 aggregate(posts, home, away) 得到结构化结果
    3. 结果写入报告与模型特征
    """

    # 简单情感词典（可后续替换为更好模型）
    POSITIVE_WORDS = {
        "win", "wins", "winning", "great", "good", "best", "strong", "dominant",
        "easy", "comfortable", "solid", "confident", "fire", "banger", "class",
        "胜", "赢", "强", "稳", "好", "牛", "绝", "冲", "支持",
    }
    NEGATIVE_WORDS = {
        "lose", "loss", "losing", "bad", "poor", "weak", "injury", "crisis",
        "struggle", "disappointed", "fail", "awful", "shit", "trash",
        "输", "差", "伤", "崩", "烂", "菜", "惨", "担心",
    }

    def __init__(self):
        pass

    def _simple_sentiment(self, text: str) -> str:
        """规则情感：positive / negative / neutral"""
        if not text:
            return "neutral"
        t = text.lower()
        pos = sum(1 for w in self.POSITIVE_WORDS if w in t)
        neg = sum(1 for w in self.NEGATIVE_WORDS if w in t)
        if pos > neg + 1:
            return "positive"
        if neg > pos + 1:
            return "negative"
        return "neutral"

    def aggregate(
        self,
        posts: List[Dict],
        home_team: str,
        away_team: str,
    ) -> Dict[str, Any]:
        """
        对搜索到的 posts 做统计
        posts 期望字段：text / full_text / like_count / favorite_count / retweet_count 等
        """
        if not posts:
            return {
                "home_team": home_team,
                "away_team": away_team,
                "total_posts": 0,
                "heat_score": 0,
                "sentiment": {"positive": 0.0, "neutral": 0.0, "negative": 0.0},
                "sentiment_counts": {"positive": 0, "neutral": 0, "negative": 0},
                "top_opinions": [],
                "avg_engagement": 0,
                "status": "no_data",
                "collected_at": datetime.now(timezone.utc).isoformat(),
            }

        sentiments = []
        engagements = []
        texts = []

        for p in posts:
            text = p.get("text") or p.get("full_text") or p.get("content") or ""
            texts.append(text)
            sent = self._simple_sentiment(text)
            sentiments.append(sent)

            eng = (
                p.get("like_count")
                or p.get("favorite_count")
                or p.get("likes")
                or 0
            ) + (p.get("retweet_count") or p.get("reposts") or 0) * 2
            engagements.append(eng)

        total = len(posts)
        counts = Counter(sentiments)
        pos_c = counts.get("positive", 0)
        neu_c = counts.get("neutral", 0)
        neg_c = counts.get("negative", 0)

        # 热度：帖子数 + 互动加权
        avg_eng = sum(engagements) / total if total else 0
        heat = min(100, int(total * 3 + avg_eng * 0.1))

        # 提取高频短观点（简单按长度过滤）
        short_ops = []
        for t in texts:
            t_clean = re.sub(r"http\S+", "", t).strip()
            if 10 < len(t_clean) < 120:
                short_ops.append(t_clean)
        top_ops = short_ops[:5]

        return {
            "home_team": home_team,
            "away_team": away_team,
            "total_posts": total,
            "heat_score": heat,
            "sentiment": {
                "positive": round(pos_c / total, 3),
                "neutral": round(neu_c / total, 3),
                "negative": round(neg_c / total, 3),
            },
            "sentiment_counts": {
                "positive": pos_c,
                "neutral": neu_c,
                "negative": neg_c,
            },
            "top_opinions": top_ops,
            "avg_engagement": round(avg_eng, 1),
            "status": "aggregated",
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }

    def collect_for_match(
        self,
        home_team: str,
        away_team: str,
        posts: List[Dict] = None,
        since_date: str = None,
    ) -> Dict[str, Any]:
        """
        对外接口。
        如果传入 posts 则直接聚合；否则返回提示状态。
        """
        if posts is not None:
            return self.aggregate(posts, home_team, away_team)

        return {
            "home_team": home_team,
            "away_team": away_team,
            "total_posts": 0,
            "heat_score": 0,
            "sentiment": {"positive": 0.0, "neutral": 0.0, "negative": 0.0},
            "top_opinions": [],
            "status": "need_x_posts",
            "note": "请先用 x_keyword_search 获取帖子，再传入 posts 参数或调用 aggregate()",
            "suggested_query": f'("{home_team}" OR "{away_team}") (preview OR prediction OR lineup OR injury) lang:en OR lang:zh',
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }

    def save(self, data: Dict, match_key: str, date_str: str = None) -> str:
        if date_str is None:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = out_dir / f"sentiment_{match_key}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


if __name__ == "__main__":
    c = SentimentCollector()
    # 模拟测试
    fake_posts = [
        {"text": "Tottenham will win easy, great form!", "like_count": 20},
        {"text": "Fulham can get a draw, Spurs weak defence", "like_count": 8},
        {"text": "Boring 1-1 probably", "like_count": 5},
    ]
    print(json.dumps(c.aggregate(fake_posts, "Tottenham", "Fulham"), ensure_ascii=False, indent=2))
