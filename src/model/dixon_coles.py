"""Dixon-Coles attack/defence fit by maximum likelihood.

Each league is fit on its own. The rate for a match is

    lambda = exp(attack_home + defence_away + home_advantage)
    mu     = exp(attack_away + defence_home)

``defence`` is a concession rate: a larger value means a weaker defence.
Attack parameters in a league are constrained to sum to zero, which removes
the shift that leaves both rates unchanged. ``rho`` is the Dixon-Coles
low-score correction. Match weights are ``exp(-xi * days before the newest
match in the fitting sample)``. ``xi`` is chosen by the profile likelihood
on a later slice of that same sample, then the other parameters are refit
on the whole sample. The slice is always earlier than any match the caller
left out, so a walk-forward caller that passes only past matches does not
leak future results.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable, Sequence

from src.data.public_history import CN_TEAM_NAMES
from src.utils.team_names import teams_match

XI_GRID: tuple[float, ...] = (0.0, 0.001, 0.002, 0.004, 0.008)
MIN_LEAGUE_MATCHES = 80


@dataclass
class _Row:
    home: int
    away: int
    hg: int
    ag: int
    days: float


def _parse_day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _clip(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _dc_parts(hg: int, ag: int, lam: float, mu: float, rho: float) -> tuple[float, float, float, float, float, float, float] | None:
    """Log-density pieces and derivatives in lambda, mu, and rho.

    The returned log-density omits nothing from the Poisson-tau pmf. The
    derivatives are ready for a Newton step on the log-linear rates.
    """
    if lam <= 0.0 or mu <= 0.0:
        return None
    if hg == 0 and ag == 0:
        tau = 1.0 - lam * mu * rho
        dtau_dlam = -mu * rho
        dtau_dmu = -lam * rho
        dtau_drho = -lam * mu
    elif hg == 0 and ag == 1:
        tau = 1.0 + lam * rho
        dtau_dlam = rho
        dtau_dmu = 0.0
        dtau_drho = lam
    elif hg == 1 and ag == 0:
        tau = 1.0 + mu * rho
        dtau_dlam = 0.0
        dtau_dmu = rho
        dtau_drho = mu
    elif hg == 1 and ag == 1:
        tau = 1.0 - rho
        dtau_dlam = 0.0
        dtau_dmu = 0.0
        dtau_drho = -1.0
    else:
        tau = 1.0
        dtau_dlam = 0.0
        dtau_dmu = 0.0
        dtau_drho = 0.0
    if tau <= 1e-12 or not math.isfinite(tau):
        return None
    log_tau = math.log(tau)
    inv_tau = 1.0 / tau
    g_lam = inv_tau * dtau_dlam - 1.0 + hg / lam
    g_mu = inv_tau * dtau_dmu - 1.0 + ag / mu
    g_rho = inv_tau * dtau_drho
    h_lam = -((dtau_dlam * inv_tau) ** 2) - hg / (lam * lam)
    h_mu = -((dtau_dmu * inv_tau) ** 2) - ag / (mu * mu)
    h_rho = -((dtau_drho * inv_tau) ** 2)
    log_p = (
        log_tau
        - lam
        + hg * math.log(lam)
        - math.lgamma(hg + 1)
        - mu
        + ag * math.log(mu)
        - math.lgamma(ag + 1)
    )
    if not math.isfinite(log_p):
        return None
    return log_p, g_lam, g_mu, g_rho, h_lam, h_mu, h_rho


def _prepare(rows: Sequence[dict[str, Any]], names: list[str] | None = None) -> tuple[list[str], list[_Row]]:
    kept: list[tuple[date, str, str, int, int]] = []
    for row in rows:
        played = _parse_day(row.get("date"))
        home = str(row.get("home") or "").strip()
        away = str(row.get("away") or "").strip()
        hg = row.get("home_goals")
        ag = row.get("away_goals")
        if played is None or not home or not away or home == away:
            continue
        if isinstance(hg, bool) or isinstance(ag, bool):
            continue
        if not isinstance(hg, int) or not isinstance(ag, int) or hg < 0 or ag < 0:
            continue
        kept.append((played, home, away, hg, ag))
    if names is None:
        names = sorted({team for _, home, away, _, _ in kept for team in (home, away)})
    index = {name: pos for pos, name in enumerate(names)}
    if not kept:
        return names, []
    newest = max(item[0] for item in kept)
    prepared: list[_Row] = []
    for played, home, away, hg, ag in kept:
        if home not in index or away not in index:
            continue
        prepared.append(_Row(index[home], index[away], hg, ag, float((newest - played).days)))
    return names, prepared


def _project(attack: list[float], defence: list[float], home: float, rho: float) -> tuple[list[float], list[float], float, float]:
    attack = [_clip(value, -1.6, 1.6) for value in attack]
    centre = math.fsum(attack) / len(attack)
    attack = [value - centre for value in attack]
    defence = [_clip(value, -1.6, 1.6) for value in defence]
    return attack, defence, _clip(home, -0.2, 1.0), _clip(rho, -0.2, 0.15)


def _rates(attack: list[float], defence: list[float], home: float, row: _Row) -> tuple[float, float]:
    lam = math.exp(attack[row.home] + defence[row.away] + home)
    mu = math.exp(attack[row.away] + defence[row.home])
    return lam, mu


def _objective(
    prepared: list[_Row],
    attack: list[float],
    defence: list[float],
    home: float,
    rho: float,
    xi: float,
) -> float:
    total = 0.0
    for row in prepared:
        lam, mu = _rates(attack, defence, home, row)
        parts = _dc_parts(row.hg, row.ag, lam, mu, rho)
        if parts is None:
            return -1.0e12
        weight = math.exp(-xi * row.days)
        total += weight * parts[0]
    return total


def _newton_step(gradient: float, hessian: float) -> float:
    if hessian < -1.0e-8:
        step = gradient / -hessian
    elif gradient > 0:
        step = 0.05
    elif gradient < 0:
        step = -0.05
    else:
        step = 0.0
    return _clip(step, -0.35, 0.35)


def _accumulate(
    prepared: list[_Row],
    attack: list[float],
    defence: list[float],
    home: float,
    rho: float,
    xi: float,
) -> tuple[list[float], list[float], list[float], list[float], float, float, float, float] | None:
    n = len(attack)
    g_att = [0.0] * n
    h_att = [0.0] * n
    g_def = [0.0] * n
    h_def = [0.0] * n
    g_home = 0.0
    h_home = 0.0
    g_rho = 0.0
    h_rho = 0.0
    for row in prepared:
        lam, mu = _rates(attack, defence, home, row)
        parts = _dc_parts(row.hg, row.ag, lam, mu, rho)
        if parts is None:
            return None
        _, g_lam, g_mu, g_r, h_lam, h_mu, h_r = parts
        weight = math.exp(-xi * row.days)
        g_a_home = weight * g_lam * lam
        h_a_home = weight * (h_lam * lam * lam + g_lam * lam)
        g_d_away = g_a_home
        h_d_away = h_a_home
        g_a_away = weight * g_mu * mu
        h_a_away = weight * (h_mu * mu * mu + g_mu * mu)
        g_d_home = g_a_away
        h_d_home = h_a_away
        g_att[row.home] += g_a_home
        h_att[row.home] += h_a_home
        g_def[row.away] += g_d_away
        h_def[row.away] += h_d_away
        g_att[row.away] += g_a_away
        h_att[row.away] += h_a_away
        g_def[row.home] += g_d_home
        h_def[row.home] += h_d_home
        g_home += g_a_home
        h_home += h_a_home
        g_rho += weight * g_r
        h_rho += weight * h_r
    return g_att, h_att, g_def, h_def, g_home, h_home, g_rho, h_rho


def _initial(prepared: list[_Row], n: int) -> tuple[list[float], list[float], float, float]:
    scored_for = [0.0] * n
    scored_against = [0.0] * n
    games = [0] * n
    home_goals = 0.0
    away_goals = 0.0
    for row in prepared:
        scored_for[row.home] += row.hg
        scored_against[row.away] += row.hg
        scored_for[row.away] += row.ag
        scored_against[row.home] += row.ag
        games[row.home] += 1
        games[row.away] += 1
        home_goals += row.hg
        away_goals += row.ag
    count = max(len(prepared), 1)
    avg_home = max(home_goals / count, 0.05)
    avg_away = max(away_goals / count, 0.05)
    baseline = math.sqrt(avg_home * avg_away)
    attack: list[float] = []
    defence: list[float] = []
    for index in range(n):
        played = max(games[index], 1)
        attack.append(math.log(max(scored_for[index] / played, 0.05) / baseline))
        defence.append(math.log(max(scored_against[index] / played, 0.05) / baseline))
    home = math.log(avg_home) - math.log(avg_away)
    return _project(attack, defence, home, -0.03)


def _blend(old: list[float], new: list[float], scale: float) -> list[float]:
    return [old[index] + scale * (new[index] - old[index]) for index in range(len(old))]


def _fit_xi(
    prepared: list[_Row],
    names: list[str],
    xi: float,
    *,
    init: dict[str, Any] | None = None,
    max_iter: int = 25,
) -> dict[str, Any]:
    n = len(names)
    if init and init.get("teams"):
        attack = []
        defence = []
        for name in names:
            team = init["teams"].get(name) or {}
            attack.append(float(team.get("attack", 0.0)))
            defence.append(float(team.get("defence", 0.0)))
        home = float(init.get("home_advantage", 0.2))
        rho = float(init.get("rho", -0.03))
        attack, defence, home, rho = _project(attack, defence, home, rho)
    else:
        attack, defence, home, rho = _initial(prepared, n)
    best_ll = _objective(prepared, attack, defence, home, rho, xi)
    tiny_moves = 0
    for _ in range(max_iter):
        packed = _accumulate(prepared, attack, defence, home, rho, xi)
        if packed is None:
            break
        g_att, h_att, g_def, h_def, g_home, h_home, g_rho, h_rho = packed
        next_attack = [attack[index] + _newton_step(g_att[index], h_att[index]) for index in range(n)]
        next_defence = [defence[index] + _newton_step(g_def[index], h_def[index]) for index in range(n)]
        next_home = home + _newton_step(g_home, h_home)
        next_rho = rho + _clip(_newton_step(g_rho, h_rho), -0.04, 0.04)
        next_attack, next_defence, next_home, next_rho = _project(next_attack, next_defence, next_home, next_rho)
        candidate_ll = _objective(prepared, next_attack, next_defence, next_home, next_rho, xi)
        scale = 1.0
        for _attempt in range(7):
            if candidate_ll >= best_ll - 1.0e-7:
                break
            scale *= 0.5
            trial_attack, trial_defence, trial_home, trial_rho = _project(
                _blend(attack, next_attack, scale),
                _blend(defence, next_defence, scale),
                home + scale * (next_home - home),
                rho + scale * (next_rho - rho),
            )
            candidate_ll = _objective(prepared, trial_attack, trial_defence, trial_home, trial_rho, xi)
            next_attack, next_defence, next_home, next_rho = trial_attack, trial_defence, trial_home, trial_rho
        if candidate_ll < best_ll - 1.0e-8:
            break
        move = max(
            max(abs(next_attack[index] - attack[index]) for index in range(n)),
            max(abs(next_defence[index] - defence[index]) for index in range(n)),
            abs(next_home - home),
            abs(next_rho - rho),
        )
        attack, defence, home, rho = next_attack, next_defence, next_home, next_rho
        best_ll = candidate_ll
        if move < 1.0e-4:
            tiny_moves += 1
            if tiny_moves >= 2:
                break
        else:
            tiny_moves = 0
    teams = {
        name: {"attack": round(attack[index], 6), "defence": round(defence[index], 6)}
        for index, name in enumerate(names)
    }
    return {
        "xi": xi,
        "rho": round(rho, 6),
        "home_advantage": round(home, 6),
        "teams": teams,
        "n_matches": len(prepared),
        "n_teams": n,
        "log_likelihood": None if best_ll <= -1.0e11 else round(best_ll, 4),
    }


def _holdout_score(hold_rows: list[_Row], names: list[str], fitted: dict[str, Any]) -> float | None:
    attack = [float(fitted["teams"][name]["attack"]) for name in names]
    defence = [float(fitted["teams"][name]["defence"]) for name in names]
    total = 0.0
    used = 0
    for row in hold_rows:
        lam, mu = _rates(attack, defence, float(fitted["home_advantage"]), row)
        parts = _dc_parts(row.hg, row.ag, lam, mu, float(fitted["rho"]))
        if parts is None:
            continue
        total += parts[0]
        used += 1
    if used == 0:
        return None
    return total / used


def fit_league(
    rows: Sequence[dict[str, Any]],
    *,
    xi: float | None = None,
    xi_grid: Sequence[float] = XI_GRID,
    select_xi: bool = True,
    init: dict[str, Any] | None = None,
    max_iter: int = 25,
) -> dict[str, Any]:
    """Fit one league. ``rows`` need date, home, away, home_goals, away_goals."""
    names, prepared = _prepare(rows)
    if len(names) < 2 or len(prepared) < 2:
        raise ValueError("Dixon-Coles fit needs at least two teams and two matches.")
    played = [_parse_day(row.get("date")) for row in rows]
    played = [day for day in played if day is not None]
    chosen_xi = 0.0 if xi is None else float(xi)
    xi_selection: dict[str, Any] = {"method": "fixed", "xi": chosen_xi, "holdout_matches": 0}
    if xi is None and select_xi and len(prepared) >= 100:
        ordered = sorted(
            (row for row in rows if _parse_day(row.get("date")) is not None),
            key=lambda row: (str(row.get("date")), str(row.get("home")), str(row.get("away"))),
        )
        cut = int(len(ordered) * 0.8)
        train_rows = ordered[:cut]
        hold_rows_raw = ordered[cut:]
        # Names come from the earlier slice only, so a club that debuts in the
        # holdout cannot shift the sum-to-zero constraint.
        train_names, train_prepared = _prepare(train_rows)
        _, hold_prepared = _prepare(hold_rows_raw, train_names)
        best_xi = float(xi_grid[0]) if xi_grid else 0.0
        best_score = float("-inf")
        scores: dict[str, float | None] = {}
        if len(train_names) >= 2 and len(train_prepared) >= 40 and len(hold_prepared) >= 15:
            for candidate in xi_grid:
                candidate_xi = float(candidate)
                fitted = _fit_xi(train_prepared, train_names, candidate_xi, max_iter=max_iter)
                score = _holdout_score(hold_prepared, train_names, fitted)
                scores[f"{candidate_xi:.4f}"] = None if score is None else round(score, 6)
                if score is not None and score > best_score:
                    best_score = score
                    best_xi = candidate_xi
            chosen_xi = best_xi
            xi_selection = {
                "method": "holdout_log_likelihood",
                "xi": chosen_xi,
                "holdout_matches": len(hold_prepared),
                "train_matches": len(train_prepared),
                "scores": scores,
            }
    fitted = _fit_xi(prepared, names, chosen_xi, init=init, max_iter=max_iter)
    fitted["xi_selection"] = xi_selection
    if played:
        fitted["date_start"] = min(played).isoformat()
        fitted["date_end"] = max(played).isoformat()
    else:
        fitted["date_start"] = None
        fitted["date_end"] = None
    return fitted


def fit_by_league(
    rows: Sequence[dict[str, Any]],
    *,
    min_matches: int = MIN_LEAGUE_MATCHES,
    xi: float | None = None,
    xi_grid: Sequence[float] = XI_GRID,
    select_xi: bool = True,
    max_iter: int = 25,
) -> dict[str, Any]:
    """Fit each league separately. Leagues below ``min_matches`` are skipped."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        league = str(row.get("league") or "").strip()
        if not league:
            continue
        grouped.setdefault(league, []).append(row)
    leagues: dict[str, Any] = {}
    skipped: list[dict[str, Any]] = []
    for league in sorted(grouped):
        group = grouped[league]
        if len(group) < min_matches:
            skipped.append({"league": league, "n_matches": len(group), "reason": "below_min_matches"})
            continue
        try:
            fitted = fit_league(
                group,
                xi=xi,
                xi_grid=xi_grid,
                select_xi=select_xi,
                max_iter=max_iter,
            )
        except ValueError as exc:
            skipped.append({"league": league, "n_matches": len(group), "reason": str(exc)})
            continue
        leagues[league] = fitted
    dates = [_parse_day(row.get("date")) for row in rows]
    dates = [day for day in dates if day is not None]
    used = [row for row in rows if str(row.get("league") or "") in leagues]
    return {
        "model": "dixon-coles",
        "per_league": True,
        "constraint": "sum(attack)=0 within each league",
        "time_decay": "exp(-xi * days before the newest match in the fitting sample)",
        "leagues": leagues,
        "skipped": skipped,
        "metadata": {
            "data_start": None if not dates else min(dates).isoformat(),
            "data_end": None if not dates else max(dates).isoformat(),
            "n_matches": len(used),
            "n_matches_input": len(rows),
            "leagues": sorted(leagues),
            "min_matches": min_matches,
            "xi_grid": [float(value) for value in xi_grid],
        },
    }


