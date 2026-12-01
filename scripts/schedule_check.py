#!/usr/bin/env python3
"""Decide whether a scheduled run has anything to do (no network needed).

The workflow wakes every 30 minutes; this reads data.json and says "go" only:
  - during a gameweek: from the deadline until FPL locks the points,
  - for the nightly refresh (the first runs after midnight UK time),
  - when a gameweek report is due (09:15 UK the day after the last match).
Manual runs and pushes always go.

With --next-wake it instead works out when the next run should start, so the
workflow can start it itself rather than rely on GitHub's scheduler, which
often runs late or skips runs:
  - during a gameweek: in about 30 minutes,
  - otherwise: at the next deadline or report time, if it's within 24 hours,
  - otherwise: nothing (the 30-minute schedule and nightly run take over).
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


def parse(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def reasons(data, now):
    out = []
    g = data.get("gameweek", {})
    if g.get("live_gw") or g.get("hero_status") == "finished":
        out.append("gameweek in progress")
    if g.get("next_deadline") and now >= parse(g["next_deadline"]):
        out.append("a deadline has passed")
    if now.astimezone(ZoneInfo("Europe/London")).hour == 0:
        out.append("nightly refresh")
    due = g.get("report_due")
    if due and now >= parse(due["due_at"]):
        out.append(f"GW{due['gw']} report due")
    return out


GAP = 28 * 60                   # between refreshes during a gameweek (plus run time)
MIN_SLEEP = 10 * 60             # never chain faster than this (e.g. while FPL is down)
MAX_SLEEP = 5 * 3600 + 45 * 60  # a GitHub job can run for at most 6 hours
LOOKAHEAD = 24 * 3600


def next_wake(data, now):
    """(seconds until the next run should start, why) or (None, why)."""
    g = data.get("gameweek", {})
    if g.get("live_gw") or g.get("hero_status") == "finished":
        return GAP, "gameweek in progress"
    upcoming = []
    due = g.get("report_due")
    if due:
        upcoming.append((parse(due["due_at"]), f"GW{due['gw']} report"))
    if g.get("next_deadline"):
        upcoming.append((parse(g["next_deadline"]) + timedelta(minutes=10), "the next deadline"))
    upcoming = [(t, why) for t, why in upcoming if (t - now).total_seconds() <= LOOKAHEAD]
    if not upcoming:
        return None, "nothing due in the next 24 hours"
    t, why = min(upcoming)
    secs = int((t - now).total_seconds())
    return min(max(secs, MIN_SLEEP), MAX_SLEEP), why


def wake_main() -> int:
    p = ROOT / "data.json"
    secs, why = (next_wake(json.loads(p.read_text(encoding="utf-8")), datetime.now(timezone.utc))
                 if p.exists() else (None, "no data yet"))
    print(f"Next run: {'in ' + str(round(secs / 60)) + ' min (' + why + ')' if secs else 'none (' + why + ')'}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"sleep={secs or ''}\n")
    return 0


def main() -> int:
    if "--next-wake" in sys.argv:
        return wake_main()
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event and event != "schedule":
        why = [f"{event} run"]
    else:
        p = ROOT / "data.json"
        why = (reasons(json.loads(p.read_text(encoding="utf-8")), datetime.now(timezone.utc))
               if p.exists() else ["no data yet"])
    due = bool(why)
    print(f"Due: {'yes (' + ', '.join(why) + ')' if due else 'no, nothing to do'}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"due={'true' if due else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
