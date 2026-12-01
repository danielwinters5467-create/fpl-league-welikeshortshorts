#!/usr/bin/env python3
"""Decide whether a scheduled run has anything to do (no network needed).

The workflow wakes every 30 minutes; this reads data.json and says "go" only:
  - during a gameweek: from the deadline until FPL locks the points,
  - for the nightly refresh (the first runs after midnight UK time),
  - when a gameweek report is due (09:15 UK the day after the last match).
Manual runs and pushes always go.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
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


def main() -> int:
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
