"""Non-secret project configuration for the v0.9.8 pipeline.

API credentials are read only from environment variables. Values under
``api.*.key`` in ``config/config.yaml`` are ignored so a key cannot be
picked up from the repository.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from src.config import BASE_DIR

CONFIG_PATH = BASE_DIR / "config" / "config.yaml"
LOCAL_CONFIG_PATH = BASE_DIR / "config" / "config.local.yaml"
PRODUCTION_SETTINGS_PATH = BASE_DIR / "configs" / "MODEL_settings_v0.9.8.json"

ODDS_API_KEY_ENV = "THE_ODDS_API_KEY"
ODDS_API_REGIONS_ENV = "ODDS_API_REGIONS"
ODDS_API_MARKETS_ENV = "ODDS_API_MARKETS"
ODDS_API_SPORTS_ENV = "ODDS_API_SPORTS"
FOOTBALL_DATA_KEY_ENV = "FOOTBALL_DATA_API_KEY"
TELEGRAM_BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ID_ENV = "TELEGRAM_CHAT_ID"
FEISHU_WEBHOOK_ENV = "FEISHU_WEBHOOK_URL"

# One stamp for this checkout. Pipeline reports and the default model file
# both use it. v0.10.0 stays opt-in via model.settings_file and may differ.
RELEASE_VERSION = "0.9.8"
PIPELINE_VERSION = RELEASE_VERSION
MODEL_VERSION = RELEASE_VERSION

_SHA = re.compile(r"^[0-9a-f]{7,40}$")


class MissingApiCredentials(RuntimeError):
    """A live collector was called without its required environment variable."""


def _strip_comment(value: str) -> str:
    in_single = False
    in_double = False
    for index, char in enumerate(value):
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char == "#" and not in_single and not in_double:
            return value[:index].strip()
    return value.strip()


def _scalar(value: str) -> Any:
    value = _strip_comment(value)
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "~"}:
        return None
    try:
        if any(char in value for char in (".", "e", "E")):
            return float(value)
        return int(value)
    except ValueError:
        return value


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_list(lines: list[str], index: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while index < len(lines):
        line = lines[index]
        if _indent(line) < indent:
            break
        content = line.strip()
        if not content.startswith("- "):
            break
        items.append(_scalar(content[2:]))
        index += 1
    return items, index


def _parse_block(lines: list[str], index: int, indent: int) -> tuple[dict[str, Any], int]:
    mapping: dict[str, Any] = {}
    while index < len(lines):
        line = lines[index]
        if _indent(line) < indent:
            break
        if _indent(line) > indent:
            raise ValueError(f"Unexpected indent in config: {line.strip()}")
        content = line.strip()
        if content.startswith("- "):
            break
        key, separator, rest = content.partition(":")
        if not separator:
            raise ValueError(f"Invalid config line: {content}")
        key = key.strip()
        rest = _strip_comment(rest.strip())
        index += 1
        if rest == "":
            if index < len(lines) and _indent(lines[index]) > indent:
                child_indent = _indent(lines[index])
                if lines[index].strip().startswith("- "):
                    child, index = _parse_list(lines, index, child_indent)
                else:
                    child, index = _parse_block(lines, index, child_indent)
                mapping[key] = child
            else:
                mapping[key] = ""
        else:
            mapping[key] = _scalar(rest)
    return mapping, index


def load_yaml_mapping(path: Path) -> dict[str, Any]:
    """Parse the small nested mapping used by config/config.yaml."""
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(raw.rstrip())
    if not lines:
        return {}
    parsed, index = _parse_block(lines, 0, _indent(lines[0]))
    if index != len(lines):
        raise ValueError(f"Could not parse all of {path}")
    if not isinstance(parsed, dict):
        raise ValueError(f"{path} must contain a mapping")
    return parsed


def _merge_maps(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _merge_maps(current, value)
        else:
            merged[key] = value
    return merged


def load_project_config(path: Path | None = None, local_path: Path | None = None) -> dict[str, Any]:
    """Return project config with API keys taken from the environment.

    When ``path`` is omitted, ``config/config.local.yaml`` is merged on top
    if that file exists. It is gitignored and is not part of the persist
    allowlist. ``api.*.key`` values from either file are discarded.
    """
    config_path = path or CONFIG_PATH
    raw: dict[str, Any] = load_yaml_mapping(config_path) if config_path.is_file() else {}
    overlay_path = local_path
    if overlay_path is None and path is None and LOCAL_CONFIG_PATH.is_file():
        overlay_path = LOCAL_CONFIG_PATH
    if overlay_path is not None and overlay_path.is_file():
        overlay = load_yaml_mapping(overlay_path)
        if isinstance(overlay, dict):
            raw = _merge_maps(raw, overlay)
    api = raw.setdefault("api", {})
    if not isinstance(api, dict):
        api = {}
        raw["api"] = api
    odds = api.setdefault("the_odds_api", {})
    football = api.setdefault("football_data", {})
    if not isinstance(odds, dict):
        odds = {}
        api["the_odds_api"] = odds
    if not isinstance(football, dict):
        football = {}
        api["football_data"] = football
    odds.pop("key", None)
    football.pop("key", None)
    odds["key"] = os.environ.get(ODDS_API_KEY_ENV, "")
    football["key"] = os.environ.get(FOOTBALL_DATA_KEY_ENV, "")
    odds.setdefault("base_url", "https://api.the-odds-api.com/v4")
    odds.setdefault("regions", "eu")
    odds.setdefault("markets", "h2h,totals")
    odds.setdefault("odds_format", "decimal")
    regions_env = os.environ.get(ODDS_API_REGIONS_ENV, "").strip()
    if regions_env:
        odds["regions"] = regions_env
    markets_env = os.environ.get(ODDS_API_MARKETS_ENV, "").strip()
    if markets_env:
        odds["markets"] = markets_env
    sports_env = os.environ.get(ODDS_API_SPORTS_ENV, "").strip()
    if sports_env:
        odds["sports"] = [part.strip() for part in sports_env.split(",") if part.strip()]
    football.setdefault("base_url", "https://api.football-data.org/v4")
    model = raw.setdefault("model", {})
    if isinstance(model, dict):
        model.setdefault("settings_file", "configs/MODEL_settings_v0.9.8.json")
    return raw


def configured_settings_path() -> Path:
    """Resolve the active model settings file.

    ``FOOTBALL_MODEL_SETTINGS`` wins, then ``model.settings_file`` in
    ``config/config.yaml``, then the shipped production file. A missing
    override falls through so a bad path does not hide the production file.
    """
    override = os.environ.get("FOOTBALL_MODEL_SETTINGS", "").strip()
    if override:
        return Path(override)
    relative = ""
    try:
        model = load_project_config().get("model") or {}
        if isinstance(model, dict):
            relative = str(model.get("settings_file") or "").strip()
    except (OSError, ValueError):
        relative = ""
    if relative:
        path = Path(relative)
        if not path.is_absolute():
            path = BASE_DIR / path
        if path.is_file():
            return path
    return PRODUCTION_SETTINGS_PATH


def parse_version(value: str) -> tuple[int, ...]:
    """Parse a dotted version. A missing piece is zero. Non-numeric tails stop."""
    parts: list[int] = []
    for piece in str(value).strip().lstrip("vV").split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if digits == "":
            break
        parts.append(int(digits))
    return tuple(parts)


def version_older(left: str, right: str) -> bool:
    """Return True when ``left`` is an older dotted version than ``right``."""
    first = parse_version(left)
    second = parse_version(right)
    if not first or not second:
        return False
    width = max(len(first), len(second))
    first = first + (0,) * (width - len(first))
    second = second + (0,) * (width - len(second))
    return first < second


def warn_if_code_older_than_config(config: dict[str, Any] | None = None) -> str | None:
    """Print a warning when this checkout is older than ``project.version``.

    The report still stamps the running code. The warning is how an old
    checkout is stopped from looking like the configured release.
    """
    loaded = config if config is not None else load_project_config()
    project = loaded.get("project") if isinstance(loaded, dict) else None
    configured = ""
    if isinstance(project, dict) and project.get("version") is not None:
        configured = str(project.get("version")).strip()
    if not configured or not version_older(RELEASE_VERSION, configured):
        return None
    message = (
        f"警告: 正在运行的代码版本 {RELEASE_VERSION} 低于配置里的版本 {configured}。"
        "报告会写上这份代码的版本。请先更新代码，再生成报告。"
    )
    print(message)
    return message


def git_short_sha(root: Path | None = None) -> str | None:
    """Return the short HEAD sha, or None when git is unavailable."""
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=str(root or BASE_DIR),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = (completed.stdout or "").strip().lower()
    if completed.returncode != 0 or not _SHA.fullmatch(sha):
        return None
    return sha[:12]


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise MissingApiCredentials(f"{name} is not set")
    return value
