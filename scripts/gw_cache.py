"""Per-gameweek detail saved in the repo as cache/gwN.json.

Once FPL has locked a gameweek's points (data_checked), its file is written
with "final": true and never fetched again: every manager's team, captain,
chip, automatic subs, transfers, bench points, plus each relevant player's
points and ownership that week. The stats and reports are built from these.

While a gameweek is live, the teams (fixed at the deadline) are cached with
"final": false so later refreshes only need the live player scores.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import fpl

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "cache"


def _path(gw: int) -> Path:
    return CACHE_DIR / f"gw{gw}.json"


def load(gw: int):
    p = _path(gw)
    if not p.exists():
        return None
    with p.open(encoding="utf-8") as f:
        return json.load(f)


def save(gw: int, obj) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    _path(gw).write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n",
                         encoding="utf-8")


def load_all_final() -> dict[int, dict]:
    out = {}
    if CACHE_DIR.exists():
        for p in CACHE_DIR.glob("gw*.json"):
            with p.open(encoding="utf-8") as f:
                c = json.load(f)
            if c.get("final"):
                out[int(c["gw"])] = c
    return dict(sorted(out.items()))


def live_teams(gw: int, entry_ids) -> dict[str, dict | None]:
    """Teams for a live gameweek: fetched once after the deadline, then reused."""
    cached = load(gw)
    want = {str(e) for e in entry_ids}
    if cached and want <= set(cached.get("managers", {})):
        return cached["managers"]
    teams = {}
    for eid in entry_ids:
        teams[str(eid)] = fpl.fetch_picks(eid, gw)
        time.sleep(fpl.PAUSE)
    save(gw, {"gw": gw, "final": False, "managers": teams})
    return teams


def ensure_final(events, entry_ids, fixtures) -> list[int]:
    """Write the final cache for every locked gameweek that doesn't have one.

    Returns the gameweeks newly cached. Raises fpl.FetchError on any failure,
    before anything is written.
    """
    ev = {int(e["id"]): e for e in events}
    locked = [g for g, e in ev.items() if e.get("finished") and e.get("data_checked")]
    todo = [g for g in sorted(locked) if not (load(g) or {}).get("final")]
    if not todo:
        return []

    transfers = {}
    for eid in entry_ids:
        transfers[eid] = fpl.fetch_transfers(eid)
        time.sleep(fpl.PAUSE)
    live = {}
    teams = {}
    played = {}
    for g in todo:
        stats_g = fpl.fetch_live(g)
        live[g] = {el: v[0] for el, v in stats_g.items()}
        played[g] = sorted(el for el, v in stats_g.items() if v[1] > 0)
        teams[g] = {}
        for eid in entry_ids:
            teams[g][eid] = fpl.fetch_picks(eid, g)
            time.sleep(fpl.PAUSE)

    # Ownership that week, for players who were actually in a starting XI.
    starters = {p[0] for g in todo for t in teams[g].values() if t for p in t["picks"] if p[2] > 0}
    ownership = {}
    for el in sorted(starters):
        ownership[el] = fpl.fetch_element_history(el)
        time.sleep(fpl.PAUSE)

    kickoffs: dict[int, list[str]] = {}
    for f in fixtures:
        if f["event"] and f["kickoff"]:
            kickoffs.setdefault(int(f["event"]), []).append(f["kickoff"])

    for g in todo:
        managers = {}
        referenced = set()
        for eid, t in teams[g].items():
            if t is None:
                managers[str(eid)] = None
                continue
            moves = [[x["in"], x["out"]] for x in transfers[eid] if x["event"] == g]
            managers[str(eid)] = {**t, "transfers": moves}
            referenced.update(p[0] for p in t["picks"])
            referenced.update(el for pair in moves for el in pair)
        elements = {}
        for el in sorted(referenced):
            row = {"pts": live[g].get(el, 0)}
            if el in ownership and g in ownership[el]:
                row["sel"] = ownership[el][g][1]
            elements[str(el)] = row
        save(g, {
            "gw": g,
            "final": True,
            # When this run first saw FPL's lock (the report waits 15 minutes after it).
            "locked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ranked_count": int(ev[g].get("ranked_count") or 0),
            "last_kickoff": max(kickoffs.get(g, [""])) or None,
            "managers": managers,
            "elements": elements,
            # Every player's points that week (non-zero only), for transfer verdicts.
            "all_pts": {str(el): p for el, p in sorted(live[g].items()) if p},
            # Players who played at least a minute that week.
            "played": played[g],
        })
    return todo


def backfill_all_points() -> list[int]:
    """Add every player's points, and who played, to final caches saved before
    those were recorded."""
    done = []
    for g, c in load_all_final().items():
        if "all_pts" not in c or "played" not in c:
            stats_g = fpl.fetch_live(g)
            c["all_pts"] = {str(el): v[0] for el, v in sorted(stats_g.items()) if v[0]}
            c["played"] = sorted(el for el, v in stats_g.items() if v[1] > 0)
            save(g, c)
            done.append(g)
            time.sleep(fpl.PAUSE)
    return done


def draft(gw, entry_ids, teams, live, lineups, event, fixtures, total_players):
    """Detail for a live gameweek in the same shape as a final cache, using our
    own automatic substitutions (for a draft report before FPL locks it).
    Not saved. Raises fpl.FetchError on any failure."""
    managers, referenced = {}, set()
    for eid in entry_ids:
        t = teams.get(str(eid))
        if not t:
            managers[str(eid)] = None
            continue
        mult = lineups.get(str(eid), {}).get("mult", {})
        picks = [[p[0], p[1], mult.get(p[0], 0), p[3], p[4]] for p in t["picks"]]
        moves = [[x["in"], x["out"]] for x in fpl.fetch_transfers(eid) if x["event"] == gw]
        time.sleep(fpl.PAUSE)
        managers[str(eid)] = {**t, "picks": picks, "transfers": moves,
                              "bench": sum(live.get(p[0], (0, 0))[0] for p in picks if p[2] == 0)}
        referenced.update(p[0] for p in picks)
        referenced.update(el for pair in moves for el in pair)
    starters = {p[0] for t in managers.values() if t for p in t["picks"] if p[2] > 0}
    ownership = {}
    for el in sorted(starters):
        ownership[el] = fpl.fetch_element_history(el)
        time.sleep(fpl.PAUSE)
    elements = {}
    for el in sorted(referenced):
        row = {"pts": live.get(el, (0, 0))[0]}
        if el in ownership and gw in ownership[el]:
            row["sel"] = ownership[el][gw][1]
        elements[str(el)] = row
    kickoffs = [f["kickoff"] for f in fixtures if f["event"] == gw and f["kickoff"]]
    return {"gw": gw, "final": False, "draft": True,
            "ranked_count": int(event.get("ranked_count") or total_players or 0),
            "last_kickoff": max(kickoffs) if kickoffs else None,
            "managers": managers, "elements": elements}
