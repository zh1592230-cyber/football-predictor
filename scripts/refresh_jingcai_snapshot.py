#!/usr/bin/env python3
"""在能打开竞彩网的电脑上刷新已提交的在售计算器快照。

GitHub 托管 runner 访问 sporttery.cn 通常得到 HTTP 567，写不出这份文件。
本脚本与工作流 ``refresh-jingcai-snapshot`` 都调用
``src.data.public_sporttery.write_snapshot``，校验通过后才写入
``data/public/jingcai_calculator.json``（UTC 与北京时间、来源 URL、sha256）。

只使用 Python 标准库。macOS / Windows / Linux 均可。

    python scripts/refresh_jingcai_snapshot.py
    python scripts/refresh_jingcai_snapshot.py --commit
    python scripts/refresh_jingcai_snapshot.py --commit --push

``--push`` 会先提交再推送。提交只包含这一份快照，不使用 --force。
密钥不会打印。文件里若出现密钥赋值，则不提交。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.data.public_http import PublicSourceError
from src.data.public_sporttery import SNAPSHOT_RELATIVE, write_snapshot
from src.persist import secret_label

_SNAPSHOT_RELATIVE = SNAPSHOT_RELATIVE
_USERINFO = re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@")


def _redact(text: str) -> str:
    return _USERINFO.sub(r"\1\2:***@", text or "")


def _git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def _inside(repo: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(repo.resolve())
    except ValueError:
        return False
    return True


def commit_snapshot(repo: Path, path: Path, *, push: bool) -> int:
    """Stage only the snapshot. Return 0 on success or when nothing changed."""
    if not path.is_file():
        print("快照文件不存在，未提交。")
        return 2
    if not _inside(repo, path):
        print("快照不在这个 git 仓库里，已写入但未提交。")
        return 2
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"快照无法读取，未提交: {exc.__class__.__name__}")
        return 2
    label = secret_label(text)
    if label:
        print(f"快照未提交: 文件里出现了 {label} 的赋值。没有打印该值。")
        return 2
    relative = path.resolve().relative_to(repo.resolve()).as_posix()
    added = _git(repo, ["add", "--", relative])
    if added.returncode != 0:
        print("git add 失败，未提交。")
        print(_redact(added.stderr).strip())
        return 2
    staged = _git(repo, ["diff", "--cached", "--quiet", "--", relative])
    if staged.returncode == 0:
        print("快照内容没有变化，未新建提交。")
        return 0
    committed = _git(
        repo,
        ["commit", "-m", "Update the committed Jingcai calculator snapshot", "--", relative],
    )
    if committed.returncode != 0:
        print("git commit 失败。快照文件仍在磁盘上。")
        print(_redact(committed.stderr).strip())
        return 2
    print(f"已提交 {relative}")
    if not push:
        return 0
    pushed = _git(repo, ["push"])
    if pushed.returncode != 0:
        print("git push 失败。提交还在本地，没有使用 --force。")
        print(_redact(pushed.stderr).strip())
        return 2
    print("已推送到远端。")
    return 0


def refresh(*, transport=None, commit: bool = False, push: bool = False, repo: Path | None = None) -> int:
    """Fetch, validate, and write the snapshot. Optionally commit and push it."""
    try:
        info = write_snapshot(transport=transport)
    except PublicSourceError as exc:
        print(f"竞彩快照未写入: {exc}")
        return 1
    print(f"已写入 {info['path']}")
    print(f"fetched_at_utc={info['fetched_at_utc']}")
    print(f"fetched_at_beijing={info['fetched_at_beijing']}")
    print(f"source_url={info['source_url']}")
    print(f"sha256={info['sha256']}")
    if not commit and not push:
        return 0
    return commit_snapshot(repo or ROOT, Path(info["path"]), push=push)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在本机刷新竞彩在售计算器快照")
    parser.add_argument("--commit", action="store_true", help="写入成功后只提交这一份快照")
    parser.add_argument("--push", action="store_true", help="提交后 git push（不含 --force）")
    args = parser.parse_args(argv)
    return refresh(commit=args.commit, push=args.push)


if __name__ == "__main__":
    raise SystemExit(main())
