"""Small client for the public Fantasy Premier League API (no login needed)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

API = "https://fantasy.premierleague.com/api"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# Chips whose effect on multipliers we compute ourselves. Anything else falls
# back to the multiplier FPL reports on each pick.
KNOWN_CHIPS = {None, "bboost", "3xc", "wildcard", "freehit"}
PAUSE = 0.15  # seconds between requests, to be polite to FPL


class FetchError(Exception):
    """A request to the FPL API failed. Nothing will be written."""


class NotFound(FetchError):
    """The API returned 404 for this resource."""


def get_json(path: str, retries: int = 3):
    url = f"{API}{path}"
    last = "unknown error"
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-GB,en;q=0.9",
            "Referer": "https://fantasy.premierleague.com/",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFound(f"{url} returned 404") from exc
            last = f"HTTP {exc.code}"
        except (OSError, ValueError) as exc:  # network errors, bad JSON
            last = f"{type(exc).__name__}: {exc}"
        if attempt < retries:
            time.sleep(3 * attempt)
    raise FetchError(f"{url} failed after {retries} attempts ({last})")


def fetch_league(league_id: int):
    """Return (league info, {entry_id: {player_name, entry_name}}), all pages.

    League info is {"name", "created"} (created is an ISO timestamp).
    """
    members: dict[int, dict] = {}
    info = {}
    page = 1
    while True:
        d = get_json(f"/leagues-classic/{league_id}/standings/?page_standings={page}")
        if not isinstance(d, dict):  # e.g. "The game is being updated."
            raise FetchError(f"league standings: unexpected response {str(d)[:60]!r}")
        league = d.get("league", {})
        info = {"name": league.get("name", ""), "created": league.get("created")}
        for row in d["standings"]["results"]:
            members[int(row["entry"])] = {
                "player_name": " ".join(str(row["player_name"]).split()),
                "entry_name": str(row["entry_name"]).strip(),
            }
        if not d["standings"].get("has_next"):
            break
        page += 1
        if page > 100:
            raise FetchError("league standings: too many pages")
    if not members:
        raise FetchError("league standings returned no managers")
    return info, members


def fetch_histories(entry_ids):
    """Each manager's season so far and their previous seasons.

    Returns (current, past):
      current = {entry_id: {gw: (points, transfer_cost, transfers_made, bench_points)}}
      past    = {entry_id: {season_name: (total_points, overall_rank)}}
    """
    out, past = {}, {}
    for eid in entry_ids:
        hist = get_json(f"/entry/{eid}/history/")
        if not isinstance(hist, dict):
            raise FetchError(f"history for {eid}: unexpected response {str(hist)[:60]!r}")
        past[eid] = {str(p["season_name"]): (int(p["total_points"]), int(p.get("rank") or 0))
                     for p in hist.get("past", [])}
        out[eid] = {
            int(row["event"]): (
                int(row["points"]),
                int(row["event_transfers_cost"]),
                int(row.get("event_transfers") or 0),
                int(row.get("points_on_bench") or 0),
            )
            for row in hist.get("current", [])
        }
        time.sleep(PAUSE)
    return out, past


def fetch_live_points(gw: int) -> dict[int, int]:
    """{element_id: total points this gameweek} from the live endpoint."""
    live = get_json(f"/event/{gw}/live/")
    elements = live["elements"]
    if isinstance(elements, dict):  # very old API shape
        elements = [{"id": int(k), **v} for k, v in elements.items()]
    return {int(el["id"]): int(el["stats"]["total_points"]) for el in elements}


def fetch_picks(eid: int, gw: int):
    """A manager's team for a gameweek, compacted. None if they had no team.

    Picks are [element, position, multiplier, is_captain, is_vice_captain].
    Only available once the gameweek's deadline has passed.
    """
    try:
        d = get_json(f"/entry/{eid}/event/{gw}/picks/")
    except NotFound:
        return None
    eh = d.get("entry_history") or {}
    return {
        "chip": d.get("active_chip"),
        "picks": [
            [int(p["element"]), int(p["position"]), int(p.get("multiplier", 0)),
             1 if p.get("is_captain") else 0, 1 if p.get("is_vice_captain") else 0]
            for p in d["picks"]
        ],
        "autosubs": [[int(s["element_out"]), int(s["element_in"])]
                     for s in d.get("automatic_subs") or []],
        "points": int(eh.get("points", 0)),
        "hits": int(eh.get("event_transfers_cost", 0)),
        "bench": int(eh.get("points_on_bench", 0)),
    }


def pick_multiplier(pick, chip) -> int:
    """Multiplier from the original team sheet: captain/triple captain and
    bench boost applied, automatic substitutions ignored."""
    element, position, api_mult, is_captain, _ = pick
    if chip not in KNOWN_CHIPS:
        return api_mult
    mult = 1 if (position <= 11 or chip == "bboost") else 0
    if is_captain:
        mult = 3 if chip == "3xc" else 2
    return mult


def provisional_points(team, player_pts) -> int:
    return sum(player_pts.get(p[0], 0) * pick_multiplier(p, team["chip"]) for p in team["picks"])


def fetch_transfers(eid: int):
    """Every transfer this season: [{event, in, out}]."""
    return [
        {"event": int(t["event"]), "in": int(t["element_in"]), "out": int(t["element_out"])}
        for t in get_json(f"/entry/{eid}/transfers/")
    ]


def fetch_element_history(element: int):
    """{gw: (points, selected_count)} for one player this season."""
    d = get_json(f"/element-summary/{element}/")
    out: dict[int, list] = {}
    for row in d.get("history", []):
        gw = int(row["round"])
        pts, sel = out.get(gw, (0, 0))
        # Double gameweeks have two rows; points add up, ownership is the same.
        out[gw] = (pts + int(row["total_points"]), max(sel, int(row.get("selected") or 0)))
    return out


def fetch_fixtures():
    """Every fixture this season (event, home/away team ids, kick-off)."""
    return [
        {"event": f.get("event"), "h": int(f["team_h"]), "a": int(f["team_a"]),
         "kickoff": f.get("kickoff_time"), "finished": bool(f.get("finished"))}
        for f in get_json("/fixtures/")
    ]
