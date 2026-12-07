"""Beijing date and run stamp for the daily job.

The Actions cron is ``0 0 * * *`` UTC, which is 08:00 Asia/Shanghai all year.
China Standard Time is UTC+8 and does not observe daylight saving, so the
clock does not drift with the season. GitHub may still start the job late.
A scheduled run uses the workflow ``created_at`` when that timestamp is
known, so a late runner keeps the day the cron was queued for. Without it,
a scheduled run that starts before 08:00 Asia/Shanghai uses the previous
calendar date. A manual run uses the Beijing calendar date unless a date
was passed in.

Reports stay on ``report_YYYY-MM-DD``. ``run_started_at`` lets a later
writer skip a file that a newer run already saved.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))
SLOT_HOUR = 8
RUN_STARTED_ENV = "DAILY_RUN_STARTED_AT"


def parse_run_started(value: object) -> datetime | None:
    """Parse an ISO timestamp. Return None when it is missing or invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def current_run_started_at() -> str:
    """Stamp for this process. A bad environment value falls back to now."""
    parsed = parse_run_started(os.environ.get(RUN_STARTED_ENV, ""))
    if parsed is None:
        parsed = datetime.now(timezone.utc)
    return parsed.isoformat()


def keep_existing_run(existing: datetime | None, incoming: datetime | None) -> bool:
    """True when the file already stored was started after ``incoming``."""
    if existing is None or incoming is None:
        return False
    return existing > incoming


def run_started_from_output(rel: str, text: str) -> datetime | None:
    """Read ``run_started_at`` from a JSON document or a markdown line."""
    if rel.endswith(".json"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict):
            return parse_run_started(payload.get("run_started_at"))
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("run_started_at:"):
            return parse_run_started(stripped.split(":", 1)[1].strip())
    return None


def intended_daily_date(
    now: datetime | None = None,
    *,
    event: str = "manual",
    explicit: str | None = None,
    scheduled_at: datetime | None = None,
) -> str:
    """Return the ``YYYY-MM-DD`` the daily job should write.

    ``explicit`` wins. A scheduled run with ``scheduled_at`` uses that
    instant's Beijing calendar date (the workflow ``created_at``). A
    scheduled run without it uses the most recent 08:00 Asia/Shanghai
    slot. Any other event uses the Beijing calendar date of ``now``.
    """
    from src.utils import validate_date

    if explicit is not None and str(explicit).strip():
        return validate_date(str(explicit).strip())
    if event == "schedule" and scheduled_at is not None:
        if scheduled_at.tzinfo is None:
            raise ValueError("scheduled_at must include a timezone")
        return scheduled_at.astimezone(BEIJING).date().isoformat()
    clock = now or datetime.now(BEIJING)
    if clock.tzinfo is None:
        raise ValueError("now must include a timezone")
    local = clock.astimezone(BEIJING)
    if event == "schedule" and local.hour < SLOT_HOUR:
        local = local - timedelta(days=1)
    return local.date().isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the Beijing date for a daily run")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "manual"))
    parser.add_argument("--date", default="")
    parser.add_argument("--scheduled-at", default="")
    args = parser.parse_args(argv)
    scheduled_text = args.scheduled_at.strip()
    scheduled = parse_run_started(scheduled_text) if scheduled_text else None
    if scheduled_text and scheduled is None:
        print("daily date: scheduled-at must be an ISO-8601 timestamp", file=sys.stderr)
        return 2
    try:
        day = intended_daily_date(
            event=args.event or "manual",
            explicit=args.date.strip() or None,
            scheduled_at=scheduled,
        )
    except ValueError as error:
        print(f"daily date: {error}", file=sys.stderr)
        return 2
    print(day)
    return 0


if __name__ == "__main__":
    sys.exit(main())
