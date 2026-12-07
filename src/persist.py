#!/usr/bin/env python3
"""Commit the daily loop's result, report, and backtest files.

The GitHub Actions runner disk is discarded at the end of a job. This module
stages only the files the next day's results job has to read, skips a commit
when the only differences are timestamps, and pushes with a fast-forward
``git push`` (one rebase retry). It never force-pushes and never prints secret
values.

Allowlist:
  data/results/YYYY-MM-DD.json
  data/reports/report_YYYY-MM-DD.json
  data/reports/report_YYYY-MM-DD.md
  data/reports/push_YYYY-MM-DD.txt
  data/reports/backtest_YYYY-MM-DD.json
  data/reports/weekly_summary_YYYY-Www.md
  data/raw/YYYY-MM-DD/results_override.json
  data/raw/YYYY-MM-DD/injury_override_*.json

``config/config.local.yaml`` stays off this list. It is gitignored.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from src.daily_slot import run_started_from_output

MAX_BYTES = 1_000_000
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"

_RESULT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
_REPORT_NAME = re.compile(
    r"^(?:report_\d{4}-\d{2}-\d{2}\.(?:json|md)|push_\d{4}-\d{2}-\d{2}\.txt)$"
)
_BACKTEST_NAME = re.compile(r"^backtest_\d{4}-\d{2}-\d{2}\.json$")
_WEEKLY_NAME = re.compile(r"^weekly_summary_\d{4}-W\d{2}\.md$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PUSH_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")
_TIME_LINE = re.compile(
    r"^(?:生成时间:\s*\S+|生成于\s+\S+|run_started_at:\s*\S+)\s*$"
)
_RAW_OVERRIDE = re.compile(
    r"^data/raw/\d{4}-\d{2}-\d{2}/(?:results_override\.json|injury_override_[^/]+\.json)$"
)
_VOLATILE_KEYS = {"generated_at", "updated_at", "run_started_at"}
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?P<name>THE_ODDS_API_KEY|FOOTBALL_DATA_API_KEY)\b['\"]?"
    r"\s*[:=]\s*['\"]?(?P<value>[^\s'\",}]+)"
)
_API_QUERY = re.compile(
    r"(?i)(?:^|[?&\s])(?:apiKey|api_key)=(?P<value>[^\s&\"']+)"
)
_TOKEN_HEADER = re.compile(
    r"(?i)\bX-Auth-Token\b\s*[:=]\s*['\"]?(?P<value>[^\s'\"]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+(?P<value>[A-Za-z0-9._\-]{8,})")
_PLACEHOLDERS = {
    "",
    "none",
    "null",
    "unset",
    "todo",
    "changeme",
    "your_key_here",
    "your-key-here",
    "<key>",
    "xxx",
}


class PersistError(RuntimeError):
    """A persist step must stop without writing secrets or unrelated files."""


@dataclass(frozen=True)
class PersistResult:
    committed: bool
    pushed: bool
    paths: tuple[str, ...]


def is_allowed_relative(rel: str) -> bool:
    """Return True when ``rel`` is a daily output the results job consumes."""
    if rel.startswith("data/results/"):
        name = rel[len("data/results/") :]
        return "/" not in name and bool(_RESULT_NAME.fullmatch(name))
    if rel.startswith("data/reports/"):
        name = rel[len("data/reports/") :]
        if "/" in name:
            return False
        return bool(
            _REPORT_NAME.fullmatch(name)
            or _BACKTEST_NAME.fullmatch(name)
            or _WEEKLY_NAME.fullmatch(name)
        )
    return bool(_RAW_OVERRIDE.fullmatch(rel))


def secret_label(text: str) -> str | None:
    """Return a secret name when ``text`` assigns one. Never return the value."""
    match = _SECRET_ASSIGNMENT.search(text)
    if match and not _placeholder(match.group("value")):
        return match.group("name").upper()
    for pattern, label in (
        (_API_QUERY, "apiKey"),
        (_TOKEN_HEADER, "X-Auth-Token"),
        (_BEARER, "Bearer"),
    ):
        found = pattern.search(text)
        if found and not _placeholder(found.group("value")):
            return label
    return None


def validate_push_ref(ref: str) -> str:
    """Reject refs that could turn a push into a force-push or an option."""
    if (
        not ref
        or ref.startswith("-")
        or ref.startswith("+")
        or ".." in ref
        or "//" in ref
        or "@{" in ref
        or ref.endswith("/")
        or ref.endswith(".lock")
        or not _PUSH_REF.fullmatch(ref)
    ):
        raise PersistError("refusing unsafe push ref")
    return ref


def build_push_args(ref: str) -> list[str]:
    """Argv for a non-force push of HEAD to ``ref``."""
    safe = validate_push_ref(ref)
    args = ["git", "push", "origin", f"HEAD:{safe}"]
    if "--force" in args or any(part.startswith("+") or part == "-f" for part in args):
        raise PersistError("refusing force push")
    return args


def flatten_report_handoff(repo: Path) -> list[str]:
    """Move same-run report files from ``data/reports/handoff/`` up one level.

    ``actions/download-artifact`` sometimes nests the uploaded directory and
    sometimes does not. Reports already sitting in ``data/reports/`` are left
    in place. Unexpected names are refused and the nested directory is kept.
    """
    root = repo / "data" / "reports"
    nested = root / "handoff"
    if not nested.exists():
        return []
    if not nested.is_dir():
        raise PersistError("data/reports/handoff is not a directory")
    files = [path for path in nested.rglob("*") if path.is_file()]
    for path in files:
        if not _handoff_name(path.name):
            raise PersistError("refusing unexpected handoff file")
    moved: list[str] = []
    for path in files:
        destination = root / path.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        path.replace(destination)
        moved.append(f"data/reports/{path.name}")
    shutil.rmtree(nested)
    return sorted(set(moved))


def commit_outputs(
    repo: Path,
    *,
    push_ref: str | None = None,
    day: str | None = None,
) -> PersistResult:
    """Commit allowlisted content changes and optionally push them."""
    repo = repo.resolve()
    _require_head(repo)
    label = day if day and _DAY.fullmatch(day) else ""
    ref = validate_push_ref(push_ref) if push_ref else None
    if ref:
        _git(repo, ["checkout", "-B", ref])
        _sync_ref_keeping_newer_runs(repo, ref)
    changes, timestamp_only = _classify(repo)
    for rel in timestamp_only:
        _git(repo, ["checkout", "HEAD", "--", rel])
    if not changes:
        return PersistResult(False, False, ())
    for rel in changes:
        _assert_safe_file(repo, rel)
    _git(repo, ["reset", "-q"])
    _git(repo, ["add", "--", *changes])
    staged = _staged_paths(repo)
    if staged != changes:
        _git(repo, ["reset", "-q"])
        raise PersistError("refusing to commit paths outside the persist allowlist")
    diff = _git(repo, ["diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        _git(repo, ["reset", "-q"])
        return PersistResult(False, False, ())
    if diff.returncode != 1:
        raise PersistError("git diff failed")
    _git(
        repo,
        [
            "-c",
            f"user.name={BOT_NAME}",
            "-c",
            f"user.email={BOT_EMAIL}",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            _commit_message(label),
        ],
    )
    pushed = False
    if ref:
        _push_head(repo, ref)
        pushed = True
    return PersistResult(True, pushed, tuple(changes))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Persist daily results, reports, and backtests"
    )
    parser.add_argument("command", choices=["plan", "commit", "flatten-handoff"])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--push-ref", default="")
    parser.add_argument("--day", default="")
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    try:
        if args.push_ref and os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
            raise PersistError("refusing to push from a pull_request event")
        if args.command == "flatten-handoff":
            for rel in flatten_report_handoff(repo):
                print(rel)
            return 0
        if args.command == "plan":
            changes, _timestamp_only = _classify(repo.resolve())
            for rel in changes:
                _assert_safe_file(repo.resolve(), rel)
                print(rel)
            if not changes:
                print("persist: no content changes")
            return 0
        result = commit_outputs(
            repo,
            push_ref=args.push_ref or None,
            day=args.day or None,
        )
        if result.committed:
            print("persist: committed")
            for rel in result.paths:
                print(rel)
            if result.pushed:
                print(f"persist: pushed HEAD:{args.push_ref}")
        else:
            print("persist: no content changes")
        _append_summary(result, args.push_ref or None)
        return 0
    except PersistError as error:
        print(f"persist: {error}", file=sys.stderr)
        return 1


def _placeholder(value: str) -> bool:
    return value.strip().strip("'\"").lower() in _PLACEHOLDERS


def _handoff_name(name: str) -> bool:
    return bool(
        _REPORT_NAME.fullmatch(name)
        or _BACKTEST_NAME.fullmatch(name)
        or _WEEKLY_NAME.fullmatch(name)
    )


def _allowlisted_files(repo: Path) -> list[str]:
    found: list[str] = []
    results = repo / "data" / "results"
    if results.is_dir():
        for path in results.iterdir():
            rel = f"data/results/{path.name}"
            if path.is_file() and is_allowed_relative(rel):
                found.append(rel)
    reports = repo / "data" / "reports"
    if reports.is_dir():
        for path in reports.iterdir():
            rel = f"data/reports/{path.name}"
            if path.is_file() and is_allowed_relative(rel):
                found.append(rel)
    raw = repo / "data" / "raw"
    if raw.is_dir():
        for day_dir in raw.iterdir():
            if not day_dir.is_dir() or day_dir.name.startswith("."):
                continue
            for path in day_dir.iterdir():
                rel = f"data/raw/{day_dir.name}/{path.name}"
                if path.is_file() and is_allowed_relative(rel):
                    found.append(rel)
    return sorted(found)


def _local_run_wins(rel: str, local_text: str, head_text: str) -> bool:
    """Keep the worktree copy when its run started at or after HEAD's run."""
    local_started = run_started_from_output(rel, local_text)
    head_started = run_started_from_output(rel, head_text)
    if local_started and head_started:
        return local_started >= head_started
    return True


