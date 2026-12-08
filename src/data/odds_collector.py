#!/usr/bin/env python3
"""
赔率采集模块 (The Odds API)

实时胜平负和大小球。每次 ``/odds`` 的额度是 regions 个数乘 markets 个数。
``/sports`` 和 ``/sports/{sport}/events`` 不消耗额度。401 INVALID_KEY、
MISSING_KEY、DEACTIVATED_KEY 和 OUT_OF_USAGE_CREDITS 会停止后续联赛请求，
但不把进程打崩。日志和 odds_meta.json 不会写入密钥或带 apiKey 的完整 URL。
"""

import os
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, NamedTuple, Optional, Any
import urllib.request
import urllib.parse
import urllib.error

from src.model.devig import de_vig_over_under
from src.runtime_config import MissingApiCredentials, ODDS_API_KEY_ENV, load_project_config
from src.utils import ensure_dir, get_data_dir


# football-data.org competition code -> The Odds API sport key.
# J1 is supported but omitted from the default request list so a busy day
# stays inside the free 500-credit month. See README for the arithmetic.
LEAGUE_TO_SPORT: Dict[str, str] = {
    "PL": "soccer_epl",
    "PD": "soccer_spain_la_liga",
    "SA": "soccer_italy_serie_a",
    "BL1": "soccer_germany_bundesliga",
    "FL1": "soccer_france_ligue_one",
    "DED": "soccer_netherlands_eredivisie",
    "PPL": "soccer_portugal_primeira_liga",
    "ELC": "soccer_efl_champ",
    "J1": "soccer_japan_j_league",
}
SPORT_TO_LEAGUE: Dict[str, str] = {sport: league for league, sport in LEAGUE_TO_SPORT.items()}

# 1 region x 2 markets x 8 leagues = 16 credits if every league is billed.
# 16 x 30 = 480, under the free Starter cap of 500.
DEFAULT_SPORT_KEYS: List[str] = [
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_france_ligue_one",
    "soccer_netherlands_eredivisie",
    "soccer_portugal_primeira_liga",
    "soccer_efl_champ",
]

_FATAL_CODES = {
    "MISSING_KEY",
    "INVALID_KEY",
    "DEACTIVATED_KEY",
    "OUT_OF_USAGE_CREDITS",
}
_HINTS = {
    "MISSING_KEY": "API key is missing. Set THE_ODDS_API_KEY.",
    "INVALID_KEY": "API key is invalid. Check THE_ODDS_API_KEY.",
    "DEACTIVATED_KEY": "API key is deactivated.",
    "OUT_OF_USAGE_CREDITS": "monthly credits are exhausted.",
    "EXCEEDED_FREQ_LIMIT": "rate limited.",
}
_QUOTA_HEADERS = (
    ("requests_remaining", "x-requests-remaining"),
    ("requests_used", "x-requests-used"),
    ("requests_last", "x-requests-last"),
)
_QUERY_MARK = "api" + "Key="
_BEIJING = timezone(timedelta(hours=8))


class OddsSourceError(RuntimeError):
    """Keys mode got no usable odds. The message does not include an API key."""


class OddsHttpResult(NamedTuple):
    status: Optional[int]
    body: Any
    error_code: Optional[str]
    message: Optional[str]
    fatal: bool
    quota: Dict[str, Optional[str]]


def quota_cost(regions: str, markets: str) -> int:
    """Credits for one /odds call: number of regions times number of markets."""
    region_count = len([part for part in str(regions or "").split(",") if part.strip()])
    market_count = len([part for part in str(markets or "").split(",") if part.strip()])
    return region_count * market_count


