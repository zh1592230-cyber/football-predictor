"""Choose key-based collectors or keyless public pages.

``DATA_SOURCE`` accepts ``auto`` (default), ``keys``, ``public``, or
``manual``. An empty value is ``auto``. When the environment variable is
unset, an optional ``data_source`` field in ``config/config.yaml`` is used.
``manual`` reads ``data/manual/<date>/`` and does not call the network.
``auto`` still prefers keys, then public pages, and only then fills gaps
from those manual files.

``auto`` keeps the existing collector for each job when its own key is
present. The pre-match slate needs both ``THE_ODDS_API_KEY`` and
``FOOTBALL_DATA_API_KEY``. Final scores need only ``FOOTBALL_DATA_API_KEY``.
A missing key selects the public source for that job.

When both keys are set, ``resolve_pipeline_source`` still returns ``keys``.
If that odds call then fails auth, runs out of credits, or returns no
usable prices, ``auto`` falls back inside the pipeline. ``keys`` does not.
"""

from __future__ import annotations

import os
from typing import Any

from src.runtime_config import FOOTBALL_DATA_KEY_ENV, ODDS_API_KEY_ENV

DATA_SOURCE_ENV = "DATA_SOURCE"
_MODES = {"auto", "keys", "public", "manual"}


def _validate(value: str) -> str:
    mode = value.strip().lower()
    if mode not in _MODES:
        raise ValueError("DATA_SOURCE must be auto, keys, public, or manual")
    return mode


def configured_data_source(config: dict[str, Any] | None = None) -> str:
    """Return the requested mode. Environment overrides the yaml field."""
    raw = os.environ.get(DATA_SOURCE_ENV)
    if raw is not None and raw.strip():
        return _validate(raw)
    if config is None:
        from src.runtime_config import load_project_config

        loaded = load_project_config()
        raw_config = loaded.get("data_source", "auto")
    else:
        raw_config = config.get("data_source", "auto")
    if raw_config is None or str(raw_config).strip() == "":
        return "auto"
    return _validate(str(raw_config))


def _present(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def odds_key_present() -> bool:
    return _present(ODDS_API_KEY_ENV)


def football_key_present() -> bool:
    return _present(FOOTBALL_DATA_KEY_ENV)


def resolve_pipeline_source(config: dict[str, Any] | None = None) -> str:
    """Return ``keys``, ``public``, or ``manual`` for the pre-match slate."""
    mode = configured_data_source(config)
    if mode == "manual":
        return "manual"
    if mode == "public":
        return "public"
    if mode == "keys":
        return "keys"
    if odds_key_present() and football_key_present():
        return "keys"
    return "public"


def resolve_results_source(config: dict[str, Any] | None = None) -> str:
    """Return ``keys`` or ``public`` for final scores."""
    mode = configured_data_source(config)
    if mode == "public":
        return "public"
    if mode == "keys":
        return "keys"
    if football_key_present():
        return "keys"
    return "public"
