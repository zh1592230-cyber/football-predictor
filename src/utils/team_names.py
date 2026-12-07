#!/usr/bin/env python3
"""
队名对齐工具 - 解决 football-data.org 与 The Odds API 队名不一致问题

匹配只接受标准化后的全名相等，或别名表里的同一支球队。
不删 united / city / hotspur 这类区分队名的词，也不做子串包含。
"""

from typing import Dict, List, Optional, Tuple
import re

from src.utils.jingcai_aliases import CN_PAIRS, MORE_ALIASES


# 常见队名别名映射（可继续扩展）
# key: 规范名。同一个 key 下的写法指向同一支球队。
# 不收录单独的 City / United：那会把曼城和曼联，以及所有 *City / *United 混成一队。
TEAM_ALIASES: Dict[str, List[str]] = {
    # 英超 / 英冠里容易撞名的队单独成条
    "Arsenal": ["Arsenal", "Arsenal FC", "The Gunners"],
    "Chelsea": ["Chelsea", "Chelsea FC"],
    "Liverpool": ["Liverpool", "Liverpool FC", "The Reds"],
    "Manchester City": ["Man City", "Manchester City", "Manchester City FC"],
    "Manchester United": [
        "Man United",
        "Manchester United",
        "Man Utd",
        "Manchester Utd",
        "Manchester United FC",
    ],
    "Tottenham": ["Tottenham", "Tottenham Hotspur", "Tottenham Hotspur FC", "Spurs"],
    "Newcastle": ["Newcastle", "Newcastle United", "Newcastle United FC"],
    "Aston Villa": ["Aston Villa", "Villa"],
    "West Ham": ["West Ham", "West Ham United", "West Ham United FC"],
    "Brighton": ["Brighton", "Brighton & Hove Albion", "Brighton and Hove Albion"],
    "Crystal Palace": ["Crystal Palace", "Palace"],
    "Fulham": ["Fulham", "Fulham FC"],
    "Brentford": ["Brentford", "Brentford FC"],
    "Wolves": ["Wolves", "Wolverhampton", "Wolverhampton Wanderers"],
    "Everton": ["Everton", "Everton FC"],
    "Nottingham Forest": ["Nottingham Forest", "Nott'm Forest", "Forest", "Nottingham"],
    "Bournemouth": ["Bournemouth", "AFC Bournemouth"],
    "Leicester": ["Leicester", "Leicester City"],
    "Southampton": ["Southampton", "Southampton FC"],
    "Ipswich": ["Ipswich", "Ipswich Town"],
    "Leeds": ["Leeds", "Leeds United"],
    "Sunderland": ["Sunderland", "Sunderland AFC"],
    "Hull": ["Hull", "Hull City"],
    "Coventry": ["Coventry", "Coventry City"],
    "Sheffield United": ["Sheffield United", "Sheffield United FC", "Sheffield Utd", "Sheff Utd"],
    "Sheffield Wednesday": [
        "Sheffield Wednesday",
        "Sheffield Wed",
        "Sheffield Weds",
        "Sheff Wed",
    ],
    "Bristol City": ["Bristol City", "Bristol City FC"],
    "Bristol Rovers": ["Bristol Rovers", "Bristol Rovers FC", "Bristol Rvs"],
    # 西甲
    "Real Madrid": ["Real Madrid", "Real Madrid CF", "Madrid"],
    "Barcelona": ["Barcelona", "FC Barcelona", "Barça", "Barca"],
    "Atletico Madrid": [
        "Atletico Madrid",
        "Atlético Madrid",
        "Atletico",
        "Atleti",
        "Ath Madrid",
    ],
    "Real Sociedad": ["Real Sociedad", "Sociedad"],
    "Sevilla": ["Sevilla", "Sevilla FC"],
    "Villarreal": ["Villarreal", "Villarreal CF"],
    "Athletic Club": ["Athletic Club", "Athletic Bilbao", "Athletic", "Ath Bilbao"],
    "Real Betis": ["Real Betis", "Betis"],
    # 意甲
    "Inter": ["Inter", "Inter Milan", "FC Internazionale", "Internazionale"],
    "AC Milan": ["AC Milan", "Milan", "Milan AC"],
    "Juventus": ["Juventus", "Juve"],
    "Napoli": ["Napoli", "SSC Napoli"],
    "Roma": ["Roma", "AS Roma"],
    "Lazio": ["Lazio", "SS Lazio"],
    "Atalanta": ["Atalanta", "Atalanta BC"],
    "Fiorentina": ["Fiorentina", "ACF Fiorentina"],
    # 德甲
    "Bayern Munich": ["Bayern Munich", "Bayern München", "Bayern", "FC Bayern"],
    "Borussia Dortmund": ["Borussia Dortmund", "Dortmund", "BVB"],
    "RB Leipzig": ["RB Leipzig", "Leipzig"],
    "Bayer Leverkusen": ["Bayer Leverkusen", "Leverkusen"],
    "Eintracht Frankfurt": ["Eintracht Frankfurt", "Frankfurt", "Ein Frankfurt"],
    "Wolfsburg": ["Wolfsburg", "VfL Wolfsburg"],
    # 法甲
    "Paris Saint Germain": ["Paris Saint Germain", "PSG", "Paris SG", "Paris Saint-Germain"],
    "Marseille": ["Marseille", "Olympique Marseille", "OM"],
    "Lyon": ["Lyon", "Olympique Lyonnais", "Olympique Lyon", "OL"],
    "Monaco": ["Monaco", "AS Monaco"],
    "Lille": ["Lille", "LOSC Lille"],
    # 其他
    "Ajax": ["Ajax", "AFC Ajax"],
    "PSV": ["PSV", "PSV Eindhoven"],
    "Feyenoord": ["Feyenoord"],
    "Benfica": ["Benfica", "SL Benfica"],
    "Porto": ["Porto", "FC Porto"],
    "Sporting CP": ["Sporting CP", "Sporting Lisbon", "Sporting", "Sp Lisbon"],
}