def _restore_head_or_remove(repo: Path, rel: str) -> None:
    proc = _git(repo, ["checkout", "HEAD", "--", rel], check=False)
    if proc.returncode != 0:
        path = repo / rel
        if path.is_file():
            path.unlink()


def _write_exact(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _sync_ref_keeping_newer_runs(repo: Path, ref: str) -> None:
    """Rebase onto ``origin/ref`` without letting an older run replace a newer file.

    Allowlisted bytes are held in memory, the worktree is cleaned, then the
    branch is rebased. A saved file is written back when HEAD has no copy or
    when this run's ``run_started_at`` is at least as new. An older stamp is
    dropped so the push cannot roll a newer report back.
    """
    fetch = _git(repo, ["fetch", "origin", ref], check=False)
    if fetch.returncode != 0:
        raise PersistError("git fetch failed")
    saved: dict[str, str] = {}
    for rel in _allowlisted_files(repo):
        saved[rel] = _read_text(repo, rel)
    for rel in saved:
        _restore_head_or_remove(repo, rel)
    rebase = _git(repo, ["rebase", f"origin/{ref}"], check=False)
    if rebase.returncode != 0:
        _git(repo, ["rebase", "--abort"], check=False)
        for rel, text in saved.items():
            _write_exact(repo, rel, text)
        raise PersistError("git rebase onto the remote branch failed")
    for rel, text in saved.items():
        head = _head_text(repo, rel)
        if head is None or (text != head and _local_run_wins(rel, text, head)):
            _write_exact(repo, rel, text)


def _classify(repo: Path) -> tuple[list[str], list[str]]:
    changes: list[str] = []
    timestamp_only: list[str] = []
    for rel in _allowlisted_files(repo):
        new = _read_text(repo, rel)
        old = _head_text(repo, rel)
        if old is None:
            changes.append(rel)
            continue
        if _equivalent(rel, old, new):
            if old != new:
                timestamp_only.append(rel)
            continue
        changes.append(rel)
    return changes, timestamp_only


def _equivalent(rel: str, old: str, new: str) -> bool:
    if rel.endswith(".json"):
        try:
            return _normalize_json(old) == _normalize_json(new)
        except json.JSONDecodeError:
            return _normalize_text(old) == _normalize_text(new)
    return _normalize_text(old) == _normalize_text(new)


def _normalize_json(text: str):
    return _strip_volatile(json.loads(text))


def _strip_volatile(value):
    if isinstance(value, dict):
        return {
            key: _strip_volatile(item)
            for key, item in value.items()
            if key not in _VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def _normalize_text(text: str) -> str:
    kept = [line for line in text.splitlines() if not _TIME_LINE.match(line.strip())]
    return "\n".join(kept)


def _read_text(repo: Path, rel: str) -> str:
    path = repo / rel
    if path.stat().st_size > MAX_BYTES:
        raise PersistError(f"refusing to commit {rel}: file exceeds {MAX_BYTES} bytes")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError:
        raise PersistError(f"refusing to commit {rel}: file is not UTF-8")


def _assert_safe_file(repo: Path, rel: str) -> None:
    if not is_allowed_relative(rel):
        raise PersistError("refusing a path outside the persist allowlist")
    label = secret_label(_read_text(repo, rel))
    if label:
        raise PersistError(f"refusing to commit {rel}: it contains {label}")


def _head_text(repo: Path, rel: str) -> str | None:
    proc = _git(repo, ["show", f"HEAD:{rel}"], check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def _require_head(repo: Path) -> None:
    proc = _git(repo, ["rev-parse", "--verify", "HEAD"], check=False)
    if proc.returncode != 0:
        raise PersistError("repository has no commits")


def _staged_paths(repo: Path) -> list[str]:
    proc = _git(repo, ["diff", "--cached", "--name-only"])
    return sorted(line for line in proc.stdout.splitlines() if line)


def _commit_message(day: str) -> str:
    lines = [
        "persist: save daily results, reports, and backtests",
        "",
        "Automated by daily-jingcai. Includes only result, report, and backtest files whose content changed.",
    ]
    if day:
        lines.append(f"Day: {day}")
    return "\n".join(lines) + "\n"


def _push_head(repo: Path, ref: str) -> None:
    ref = validate_push_ref(ref)
    args = build_push_args(ref)[1:]
    if any(part == "--force" or part == "-f" or part.startswith("+") for part in args):
        raise PersistError("refusing force push")
    first = _git(repo, args, check=False)
    if first.returncode == 0:
        return
    if not _rejected_non_ff(first):
        raise PersistError("git push failed")
    pull = _git(
        repo,
        ["pull", "--rebase", "--autostash", "origin", ref],
        check=False,
    )
    if pull.returncode != 0:
        raise PersistError("git push was not a fast-forward and rebase failed")
    second = _git(repo, args, check=False)
    if second.returncode != 0:
        raise PersistError("git push failed after rebase")


def _rejected_non_ff(proc: subprocess.CompletedProcess[str]) -> bool:
    text = f"{proc.stderr or ''}\n{proc.stdout or ''}"
    return (
        "non-fast-forward" in text
        or "[rejected]" in text
        or "failed to push some refs" in text
    )


def _append_summary(result: PersistResult, ref: str | None) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    lines = ["### Persist", ""]
    if not result.committed:
        lines.append("- no content changes to save")
    else:
        target = ref or "local"
        lines.append(f"- committed {len(result.paths)} files to `{target}`")
        for rel in result.paths:
            lines.append(f"- `{rel}`")
    lines.append("")
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def _git(
    repo: Path,
    args: list[str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise PersistError(f"git {args[0]} failed")
    return proc


if __name__ == "__main__":
    sys.exit(main())
