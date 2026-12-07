#!/usr/bin/env python3
"""
近期战绩采集模块 (football-data.org)
整改项1：近5-10场战绩、积分榜、主客场差异
"""

import os
import json
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
import urllib.request
import urllib.error

from src.runtime_config import FOOTBALL_DATA_KEY_ENV, MissingApiCredentials, load_project_config
from src.utils import ensure_dir, get_data_dir


class FormCollector:
    def __init__(self, config: Optional[Dict] = None):
        self.config = config or load_project_config()
        api_cfg = self.config["api"]["football_data"]
        self.api_key = api_cfg.get("key") or ""
        self.base_url = api_cfg["base_url"]
        self.headers = {"X-Auth-Token": self.api_key} if self.api_key else {}

    def _request(self, endpoint: str, params: Dict = None) -> Any:
        if not self.api_key:
            raise MissingApiCredentials(f"{FOOTBALL_DATA_KEY_ENV} is not set")
        params = params or {}
        query = "&".join(f"{k}={v}" for k, v in params.items())
        url = f"{self.base_url}{endpoint}"
        if query:
            url += f"?{query}"
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except Exception as e:
            print(f"[FormCollector] Request failed: {e}")
            return None

    def get_team_recent_matches(self, team_id: int, limit: int = 6) -> List[Dict]:
        """获取球队最近完成的比赛"""
        data = self._request(
            f"/teams/{team_id}/matches",
            {"status": "FINISHED", "limit": limit}
        )
        if not data:
            return []
        return data.get("matches", [])

    def get_standings(self, competition_code: str) -> List[Dict]:
        """获取联赛积分榜"""
        # competition_code 如 PL, PD, SA, BL1...
        data = self._request(f"/competitions/{competition_code}/standings")
        if not data:
            return []
        standings = data.get("standings", [])
        if standings and standings[0].get("type") == "TOTAL":
            return standings[0].get("table", [])
        return []

    def collect_for_match(
        self,
        home_id: int,
        away_id: int,
        competition_code: str = None,
        limit: int = 5,
    ) -> Dict[str, Any]:
        """为单场比赛采集双方近期战绩 + 积分榜位置"""
        home_matches = self.get_team_recent_matches(home_id, limit)
        away_matches = self.get_team_recent_matches(away_id, limit)

        result = {
            "home": {
                "team_id": home_id,
                "recent": [self._simplify_match(m, home_id) for m in home_matches],
                "form_string": self._form_string(home_matches, home_id),
            },
            "away": {
                "team_id": away_id,
                "recent": [self._simplify_match(m, away_id) for m in away_matches],
                "form_string": self._form_string(away_matches, away_id),
            },
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }

        if competition_code:
            table = self.get_standings(competition_code)
            for row in table:
                tid = row.get("team", {}).get("id")
                if tid == home_id:
                    result["home"]["standing"] = {
                        "position": row.get("position"),
                        "points": row.get("points"),
                        "played": row.get("playedGames"),
                        "gd": row.get("goalDifference"),
                    }
                elif tid == away_id:
                    result["away"]["standing"] = {
                        "position": row.get("position"),
                        "points": row.get("points"),
                        "played": row.get("playedGames"),
                        "gd": row.get("goalDifference"),
                    }

        return result

    def _simplify_match(self, m: Dict, team_id: int) -> Dict:
        home = m.get("homeTeam", {})
        away = m.get("awayTeam", {})
        score = m.get("score", {}).get("fullTime", {})
        is_home = home.get("id") == team_id
        return {
            "date": m.get("utcDate", "")[:10],
            "home": home.get("shortName"),
            "away": away.get("shortName"),
            "score": f"{score.get('home')}-{score.get('away')}",
            "result": self._result_for_team(score, is_home),
            "is_home": is_home,
        }

    def _result_for_team(self, score: Dict, is_home: bool) -> str:
        h = score.get("home")
        a = score.get("away")
        if h is None or a is None:
            return "?"
        if is_home:
            if h > a:
                return "W"
            elif h < a:
                return "L"
            else:
                return "D"
        else:
            if a > h:
                return "W"
            elif a < h:
                return "L"
            else:
                return "D"

    def _form_string(self, matches: List[Dict], team_id: int) -> str:
        """生成类似 WWDLW 的近期状态字符串"""
        results = []
        for m in matches:
            home = m.get("homeTeam", {})
            score = m.get("score", {}).get("fullTime", {})
            is_home = home.get("id") == team_id
            results.append(self._result_for_team(score, is_home))
        return "".join(results)

    def save(self, data: Dict, match_key: str, date_str: str = None) -> str:
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, f"form_{match_key}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


if __name__ == "__main__":
    # 示例：阿森纳(57) vs 曼城(65)
    collector = FormCollector()
    data = collector.collect_for_match(57, 65, competition_code="PL")
    print(json.dumps(data, ensure_ascii=False, indent=2))