def _extend_aliases() -> None:
    """Add explicit spellings. A repeated alias for two clubs fails at index build."""
    for canonical, aliases in MORE_ALIASES.items():
        bucket = TEAM_ALIASES.setdefault(canonical, [])
        for alias in (canonical, *aliases):
            if alias not in bucket:
                bucket.append(alias)


def _cn_map(pairs: tuple[tuple[str, str], ...]) -> Dict[str, str]:
    mapped: Dict[str, str] = {}
    for zh, csv_name in pairs:
        previous = mapped.get(zh)
        if previous is not None and previous != csv_name:
            raise ValueError(f"chinese alias collision: {zh!r} is {previous!r} and {csv_name!r}")
        mapped[zh] = csv_name
    return mapped


_extend_aliases()
CN_TEAM_NAMES: Dict[str, str] = _cn_map(CN_PAIRS)


# 机构后缀可以去掉。united / city / hotspur / wednesday / rovers 用来区分球队，必须留下。
_ORG_SUFFIXES = (" fc", " cf", " afc", " sc", " bc")


def normalize(name: str) -> str:
    """小写、去标点、去 FC/CF/AFC 等机构后缀。保留 united、city、hotspur。"""
    if not name:
        return ""
    n = name.strip().lower()
    n = re.sub(r"[^\w\s]", "", n)
    n = re.sub(r"\s+", " ", n).strip()
    changed = True
    while changed:
        changed = False
        for suffix in _ORG_SUFFIXES:
            if n.endswith(suffix) and len(n) > len(suffix) + 2:
                n = n[: -len(suffix)].strip()
                changed = True
                break
    return n


def _build_alias_index() -> Dict[str, str]:
    index: Dict[str, str] = {}
    for canonical, aliases in TEAM_ALIASES.items():
        for alias in [canonical, *aliases]:
            key = normalize(alias)
            if not key:
                continue
            owner = index.get(key)
            if owner is not None and owner != canonical:
                raise ValueError(f"alias collision: {alias!r} is both {owner!r} and {canonical!r}")
            index[key] = canonical
    return index


_ALIAS_INDEX = _build_alias_index()


def canonical_team(name: str) -> str:
    """别名表中的规范名；未知队名则返回标准化字符串，便于相等比较。"""
    key = normalize(name)
    if not key:
        return ""
    return _ALIAS_INDEX.get(key, key)


def get_aliases(team_name: str) -> List[str]:
    """返回某队所有已知别名（包含自身）"""
    norm = normalize(team_name)
    canonical = _ALIAS_INDEX.get(norm)
    aliases = [team_name]
    if canonical:
        aliases.append(canonical)
        aliases.extend(TEAM_ALIASES.get(canonical, []))
    seen = set()
    result = []
    for alias in aliases:
        key = normalize(alias)
        if key and key not in seen:
            seen.add(key)
            result.append(alias)
    return result


def teams_match(name1: str, name2: str, threshold: float = 0.6) -> bool:
    """
    判断两个队名是否指向同一支球队。

    只接受标准化全名相等，或别名表指向同一规范名。
    threshold 保留给旧调用方，不再做模糊或子串匹配。
    """
    if threshold < 0:
        return False
    if not name1 or not name2:
        return False
    left = canonical_team(name1)
    right = canonical_team(name2)
    return bool(left) and left == right


def find_best_match(
    target_name: str,
    candidates: List[str],
) -> Optional[str]:
    """在候选列表中找最佳匹配队名"""
    for candidate in candidates:
        if teams_match(target_name, candidate):
            return candidate
    return None


def align_fixture_odds(
    fixture_home: str,
    fixture_away: str,
    odds_matches: List[Dict],
) -> Tuple[Optional[Dict], Optional[str]]:
    """
    按主客方向对齐赔率。

    返回 (赔率行, None) 表示方向一致。
    返回 (None, "home_away_swapped") 表示只找到主客对调的一场，调用方必须跳过。
    返回 (None, None) 表示没有对上。
    """
    swapped: Optional[Dict] = None
    for odds_match in odds_matches:
        odds_home = odds_match.get("home_team", "")
        odds_away = odds_match.get("away_team", "")
        if teams_match(fixture_home, odds_home) and teams_match(fixture_away, odds_away):
            return odds_match, None
        if swapped is None and teams_match(fixture_home, odds_away) and teams_match(fixture_away, odds_home):
            swapped = odds_match
    if swapped is not None:
        return None, "home_away_swapped"
    return None, None


def match_fixture_to_odds(
    fixture_home: str,
    fixture_away: str,
    odds_matches: List[Dict],
) -> Optional[Dict]:
    """
    将赛程与赔率对齐。主客对调的赔率不返回，并打印跳过原因。
    """
    matched, reason = align_fixture_odds(fixture_home, fixture_away, odds_matches)
    if reason == "home_away_swapped":
        print(
            f"  ✗ 跳过赔率 {fixture_home} vs {fixture_away}: home_away_swapped"
        )
        return None
    return matched


def _assert_cn_links() -> None:
    for zh, csv_name in CN_TEAM_NAMES.items():
        if not teams_match(zh, csv_name):
            raise ValueError(f"chinese alias {zh!r} is not linked to {csv_name!r}")


_assert_cn_links()
