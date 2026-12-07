#!/usr/bin/env python3
"""
赛程采集模块 (football-data.org)
整改项1：当日赛程 + 联赛过滤 + 竞彩相关场次
"""

import os
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
import urllib.request
import urllib.error

from src.runtime_config import FOOTBALL_DATA_KEY_ENV, MissingApiCredentials, load_project_config
from src.utils import ensure_dir, get_data_dir


class FixtureCollector:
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
        except urllib.error.HTTPError as e:
            print(f"[FixtureCollector] HTTP Error {e.code}: {e.reason}")
            return None
        except Exception as e:
            print(f"[FixtureCollector] Request failed: {e}")
            return None

    def get_matches(
        self,
        date_from: str,
        date_to: str = None,
        status: str = "TIMED,SCHEDULED",
        competitions: str = None,
    ) -> List[Dict]:
        """获取指定日期范围的比赛"""
        if date_to is None:
            date_to = date_from
        params = {
            "dateFrom": date_from,
            "dateTo": date_to,
            "status": status,
        }
        if competitions:
            params["competitions"] = competitions
        data = self._request("/matches", params)
        if not data:
            return []
        return data.get("matches", [])

    def collect_today(self, target_date: str = None) -> Dict[str, Any]:
        """
        采集目标日（默认今天）的赛程
        重点过滤主流联赛
        """
        if target_date is None:
            # 按北京时间
            now = datetime.now(timezone(timedelta(hours=8)))
            target_date = now.strftime("%Y-%m-%d")

        # 为覆盖跨时区，取前后一天
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        date_from = (dt - timedelta(days=0)).strftime("%Y-%m-%d")
        date_to = (dt + timedelta(days=1)).strftime("%Y-%m-%d")

        matches = self.get_matches(date_from, date_to)

        # 过滤目标日的比赛
        filtered = []
        for m in matches:
            utc = m.get("utcDate", "")
            if target_date in utc or (dt + timedelta(days=1)).strftime("%Y-%m-%d") in utc:
                # 简单保留所有 TIMED/SCHEDULED
                if m.get("status") in ("TIMED", "SCHEDULED"):
                    filtered.append(self._simplify(m))

        result = {
            "target_date": target_date,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "count": len(filtered),
            "matches": filtered,
        }
        return result

    def _simplify(self, m: Dict) -> Dict:
        """精简字段"""
        return {
            "id": m.get("id"),
            "utcDate": m.get("utcDate"),
            "status": m.get("status"),
            "matchday": m.get("matchday"),
            "competition": {
                "id": m.get("competition", {}).get("id"),
                "name": m.get("competition", {}).get("name"),
                "code": m.get("competition", {}).get("code"),
            },
            "homeTeam": {
                "id": m.get("homeTeam", {}).get("id"),
                "name": m.get("homeTeam", {}).get("name"),
                "shortName": m.get("homeTeam", {}).get("shortName"),
                "tla": m.get("homeTeam", {}).get("tla"),
            },
            "awayTeam": {
                "id": m.get("awayTeam", {}).get("id"),
                "name": m.get("awayTeam", {}).get("name"),
                "shortName": m.get("awayTeam", {}).get("shortName"),
                "tla": m.get("awayTeam", {}).get("tla"),
            },
        }

    def save(self, data: Dict, date_str: str = None) -> str:
        if date_str is None:
            date_str = data.get("target_date") or datetime.now().strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, "fixtures.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path


if __name__ == "__main__":
    collector = FixtureCollector()
    data = collector.collect_today()
    print(f"采集到 {data['count']} 场比赛")
    path = collector.save(data)
    print(f"已保存: {path}")