def resolve_team_name(name: str, teams: dict[str, Any]) -> str | None:
    """Map a fixture name onto a fitted team key. Unknown names stay missing."""
    text = str(name or "").strip()
    if not text or not teams:
        return None
    if text in teams:
        return text
    folded = {key.casefold(): key for key in teams}
    found = folded.get(text.casefold())
    if found:
        return found
    translated = CN_TEAM_NAMES.get(text)
    if translated and translated in teams:
        return translated
    for key in teams:
        if teams_match(text, key) or (translated and teams_match(translated, key)):
            return key
    return None


def match_rates(
    params: dict[str, Any],
    league: str,
    home: str,
    away: str,
) -> tuple[float, float, float] | None:
    """Return ``(lambda_home, lambda_away, rho)`` when both clubs were fit in ``league``."""
    block = (params.get("leagues") or {}).get(league)
    if not isinstance(block, dict):
        return None
    teams = block.get("teams") or {}
    if not isinstance(teams, dict):
        return None
    home_key = resolve_team_name(home, teams)
    away_key = resolve_team_name(away, teams)
    if home_key is None or away_key is None or home_key == away_key:
        return None
    home_team = teams[home_key]
    away_team = teams[away_key]
    try:
        lam = math.exp(
            float(home_team["attack"]) + float(away_team["defence"]) + float(block["home_advantage"])
        )
        mu = math.exp(float(away_team["attack"]) + float(home_team["defence"]))
        rho = float(block["rho"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (lam, mu, rho)):
        return None
    return max(0.05, lam), max(0.05, mu), rho


def iter_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if isinstance(row, dict)]


