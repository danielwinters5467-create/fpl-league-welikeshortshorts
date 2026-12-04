#!/usr/bin/env python3
"""Send the phone notification for a gameweek report that has just been published.

Run by the workflow after the site is deployed:  python3 scripts/notify.py 13
Reads NTFY_TOPIC (and NOTIFY_PROBLEM, if the AI write-up failed) from the environment.
"""

from __future__ import annotations

import os
import sys

import report
from update_data import CONFIG_FILE, DEFAULT_CONFIG, INDEX_FILE, load_json, site_url


def main() -> int:
    gw = int(sys.argv[1])
    config = {**DEFAULT_CONFIG, **(load_json(CONFIG_FILE, {}) or {})}
    site = site_url(config, INDEX_FILE.read_text(encoding="utf-8"))
    report.notify(report.load(gw), site, os.environ.get("NOTIFY_PROBLEM") or None,
                  os.environ.get("NOTIFY_KIND") or "final")
    return 0


if __name__ == "__main__":
    sys.exit(main())
