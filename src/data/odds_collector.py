#!/usr/bin/env python3
"""
赔率采集模块 (The Odds API)
整改项1：实时赔率 + 大小球 + 赔率变化记录
"""

import os
import json
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
import urllib.request
import urllib.parse
import urllib.error

from src.model.devig import de_vig_over_under
from src.runtime_config import MissingApiCredentials, ODDS_API_KEY_ENV, load_project_config
from src.utils import ensure_dir, get_data_dir


class OddsCollector:
    def __init__(self, config: Optional[Dict] = None):
        self.config = config or load_project_config()
        api_cfg = self.config["api"]["the_odds_api"]
        self.api_key = api_cfg.get("key") or ""
        self.base_url = api_cfg["base_url"]
        self.regions = api_cfg["regions"]
        self.markets = api_cfg["markets"]
        self.odds_format = api_cfg["odds_format"]

    def _request(self, endpoint: str, params: Dict = None) -> Any:
        if not self.api_key:
            raise MissingApiCredentials(f"{ODDS_API_KEY_ENV} is not set")
        params = dict(params or {})
        params["apiKey"] = self.api_key
        query = urllib.parse.urlencode(params)
        url = f"{self.base_url}{endpoint}?{query}"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            print(f"[OddsCollector] HTTP Error {e.code}: {e.reason}")
            return None
        except Exception as e:
            print(f"[OddsCollector] Request failed: {e}")
            return None

    def get_sports(self) -> List[Dict]:
        """获取可用体育项目"""
        return self._request("/sports") or []

    def get_odds(self, sport_key: str, regions: str = None) -> List[Dict]:
        """获取指定联赛赔率"""
        params = {
            "regions": regions or self.regions,
            "markets": self.markets,
            "oddsFormat": self.odds_format,
            "dateFormat": "iso",
        }
        data = self._request(f"/sports/{sport_key}/odds", params)
        return data or []

    def collect_today_major(self, sport_keys: List[str] = None) -> Dict[str, Any]:
        """
        采集今日主要联赛赔率
        返回结构化数据，方便后续模型使用
        """
        if sport_keys is None:
            sport_keys = [
                "soccer_epl",
                "soccer_spain_la_liga",
                "soccer_italy_serie_a",
                "soccer_germany_bundesliga",
                "soccer_france_ligue_one",
                "soccer_netherlands_eredivisie",
                "soccer_portugal_primeira_liga",
            ]

        result = {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "matches": [],
        }

        for sport in sport_keys:
            odds_list = self.get_odds(sport)
            if not odds_list:
                continue
            for m in odds_list:
                match_info = self._parse_match(m, sport)
                if match_info:
                    result["matches"].append(match_info)
            time.sleep(0.3)  # 避免限流

        return result

    def _parse_match(self, m: Dict, sport_key: str) -> Optional[Dict]:
        """解析单场比赛赔率，计算平均隐含概率"""
        try:
            home = m.get("home_team")
            away = m.get("away_team")
            commence = m.get("commence_time")
            bookmakers = m.get("bookmakers", [])

            if not bookmakers:
                return None

            h2h_prices = {"home": [], "draw": [], "away": []}
            totals_over = []
            totals_under = []

            for book in bookmakers:
                for market in book.get("markets", []):
                    if market["key"] == "h2h":
                        for o in market["outcomes"]:
                            name = o["name"]
                            price = o["price"]
                            if name == home:
                                h2h_prices["home"].append(price)
                            elif name == away:
                                h2h_prices["away"].append(price)
                            elif name.lower() in ("draw", "tie"):
                                h2h_prices["draw"].append(price)
                    elif market["key"] == "totals":
                        for o in market["outcomes"]:
                            if o["name"].lower() == "over":
                                totals_over.append(o["price"])
                            elif o["name"].lower() == "under":
                                totals_under.append(o["price"])

            def avg(lst):
                return round(sum(lst) / len(lst), 3) if lst else None

            avg_h2h = {k: avg(v) for k, v in h2h_prices.items()}
            # 隐含概率（去水）
            implied = {}
            if all(avg_h2h.values()):
                inv = {k: 1 / v for k, v in avg_h2h.items()}
                s = sum(inv.values())
                implied = {k: round(v / s, 4) for k, v in inv.items()}

            over_avg = avg(totals_over)
            under_avg = avg(totals_under)
            over_probability = (
                de_vig_over_under(over_avg, under_avg)
                if over_avg is not None and under_avg is not None
                else None
            )

            return {
                "sport_key": sport_key,
                "home_team": home,
                "away_team": away,
                "commence_time": commence,
                "avg_odds": avg_h2h,
                "implied_probs": implied,
                "totals": {
                    "over_avg": over_avg,
                    "under_avg": under_avg,
                    "over_implied": None if over_probability is None else round(over_probability, 4),
                },
                "bookmaker_count": len(bookmakers),
            }
        except Exception as e:
            print(f"[OddsCollector] Parse error: {e}")
            return None

    def save(self, data: Dict, date_str: str = None) -> str:
        """保存到 data/raw"""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, "odds.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


    def record_snapshot(self, data: Dict, date_str: str = None, tag: str = "prematch") -> str:
        """记录赔率快照，用于后续漂移计算"""
        if date_str is None:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, f"odds_snapshot_{tag}.json")
        payload = {
            "tag": tag,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "matches": data.get("matches", []),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path

    def compute_movement(
        self,
        open_snapshot_path: str,
        current_data: Dict,
    ) -> List[Dict]:
        """
        计算开盘 → 当前的赔率漂移
        返回每场比赛的漂移摘要
        """
        try:
            with open(open_snapshot_path, "r", encoding="utf-8") as f:
                open_data = json.load(f)
        except Exception:
            return []

        open_map = {}
        for m in open_data.get("matches", []):
            key = f"{m.get('home_team')}|{m.get('away_team')}"
            open_map[key] = m

        movements = []
        for m in current_data.get("matches", []):
            key = f"{m.get('home_team')}|{m.get('away_team')}"
            open_m = open_map.get(key)
            if not open_m or not open_m.get("implied_probs") or not m.get("implied_probs"):
                continue

            open_p = open_m["implied_probs"]
            cur_p = m["implied_probs"]
            drift = {
                "home": round(cur_p.get("home", 0) - open_p.get("home", 0), 4),
                "draw": round(cur_p.get("draw", 0) - open_p.get("draw", 0), 4),
                "away": round(cur_p.get("away", 0) - open_p.get("away", 0), 4),
            }
            signal = "stable"
            if drift["home"] >= 0.03:
                signal = "home_heating"
            elif drift["away"] >= 0.03:
                signal = "away_heating"
            elif drift["draw"] >= 0.03:
                signal = "draw_heating"
            elif drift["home"] <= -0.03:
                signal = "home_cooling"

            movements.append({
                "match": f"{m.get('home_team')} vs {m.get('away_team')}",
                "open_implied": open_p,
                "current_implied": cur_p,
                "drift": drift,
                "signal": signal,
            })
        return movements


if __name__ == "__main__":
    collector = OddsCollector()
    data = collector.collect_today_major()
    print(f"采集到 {len(data['matches'])} 场比赛赔率")
    path = collector.save(data)
    print(f"已保存: {path}")
    # 同时记录快照
    snap = collector.record_snapshot(data, tag="latest")
    print(f"快照已保存: {snap}")