def redact_secrets(text: str, secret: str) -> str:
    """Drop a key value and any apiKey query from text that might be logged."""
    cleaned = text or ""
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
        encoded = urllib.parse.quote_plus(secret)
        if encoded and encoded != secret:
            cleaned = cleaned.replace(encoded, "[REDACTED]")
    if _QUERY_MARK.lower() in cleaned.lower():
        cleaned = re.sub(
            re.escape(_QUERY_MARK) + r"[^&\s\"']+",
            _QUERY_MARK + "[REDACTED]",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def _show(value: Optional[str]) -> str:
    return "n/a" if value is None or value == "" else str(value)


def _quota_headers(headers: Any) -> Dict[str, Optional[str]]:
    found = {name: None for name, _header in _QUOTA_HEADERS}
    if headers is None or not hasattr(headers, "items"):
        return found
    try:
        pairs = list(headers.items())
    except Exception:
        return found
    lowered = {str(key).lower(): str(value).strip() for key, value in pairs}
    for name, header in _QUOTA_HEADERS:
        text = lowered.get(header)
        found[name] = text or None
    return found


def _error_parts(raw: str) -> tuple:
    if not raw:
        return None, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(parsed, dict):
        return None, None
    code = parsed.get("error_code")
    message = parsed.get("message")
    code_text = str(code).strip() if isinstance(code, str) and code.strip() else None
    message_text = str(message).strip() if isinstance(message, str) and message.strip() else None
    return code_text, message_text


def _is_fatal(status: Optional[int], error_code: Optional[str]) -> bool:
    if error_code in _FATAL_CODES:
        return True
    return status == 401


def _format_line(
    endpoint: str,
    status: Optional[int],
    error_code: Optional[str],
    message: str,
    fatal: bool,
    quota: Dict[str, Optional[str]],
) -> str:
    quota_text = (
        "quota remaining="
        + _show(quota.get("requests_remaining"))
        + " used="
        + _show(quota.get("requests_used"))
        + " last="
        + _show(quota.get("requests_last"))
    )
    if status == 200 and not error_code:
        return f"GET {endpoint} -> 200 {quota_text}"
    if status == 429:
        label = error_code or "rate limited"
    else:
        label = error_code or "error"
    hint = _HINTS.get(error_code or "")
    if status == 429 and not hint:
        hint = "rate limited."
    if status == 401 and not hint:
        hint = "unauthorized."
    bits = [f"GET {endpoint} -> {status} {label}"]
    if hint:
        bits.append(hint)
    if message and message != hint:
        bits.append(message)
    if fatal:
        bits.append("Stopping further league calls.")
    bits.append(quota_text)
    return " ".join(bits)


def _beijing_today() -> str:
    return datetime.now(_BEIJING).strftime("%Y-%m-%d")


def _beijing_day(commence_time: Any) -> Optional[str]:
    if not isinstance(commence_time, str) or not commence_time.strip():
        return None
    text = commence_time.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(_BEIJING).strftime("%Y-%m-%d")


def events_cover_date(body: Any, target_date: Optional[str]) -> Optional[bool]:
    """True when this league should be billed. False skips the /odds call.

    None means the events payload was not a usable list, so the caller
    still requests odds rather than dropping a league on a parse failure.
    """
    if not isinstance(body, list):
        return None
    if not body:
        return False
    if not target_date:
        return True
    saw_time = False
    for event in body:
        if not isinstance(event, dict):
            continue
        day = _beijing_day(event.get("commence_time"))
        if day is None:
            continue
        saw_time = True
        if day == target_date:
            return True
    if not saw_time:
        return None
    return False


def _sport_keys_from_config(api_cfg: Dict) -> List[str]:
    raw = api_cfg.get("sports") if isinstance(api_cfg, dict) else None
    if isinstance(raw, list):
        keys = [str(item).strip() for item in raw if str(item).strip()]
        if keys:
            return keys
    if isinstance(raw, str) and raw.strip():
        keys = [part.strip() for part in raw.split(",") if part.strip()]
        if keys:
            return keys
    return list(DEFAULT_SPORT_KEYS)


class OddsCollector:
    def __init__(self, config: Optional[Dict] = None):
        self.config = config or load_project_config()
        api_cfg = self.config["api"]["the_odds_api"]
        self.api_key = api_cfg.get("key") or ""
        self.base_url = str(api_cfg["base_url"]).rstrip("/")
        self.regions = api_cfg["regions"]
        self.markets = api_cfg["markets"]
        self.odds_format = api_cfg["odds_format"]
        self.sport_keys = _sport_keys_from_config(api_cfg)
        try:
            self.pause_seconds = float(api_cfg.get("pause_seconds", 0.3))
        except (TypeError, ValueError):
            self.pause_seconds = 0.3
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        self._halt = False
        self._fatal_code: Optional[str] = None
        self._calls: List[Dict[str, Any]] = []
        self._skipped_inactive: List[str] = []
        self._skipped_no_events: List[str] = []
        self._quota: Dict[str, Optional[str]] = {
            "requests_remaining": None,
            "requests_used": None,
            "requests_last": None,
        }

    def _log(self, message: str) -> None:
        print("[OddsCollector] " + redact_secrets(message, self.api_key))

    def _remember_quota(self, quota: Dict[str, Optional[str]]) -> None:
        for name, value in quota.items():
            if value is not None:
                self._quota[name] = value

    def _scrub(self, value: Any) -> Any:
        secret = self.api_key or ""
        if isinstance(value, dict):
            cleaned = {}
            for key, item in value.items():
                if str(key).lower() in {"apikey", "api_key"}:
                    continue
                cleaned[key] = self._scrub(item)
            return cleaned
        if isinstance(value, list):
            return [self._scrub(item) for item in value]
        if isinstance(value, str):
            return redact_secrets(value, secret)
        return value

    def _record(
        self,
        endpoint: str,
        status: Optional[int],
        error_code: Optional[str],
        message: Optional[str],
        fatal: bool,
        quota: Dict[str, Optional[str]],
    ) -> None:
        self._remember_quota(quota)
        safe_message = redact_secrets(message or "", self.api_key)
        if len(safe_message) > 300:
            safe_message = safe_message[:300]
        self._calls.append(
            {
                "endpoint": endpoint,
                "status": status,
                "error_code": error_code,
                "fatal": fatal,
                "message": safe_message or None,
                "quota": {
                    "requests_remaining": quota.get("requests_remaining"),
                    "requests_used": quota.get("requests_used"),
                    "requests_last": quota.get("requests_last"),
                },
            }
        )
        self._log(_format_line(endpoint, status, error_code, safe_message, fatal, quota))

    def _request(self, endpoint: str, params: Dict = None) -> OddsHttpResult:
        if not self.api_key:
            raise MissingApiCredentials(f"{ODDS_API_KEY_ENV} is not set")
        query = dict(params or {})
        query["apiKey"] = self.api_key
        url = f"{self.base_url}{endpoint}?{urllib.parse.urlencode(query)}"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                quota = _quota_headers(resp.headers)
                status = int(getattr(resp, "status", 200) or 200)
                try:
                    payload = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    self._record(endpoint, status, None, "Response body was not JSON", False, quota)
                    return OddsHttpResult(status, None, None, "invalid_json", False, quota)
                self._record(endpoint, status, None, None, False, quota)
                return OddsHttpResult(status, payload, None, None, False, quota)
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", errors="replace")
            except Exception:
                raw = ""
            error_code, message = _error_parts(raw)
            fatal = _is_fatal(exc.code, error_code)
            quota = _quota_headers(getattr(exc, "headers", None))
            self._record(endpoint, exc.code, error_code, message, fatal, quota)
            if fatal:
                self._halt = True
                self._fatal_code = error_code or f"http_{exc.code}"
            return OddsHttpResult(exc.code, None, error_code, message, fatal, quota)
        except Exception as exc:
            self._record(endpoint, None, None, str(exc), False, _quota_headers(None))
            return OddsHttpResult(None, None, None, None, False, _quota_headers(None))

    def get_sports(self) -> List[Dict]:
        """获取可用体育项目。``all=true`` 才带出休赛中的联赛及其 active 标记。"""
        result = self._request("/sports", {"all": "true"})
        if isinstance(result.body, list):
            return result.body
        return []

    def get_odds(self, sport_key: str, regions: str = None) -> List[Dict]:
        """获取指定联赛赔率"""
        if self._halt:
            return []
        params = {
            "regions": regions or self.regions,
            "markets": self.markets,
            "oddsFormat": self.odds_format,
            "dateFormat": "iso",
        }
        result = self._request(f"/sports/{sport_key}/odds", params)
        if isinstance(result.body, list):
            return result.body
        return []

    def collect_today_major(
        self,
        sport_keys: List[str] = None,
        target_date: str = None,
    ) -> Dict[str, Any]:
        """
        采集目标北京日有赛程的联赛赔率。

        先读不耗额度的 ``/sports?all=true``，跳过 active 为 false 的联赛；
        再读 ``/events``，没有落在目标北京日的场次也不请求 ``/odds``。
        """
        if not self.api_key:
            raise MissingApiCredentials(f"{ODDS_API_KEY_ENV} is not set")
        self._reset_run_state()
        if sport_keys is None:
            selected = list(self.sport_keys)
        else:
            selected = [str(item).strip() for item in sport_keys if str(item).strip()]
        day = target_date or _beijing_today()
        result: Dict[str, Any] = {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "matches": [],
        }

        sports_result = self._request("/sports", {"all": "true"})
        active_keys = None
        if isinstance(sports_result.body, list):
            active_keys = {
                item.get("key")
                for item in sports_result.body
                if isinstance(item, dict) and item.get("key") and item.get("active") is not False
            }

        for sport in selected:
            if self._halt:
                break
            if active_keys is not None and sport not in active_keys:
                self._skipped_inactive.append(sport)
                self._log(f"skip {sport}: inactive on /sports (no quota charge)")
                continue
            events_result = self._request(f"/sports/{sport}/events", {"dateFormat": "iso"})
            if self._halt:
                break
            if events_result.status == 200 and events_cover_date(events_result.body, day) is False:
                self._skipped_no_events.append(sport)
                self._log(f"skip {sport}: no events on {day} (odds call not sent)")
                continue
            odds_list = self.get_odds(sport)
            if self.pause_seconds > 0 and not self._halt:
                time.sleep(self.pause_seconds)
            if not odds_list:
                continue
            for match in odds_list:
                match_info = self._parse_match(match, sport)
                if match_info:
                    result["matches"].append(match_info)

        return self._finish(result, selected, day)

    def _finish(self, result: Dict[str, Any], selected: List[str], day: str) -> Dict[str, Any]:
        matches = result["matches"]
        odds_calls = sum(1 for call in self._calls if str(call.get("endpoint", "")).endswith("/odds"))
        if matches:
            reason = None
        elif self._fatal_code:
            reason = self._fatal_code
        elif selected and len(self._skipped_inactive) == len(selected) and odds_calls == 0:
            reason = "inactive"
        elif selected and self._skipped_no_events and odds_calls == 0:
            reason = "no_events"
        else:
            reason = "zero_odds"
        meta = {
            "usable": bool(matches),
            "fatal": bool(self._fatal_code) and not matches,
            "unusable_reason": reason,
            "stopped_reason": self._fatal_code,
            "target_date": day,
            "regions": self.regions,
            "markets": self.markets,
            "credits_per_odds_call": quota_cost(self.regions, self.markets),
            "configured_sports": list(selected),
            "odds_calls": odds_calls,
            "skipped_inactive": list(self._skipped_inactive),
            "skipped_no_events": list(self._skipped_no_events),
            "quota": {
                "requests_remaining": self._quota.get("requests_remaining"),
                "requests_used": self._quota.get("requests_used"),
                "requests_last": self._quota.get("requests_last"),
            },
            "calls": self._calls,
        }
        result["meta"] = self._scrub(meta)
        self._log(
            "采集完成 matches="
            + str(len(matches))
            + " usable="
            + ("true" if matches else "false")
            + " reason="
            + (reason or "ok")
            + " stopped="
            + (self._fatal_code or "no")
            + " quota remaining="
            + _show(self._quota.get("requests_remaining"))
            + " used="
            + _show(self._quota.get("requests_used"))
            + " last="
            + _show(self._quota.get("requests_last"))
        )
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

            parsed = {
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
            league = SPORT_TO_LEAGUE.get(sport_key)
            if league:
                parsed["league"] = league
            return parsed
        except Exception as exc:
            self._log(f"Parse error: {exc}")
            return None

    def save(self, data: Dict, date_str: str = None) -> str:
        """保存到 data/raw"""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, "odds.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self._scrub(data), f, ensure_ascii=False, indent=2)
        return path

    def save_meta(self, data: Dict, date_str: str = None) -> str:
        """Write quota headers and skip reasons for this run. No API key."""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")
        meta = data.get("meta") if isinstance(data, dict) else {}
        if not isinstance(meta, dict):
            meta = {}
        payload = self._scrub(
            {
                "collected_at": data.get("collected_at") if isinstance(data, dict) else None,
                **meta,
            }
        )
        out_dir = ensure_dir(get_data_dir("raw", date_str))
        path = os.path.join(out_dir, "odds_meta.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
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
            json.dump(self._scrub(payload), f, ensure_ascii=False, indent=2)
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
    meta_path = collector.save_meta(data)
    print(f"额度摘要: {meta_path}")
    snap = collector.record_snapshot(data, tag="latest")
    print(f"快照已保存: {snap}")
