#!/usr/bin/env python3
"""
队名对齐工具 - 解决 football-data.org 与 The Odds API 队名不一致问题
使用官方 ID 优先，辅以别名模糊匹配
"""

from typing import Dict, List, Optional, Tuple
import re


# 常见队名别名映射（可继续扩展）
# key: 标准化短名 或 football-data shortName
TEAM_ALIASES: Dict[str, List[str]] = {
    # 英超
    "Arsenal": ["Arsenal", "Arsenal FC", "The Gunners"],
    "Chelsea": ["Chelsea", "Chelsea FC"],
    "Liverpool": ["Liverpool", "Liverpool FC", "The Reds"],
    "Manchester City": ["Man City", "Manchester City", "Manchester City FC", "City"],
    "Manchester United": ["Man United", "Manchester United", "Man Utd", "Manchester Utd", "United"],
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
    # 西甲
    "Real Madrid": ["Real Madrid", "Real Madrid CF", "Madrid"],
    "Barcelona": ["Barcelona", "FC Barcelona", "Barça", "Barca"],
    "Atletico Madrid": ["Atletico Madrid", "Atlético Madrid", "Atletico", "Atleti"],
    "Real Sociedad": ["Real Sociedad", "Sociedad"],
    "Sevilla": ["Sevilla", "Sevilla FC"],
    "Villarreal": ["Villarreal", "Villarreal CF"],
    "Athletic Club": ["Athletic Club", "Athletic Bilbao", "Athletic"],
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
    "Eintracht Frankfurt": ["Eintracht Frankfurt", "Frankfurt"],
    "Wolfsburg": ["Wolfsburg", "VfL Wolfsburg"],
    # 法甲
    "Paris Saint Germain": ["Paris Saint Germain", "PSG", "Paris SG", "Paris Saint-Germain"],
    "Marseille": ["Marseille", "Olympique Marseille", "OM"],
    "Lyon": ["Lyon", "Olympique Lyonnais", "OL"],
    "Monaco": ["Monaco", "AS Monaco"],
    "Lille": ["Lille", "LOSC Lille"],
    # 其他
    "Ajax": ["Ajax", "AFC Ajax"],
    "PSV": ["PSV", "PSV Eindhoven"],
    "Feyenoord": ["Feyenoord"],
    "Benfica": ["Benfica", "SL Benfica"],
    "Porto": ["Porto", "FC Porto"],
    "Sporting CP": ["Sporting CP", "Sporting Lisbon", "Sporting"],
}


def normalize(name: str) -> str:
    """简单标准化：去多余空格、转小写、去常见后缀"""
    if not name:
        return ""
    n = name.strip().lower()
    # 去掉常见后缀
    for suffix in [" fc", " cf", " afc", " sc", " bc", " united", " city", " hotspur"]:
        if n.endswith(suffix) and len(n) > len(suffix) + 2:
            n = n[: -len(suffix)].strip()
    # 去标点
    n = re.sub(r"[^\w\s]", "", n)
    n = re.sub(r"\s+", " ", n).strip()
    return n


def get_aliases(team_name: str) -> List[str]:
    """返回某队所有已知别名（包含自身）"""
    norm = normalize(team_name)
    aliases = [team_name]
    for canonical, als in TEAM_ALIASES.items():
        for a in als:
            if normalize(a) == norm or normalize(canonical) == norm:
                aliases.extend(als)
                aliases.append(canonical)
                break
    # 去重保序
    seen = set()
    result = []
    for a in aliases:
        k = normalize(a)
        if k and k not in seen:
            seen.add(k)
            result.append(a)
    return result


def teams_match(name1: str, name2: str, threshold: float = 0.6) -> bool:
    """
    判断两个队名是否指向同一支球队
    优先精确/别名匹配，其次子串包含
    """
    if not name1 or not name2:
        return False
    n1 = normalize(name1)
    n2 = normalize(name2)
    if n1 == n2:
        return True
    # 别名检查
    als1 = [normalize(a) for a in get_aliases(name1)]
    als2 = [normalize(a) for a in get_aliases(name2)]
    if set(als1) & set(als2):
        return True
    # 子串包含（较短的一方）
    if len(n1) >= 4 and len(n2) >= 4:
        if n1 in n2 or n2 in n1:
            return True
    return False


def find_best_match(
    target_name: str,
    candidates: List[str],
) -> Optional[str]:
    """在候选列表中找最佳匹配队名"""
    for c in candidates:
        if teams_match(target_name, c):
            return c
    return None


def match_fixture_to_odds(
    fixture_home: str,
    fixture_away: str,
    odds_matches: List[Dict],
) -> Optional[Dict]:
    """
    将 football-data 赛程与 Odds API 比赛对齐
    odds_matches 元素需含 home_team / away_team
    """
    for om in odds_matches:
        oh = om.get("home_team", "")
        oa = om.get("away_team", "")
        if teams_match(fixture_home, oh) and teams_match(fixture_away, oa):
            return om
        # 也尝试主客对调（极少数情况）
        if teams_match(fixture_home, oa) and teams_match(fixture_away, oh):
            return om
    return None
