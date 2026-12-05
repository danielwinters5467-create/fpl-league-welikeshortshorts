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


def fetch_live(gw: int) -> dict[int, tuple[int, int]]:
    """{element_id: (points, minutes)} this gameweek, from the live endpoint."""
    live = get_json(f"/event/{gw}/live/")
    elements = live["elements"]
    if isinstance(elements, dict):  # very old API shape
        elements = [{"id": int(k), **v} for k, v in elements.items()]
    return {int(el["id"]): (int(el["stats"]["total_points"]), int(el["stats"].get("minutes") or 0))
            for el in elements}


def fetch_live_points(gw: int) -> dict[int, int]:
    """{element_id: total points this gameweek}."""
    return {el: v[0] for el, v in fetch_live(gw).items()}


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


# Allowed numbers of goalkeepers, defenders, midfielders and forwards in a starting XI.
FORMATION = {1: (1, 1), 2: (3, 5), 3: (2, 5), 4: (1, 3)}


def _valid(xi, etype) -> bool:
    counts = {k: 0 for k in FORMATION}
    for el in xi:
        counts[etype.get(el, 3)] += 1
    return all(lo <= counts[k] <= hi for k, (lo, hi) in FORMATION.items())


def live_lineup(team, live, etype, match_over):
    """Multipliers for a live gameweek, following FPL's automatic substitution rules.

    A starter is replaced once his team's matches are over and he played 0 minutes:
    by the highest-priority bench player who has played, goalkeeper for goalkeeper,
    as long as the formation stays valid. If the captain didn't play, the
    vice-captain gets the armband. Bench Boost means no substitutions.

    live: {element: (points, minutes)}; etype: {element: 1-4};
    match_over(element) -> True once all of the player's matches are finished.
    Returns ({element: multiplier}, [(out, in)], captain element or None).
    """
    chip = team.get("chip")
    picks = sorted(team["picks"], key=lambda p: p[1])
    if chip not in KNOWN_CHIPS:
        return {p[0]: p[2] for p in picks}, [], None
    mins = lambda el: live.get(el, (0, 0))[1]
    missed = lambda el: match_over(el) and mins(el) == 0
    starters = [p[0] for p in picks if p[1] <= 11]
    bench = [p[0] for p in picks if p[1] > 11]
    xi, subs = list(starters), []
    if chip != "bboost":
        used = set()
        for s in starters:
            if not missed(s):
                continue
            for b in bench:
                if b in used or mins(b) <= 0 or (etype.get(s) == 1) != (etype.get(b) == 1):
                    continue
                trial = [b if x == s else x for x in xi]
                if _valid(trial, etype):
                    xi, used = trial, used | {b}
                    subs.append((s, b))
                    break
    mult = {el: 1 for el in (starters + bench if chip == "bboost" else xi)}
    captain = next((p[0] for p in picks if p[3]), None)
    vice = next((p[0] for p in picks if p[4]), None)
    if captain is not None and missed(captain):
        captain = vice if (vice is not None and not missed(vice)) else None
    if captain is not None and captain in mult:
        mult[captain] = 3 if chip == "3xc" else 2
    return {p[0]: mult.get(p[0], 0) for p in picks}, subs, captain


def provisional_points(team, live, etype, match_over):
    """(points, subs, captain) for a live gameweek, auto-subs included."""
    mult, subs, captain = live_lineup(team, live, etype, match_over)
    return sum(live.get(el, (0, 0))[0] * m for el, m in mult.items()), subs, captain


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
         "kickoff": f.get("kickoff_time"), "finished": bool(f.get("finished")),
         "started": bool(f.get("started")),
         "over": bool(f.get("finished") or f.get("finished_provisional"))}
        for f in get_json("/fixtures/")
    ]