def match_rates_for_clubs(
    params: dict[str, Any] | None,
    league: str,
    home_names: Sequence[str],
    away_names: Sequence[str],
) -> tuple[float, float, float] | None:
    """Rates when both clubs resolve in one league block.

    ``league`` is tried first. If that misses, a single other league that
    contains both clubs is used. Two different leagues are not mixed: their
    attack parameters are not on one scale.
    """
    if not isinstance(params, dict):
        return None
    homes = [str(name) for name in home_names if name]
    aways = [str(name) for name in away_names if name]
    if not homes or not aways:
        return None

    def _search(league_name: str) -> tuple[float, float, float] | None:
        for home in homes:
            for away in aways:
                rates = match_rates(params, league_name, home, away)
                if rates is not None:
                    return rates
        return None

    preferred = str(league or "")
    found = _search(preferred)
    if found is not None:
        return found
    hits: list[tuple[float, float, float]] = []
    for name in params.get("leagues") or {}:
        if name == preferred:
            continue
        rates = _search(str(name))
        if rates is not None:
            hits.append(rates)
    if len(hits) == 1:
        return hits[0]
    return None


def _block_rho(block: dict[str, Any]) -> float | None:
    try:
        rho = float(block["rho"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(rho):
        return None
    return rho


def _leagues_for_club(
    params: dict[str, Any],
    names: Sequence[str],
) -> list[tuple[str, float, str]]:
    """Fitted leagues that contain one of ``names``, with rho and sample end."""
    leagues = params.get("leagues") or {}
    if not isinstance(leagues, dict):
        return []
    cleaned = [str(name) for name in names if name]
    if not cleaned:
        return []
    found: list[tuple[str, float, str]] = []
    for league_name, block in leagues.items():
        if not isinstance(block, dict):
            continue
        teams = block.get("teams") or {}
        if not isinstance(teams, dict):
            continue
        rho = _block_rho(block)
        if rho is None:
            continue
        if any(resolve_team_name(name, teams) is not None for name in cleaned):
            found.append((str(league_name), rho, str(block.get("date_end") or "")))
    return found


def _preferred_league(hits: list[tuple[str, float, str]]) -> tuple[str, float] | None:
    """Latest sample end, then league code, so a promoted club keeps one rho."""
    if not hits:
        return None
    league, rho, _end = max(hits, key=lambda item: (item[2], item[0]))
    return league, rho


def rho_for_fixture(
    params: dict[str, Any] | None,
    league: str,
    home_names: Sequence[str],
    away_names: Sequence[str],
) -> tuple[float, str] | None:
    """Dixon-Coles rho for one fixture, without mixing attack rates.

    Both clubs in one league block use that block's rho (``shared_league``).
    The fixture's own league is tried first, matching ``match_rates_for_clubs``.
    A European cup pairing is not in one domestic block. Each club then keeps
    the rho of its own league (the latest ``date_end`` when a club was fit in
    more than one), and the match rho is the arithmetic mean
    (``mean_domestic``). One resolved club uses that league
    (``single_club``). Attack and defence stay unused: they are not on one
    scale across leagues. Returns None when neither club was fit.
    """
    if not isinstance(params, dict):
        return None
    homes = [str(name) for name in home_names if name]
    aways = [str(name) for name in away_names if name]
    if not homes or not aways:
        return None

    def _shared(league_name: str) -> float | None:
        for home in homes:
            for away in aways:
                rates = match_rates(params, league_name, home, away)
                if rates is not None:
                    return rates[2]
        return None

    preferred = str(league or "")
    shared = _shared(preferred)
    if shared is not None:
        return shared, f"shared_league:{preferred}"
    shared_hits: list[tuple[str, float, str]] = []
    leagues = params.get("leagues") or {}
    for name in leagues:
        if str(name) == preferred:
            continue
        found = _shared(str(name))
        if found is None:
            continue
        block = leagues.get(name) if isinstance(leagues, dict) else None
        end = str(block.get("date_end") or "") if isinstance(block, dict) else ""
        shared_hits.append((str(name), found, end))
    if len(shared_hits) == 1:
        return shared_hits[0][1], f"shared_league:{shared_hits[0][0]}"
    if len(shared_hits) > 1:
        chosen = _preferred_league(shared_hits)
        if chosen is not None:
            return chosen[1], f"shared_league:{chosen[0]}"

    home_league = _preferred_league(_leagues_for_club(params, homes))
    away_league = _preferred_league(_leagues_for_club(params, aways))
    if home_league is not None and away_league is not None:
        if home_league[0] == away_league[0]:
            return home_league[1], f"shared_league:{home_league[0]}"
        return (home_league[1] + away_league[1]) / 2.0, f"mean_domestic:{home_league[0]}+{away_league[0]}"
    if home_league is not None:
        return home_league[1], f"single_club:{home_league[0]}"
    if away_league is not None:
        return away_league[1], f"single_club:{away_league[0]}"
    return None


def score_rho_for_fixture(
    params: dict[str, Any] | None,
    league: str,
    home_names: Sequence[str],
    away_names: Sequence[str],
    fallback: Any,
) -> tuple[float | None, str]:
    """``rho_for_fixture`` or ``fallback`` when neither club was fit.

    The source label is ``fallback`` only in that last case. A finite fallback
    is still returned so the score matrix does not silently keep ``base_rho``.
    """
    resolved = rho_for_fixture(params, league, home_names, away_names)
    if resolved is not None:
        return resolved
    try:
        number = float(fallback)
    except (TypeError, ValueError):
        return None, "fallback"
    if not math.isfinite(number):
        return None, "fallback"
    return number, "fallback"
