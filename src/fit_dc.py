#!/usr/bin/env python3
"""Fit Dixon-Coles team rates on football-data.co.uk history.

Usage:
  python -m src.fit_dc
  python -m src.fit_dc --seasons 2324 2425 2526 2627

The history files are the same cached CSVs the Elo path uses. If they cannot
be read, this command logs the failure, writes nothing, and exits 0.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from src.backtest.walkforward import MARKET_WEIGHTS, _choose_market_weight
from src.config import BASE_DIR
from src.data.public_history import season_code
from src.data.public_http import PublicSourceError
from src.model.dixon_coles import XI_GRID, fit_by_league, fit_league
from src.utils import save_json


def default_seasons(on: date | None = None, count: int = 5) -> tuple[str, ...]:
    """The current European season and the previous ``count - 1`` seasons."""
    current = season_code(on)
    start = int(current[:2])
    seasons: list[str] = []
    for back in range(count - 1, -1, -1):
        begin = (start - back) % 100
        end = (begin + 1) % 100
        seasons.append(f"{begin:02d}{end:02d}")
    return tuple(seasons)


def attach_blend_weights(
    payload: dict,
    matches: list,
    *,
    val_days: int = 90,
) -> dict:
    """Choose each league's market-lambda weight on a trailing slice.

    The slice ends at the newest match in the file, so the weight is for
    matches after that date. It is not fit on those future matches.
    """
    grouped: dict[str, list] = {}
    for row in matches:
        league = str(row.get("league") or "")
        if league in (payload.get("leagues") or {}):
            grouped.setdefault(league, []).append(row)
    for league, group in grouped.items():
        ordered = sorted(group, key=lambda row: str(row.get("date") or ""))
        last_text = str(ordered[-1].get("date") or "")[:10]
        try:
            last = date.fromisoformat(last_text)
        except ValueError:
            continue
        cut = last - timedelta(days=val_days)
        train = [row for row in ordered if str(row.get("date") or "")[:10] < cut.isoformat()]
        validation = [row for row in ordered if str(row.get("date") or "")[:10] >= cut.isoformat()]
        if len(train) < 80 or len(validation) < 15:
            continue
        fitted = fit_league(train, xi_grid=XI_GRID, select_xi=True, max_iter=18)
        weight = _choose_market_weight({"leagues": {league: fitted}}, validation, MARKET_WEIGHTS)
        payload["leagues"][league]["lambda_blend_market_weight"] = weight
        payload["leagues"][league]["lambda_blend_validation_end"] = last.isoformat()
        payload["leagues"][league]["lambda_blend_validation_days"] = val_days
    return payload


def fit_and_write(
    *,
    seasons: tuple[str, ...] | None = None,
    output: str | None = None,
    min_matches: int = 80,
    on: date | None = None,
) -> dict | None:
    """Download history, fit, and write a versioned params file.

    Returns the payload, or None when no matches were available.
    """
    from src.data.public_history import load_historical_matches

    chosen = seasons if seasons else default_seasons(on)
    try:
        history = load_historical_matches(seasons=chosen)
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
        return None
    except OSError as exc:
        print(f"football-data.co.uk unreachable: {exc.__class__.__name__}")
        return None
    matches = history.get("matches") or []
    if not matches:
        print("football-data.co.uk returned no matches; no Dixon-Coles file written")
        errors = history.get("errors") or []
        if errors:
            print(f"unreadable files: {len(errors)}")
        return None
    payload = fit_by_league(matches, min_matches=min_matches, xi_grid=XI_GRID, select_xi=True)
    today = (on or date.today()).isoformat()
    present_seasons = sorted({str(row.get("season")) for row in matches if row.get("season")})
    payload["metadata"].update(
        {
            "source": "football-data.co.uk",
            "fitted_at": today,
            "seasons": present_seasons or list(chosen),
            "requested_seasons": list(chosen),
            "download_errors": history.get("errors") or [],
            "leagues_downloaded": history.get("leagues") or [],
        }
    )
    if not payload["leagues"]:
        print("no league had enough matches to fit; no Dixon-Coles file written")
        return None
    attach_blend_weights(payload, matches)
    relative = output or f"configs/dc_params_{today}.json"
    path = BASE_DIR / relative if not str(relative).startswith("/") else relative
    save_json(payload, path)
    meta = payload["metadata"]
    print(
        f"wrote {path} matches={meta['n_matches']} "
        f"leagues={','.join(meta['leagues'])} "
        f"range={meta['data_start']}..{meta['data_end']}"
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fit Dixon-Coles parameters on football-data.co.uk history")
    parser.add_argument("--seasons", nargs="*", default=None, help="Season codes such as 2425 2526")
    parser.add_argument("--output", default=None, help="Params path relative to the repo root")
    parser.add_argument("--min-matches", type=int, default=80)
    args = parser.parse_args(argv)
    seasons = tuple(args.seasons) if args.seasons else None
    try:
        fit_and_write(seasons=seasons, output=args.output, min_matches=args.min_matches)
    except PublicSourceError as exc:
        print(f"football-data.co.uk unreachable: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
