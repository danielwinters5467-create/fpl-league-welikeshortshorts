#!/usr/bin/env python3
"""
Build data.json for the FPL Team Battle site.

Fetches the public FPL API (no login needed), works out each gameweek's team
scores, winners, fines and rollovers, and writes data.json. It also refreshes
the Open Graph tags in index.html so WhatsApp link previews show the current
overall score.

Safety: everything is fetched into memory first. If any request fails, the
script stops before writing anything, so the previous data.json is kept.
data.json is only rewritten when the data has actually changed.

Usage:
    python3 scripts/update_data.py            # normal run
    python3 scripts/update_data.py --strict   # exit 1 if a fetch fails

By default a failed fetch prints a warning and exits 0, so a temporary FPL
outage ("the game is being updated") doesn't turn the scheduled run red.

Standard library only: no pip install needed.
"""

from __future__ import annotations

import copy
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data.json"
TEAMS_FILE = ROOT / "teams.json"
CONFIG_FILE = ROOT / "config.json"
INDEX_FILE = ROOT / "index.html"

API = "https://fantasy.premierleague.com/api"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TEAM_SIZE = 7
DEFAULT_CONFIG = {
    "league_id": 549694,
    "fine_per_player": 5,
    "season_fine_per_player": 50,
    "settled_up_to_gw": 0,
    "site_url": "",
}
# Only used the very first time, when teams.json doesn't exist yet.
DEFAULT_TEAM_A = [
    "Daniel Winters", "Mark Smith", "Billy James", "Harry James",
    "Ryan Skingle", "Adam Knauer", "James Ward",
]
# Chips whose effect on multipliers we compute ourselves. Anything else falls
# back to the multiplier FPL reports on each pick.
KNOWN_CHIPS = {None, "bboost", "3xc", "wildcard", "freehit"}


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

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
    """Return (league name, {entry_id: {player_name, entry_name}}), all pages."""
    members: dict[int, dict] = {}
    name = ""
    page = 1
    while True:
        d = get_json(f"/leagues-classic/{league_id}/standings/?page_standings={page}")
        name = d.get("league", {}).get("name", "")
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
    return name, members


def fetch_histories(entry_ids):
    """{entry_id: {gw: (points, transfer_cost)}} from each manager's history."""
    out = {}
    for eid in entry_ids:
        hist = get_json(f"/entry/{eid}/history/")
        out[eid] = {
            int(row["event"]): (int(row["points"]), int(row["event_transfers_cost"]))
            for row in hist.get("current", [])
        }
        time.sleep(0.15)
    return out


def fetch_provisional(gw: int, entry_ids):
    """Live points for an unfinished gameweek, from picks + live player scores.

    Applies captain / triple-captain multipliers and bench boost, ignores
    automatic substitutions. Returns {entry_id: (points, cost, chip) or None}.
    """
    live = get_json(f"/event/{gw}/live/")
    elements = live["elements"]
    if isinstance(elements, dict):  # very old API shape
        elements = [{"id": int(k), **v} for k, v in elements.items()]
    player_pts = {int(el["id"]): int(el["stats"]["total_points"]) for el in elements}

    out = {}
    for eid in entry_ids:
        try:
            picks = get_json(f"/entry/{eid}/event/{gw}/picks/")
        except NotFound:
            out[eid] = None  # no team picked for this gameweek
            continue
        chip = picks.get("active_chip")
        total = 0
        for p in picks["picks"]:
            if chip in KNOWN_CHIPS:
                mult = 1 if (p["position"] <= 11 or chip == "bboost") else 0
                if p.get("is_captain"):
                    mult = 3 if chip == "3xc" else 2
            else:
                mult = int(p.get("multiplier", 0))
            total += player_pts.get(int(p["element"]), 0) * mult
        cost = int(picks.get("entry_history", {}).get("event_transfers_cost", 0))
        out[eid] = (total, cost, chip)
        time.sleep(0.15)
    return out


# --------------------------------------------------------------------------
# Config & teams
# --------------------------------------------------------------------------

def load_json(path: Path, default=None):
    if not path.exists():
        return copy.deepcopy(default)
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def norm(name) -> str:
    return " ".join(str(name).split()).casefold()


def default_teams(members):
    """Build a first teams.json: Team A by name, Team B = everyone else."""
    by_name = {norm(m["player_name"]): eid for eid, m in members.items()}
    a_ids = []
    a_list = []
    for n in DEFAULT_TEAM_A:
        eid = by_name.get(norm(n))
        a_list.append({"name": n, "entry_id": eid})
        if eid:
            a_ids.append(eid)
    b_list = [
        {"name": m["player_name"], "entry_id": eid}
        for eid, m in members.items() if eid not in a_ids
    ]
    return {
        "_readme": (
            "Edit freely. Managers are matched to the league by name "
            "(case-insensitive); entry_id is used if the name doesn't match. "
            "Anyone in the league who isn't listed here is put in Team B."
        ),
        "teams": {
            "A": {"name": "Team A", "short": "A", "managers": a_list},
            "B": {"name": "Team B", "short": "B", "managers": b_list},
        },
    }


def resolve_teams(teams_cfg, members):
    """Map every league member to team "A" or "B".

    Returns (assignment {eid: key}, display_names {eid: name}, issues).
    """
    issues = []
    by_name: dict[str, list[int]] = {}
    for eid, m in members.items():
        by_name.setdefault(norm(m["player_name"]), []).append(eid)

    cfg_teams = teams_cfg.get("teams", {})
    labels = {k: (cfg_teams.get(k, {}).get("name") or f"Team {k}") for k in ("A", "B")}
    assignment: dict[int, str] = {}
    display: dict[int, str] = {}

    for key in ("A", "B"):
        for listed in cfg_teams.get(key, {}).get("managers", []):
            name = " ".join(str(listed.get("name") or "").split())
            raw_id = listed.get("entry_id")
            eid = int(raw_id) if str(raw_id or "").isdigit() else None
            cands = by_name.get(norm(name), []) if name else []
            match = None
            if len(cands) == 1:
                match = cands[0]
            elif len(cands) > 1:
                match = eid if eid in cands else None
                if match is None:
                    issues.append(("warning",
                        f"{labels[key]}: “{name}” matches {len(cands)} managers "
                        f"in the league. Add the right entry_id in teams.json."))
            elif eid in members:
                match = eid
                issues.append(("info",
                    f"{labels[key]}: “{name}” didn't match by name, so matched "
                    f"by entry ID to “{members[eid]['player_name']}”."))
            else:
                issues.append(("warning",
                    f"{labels[key]}: “{name or raw_id}” isn't in the league "
                    f"(no manager with that name)."))
            if match is None:
                continue
            if match in assignment:
                issues.append(("warning",
                    f"“{members[match]['player_name']}” is listed in both teams; "
                    f"kept in {labels[assignment[match]]}."))
                continue
            assignment[match] = key
            display[match] = name or members[match]["player_name"]

    # Team B is everyone else in the league.
    for eid, m in members.items():
        if eid not in assignment:
            assignment[eid] = "B"
            display[eid] = m["player_name"]
            if cfg_teams.get("B", {}).get("managers"):
                issues.append(("info",
                    f"“{m['player_name']}” isn't in teams.json, so was added to "
                    f"{labels['B']}."))

    for key in ("A", "B"):
        n = sum(1 for v in assignment.values() if v == key)
        if n != TEAM_SIZE:
            issues.append(("warning",
                f"{labels[key]} has {n} managers, expected {TEAM_SIZE}."))
    return assignment, display, issues


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def money(x) -> str:
    return f"£{x:g}" if float(x).is_integer() else f"£{x:.2f}"


def gw_span(gws) -> str:
    if not gws:
        return ""
    return f"GW{gws[0]}" if len(gws) == 1 else f"GW{gws[0]}–{gws[-1]}"


def build_data(config, teams_cfg, league_name, members, bootstrap,
               histories, provisional, live_gw, issues):
    fine = config["fine_per_player"]
    settled = config["settled_up_to_gw"]

    events = bootstrap["events"]
    ev = {int(e["id"]): e for e in events}
    finished = [int(e["id"]) for e in events if e.get("finished")]
    nxt = next((e for e in events if e.get("is_next")), None)
    gw_list = finished + ([live_gw] if live_gw else [])

    def status_of(g):
        if g == live_gw:
            return "live"
        return "confirmed" if ev[g].get("data_checked") else "finished"

    assignment, display, team_issues = resolve_teams(teams_cfg, members)
    issues = issues + team_issues
    cfg_teams = teams_cfg.get("teams", {})
    teams = {}
    for key in ("A", "B"):
        t = cfg_teams.get(key, {})
        teams[key] = {
            "name": t.get("name") or f"Team {key}",
            "short": t.get("short") or key,
            # assignment keeps the teams.json order, then anyone auto-added.
            "manager_ids": [eid for eid, k in assignment.items() if k == key],
        }

    # Per-manager, per-gameweek net points.
    net: dict[int, dict[int, int]] = {}
    rows: dict[int, list] = {}
    for eid in members:
        net[eid], rows[eid] = {}, []
        missing = []
        for g in gw_list:
            if g == live_gw:
                pr = provisional.get(eid)
                pts, hits = (pr[0], pr[1]) if pr else (0, 0)
                if pr is None:
                    missing.append(g)
            else:
                if g not in histories[eid]:
                    missing.append(g)
                pts, hits = histories[eid].get(g, (0, 0))
            net[eid][g] = pts - hits
            rows[eid].append({"gw": g, "points": pts, "hits": hits, "net": pts - hits})
        if missing:
            issues.append(("info",
                f"{display[eid]} has no FPL score for "
                f"{', '.join('GW' + str(g) for g in missing)} (counted as 0)."))

    # Results, fines and rollovers.
    results = []
    ties_run: list[int] = []
    cumulative = {"A": 0, "B": 0}
    for g in gw_list:
        status = status_of(g)
        scores = {k: sum(net[eid][g] for eid in teams[k]["manager_ids"]) for k in ("A", "B")}
        for k in ("A", "B"):
            cumulative[k] += scores[k]
        stake = fine * (1 + len(ties_run))
        if scores["A"] > scores["B"]:
            winner, loser = "A", "B"
        elif scores["B"] > scores["A"]:
            winner, loser = "B", "A"
        else:
            winner, loser = "tie", None

        if winner == "tie":
            note = (f"Level so far – {money(stake)} would roll over" if status == "live"
                    else f"Tie – {money(stake)} rolls over to GW{g + 1} ({money(stake + fine)} each)")
        elif ties_run:
            note = f"Includes rollover from {gw_span(ties_run)}"
        else:
            note = ""

        results.append({
            "gw": g,
            "status": status,
            "scores": scores,
            "cumulative": dict(cumulative),  # season totals after this GW
            "margin": abs(scores["A"] - scores["B"]),
            "winner": winner,
            "loser": loser,
            "stake": stake,
            "fine": stake if loser else 0,
            "rollover_from": list(ties_run),
            "note": note,
            "settled": g <= settled,
        })
        if status != "live":
            ties_run = ties_run + [g] if winner == "tie" else []

    final = [r for r in results if r["status"] != "live"]

    # Personal fines (finished gameweeks only).
    fines_total = {eid: 0 for eid in members}
    fines_out = {eid: 0 for eid in members}
    for r in final:
        if not r["loser"]:
            continue
        for eid in teams[r["loser"]]["manager_ids"]:
            fines_total[eid] += r["fine"]
            if r["gw"] > settled:
                fines_out[eid] += r["fine"]

    # Season total: the team with the lower cumulative score (net of hits)
    # pays the season fine per player. It only becomes a real fine once
    # every gameweek of the season has finished.
    season_fine = config["season_fine_per_player"]
    season_over = bool(events) and all(e.get("finished") for e in events)
    totals = dict(results[-1]["cumulative"]) if results else {"A": 0, "B": 0}
    if totals["A"] == totals["B"]:
        leader, trailer = "tie", None
    else:
        leader = "A" if totals["A"] > totals["B"] else "B"
        trailer = "B" if leader == "A" else "A"
    season = {
        "totals": totals,
        "leader": leader,
        "loser": trailer,
        "margin": abs(totals["A"] - totals["B"]),
        "through_gw": gw_list[-1] if gw_list else None,
        "includes_live_gw": live_gw,
        "total_gws": len(events),
        "final": season_over,
        "fine_per_player": season_fine,
    }
    if season_over and trailer:
        last_gw = events[-1]["id"]
        for eid in teams[trailer]["manager_ids"]:
            fines_total[eid] += season_fine
            if last_gw > settled:
                fines_out[eid] += season_fine

    standings = {
        "played": len(final),
        "first_gw": final[0]["gw"] if final else None,
        "last_gw": final[-1]["gw"] if final else None,
        "ties": sum(1 for r in final if r["winner"] == "tie"),
        "season": season,
    }
    for key in ("A", "B"):
        ids = teams[key]["manager_ids"]
        standings[key] = {
            "won": sum(1 for r in final if r["winner"] == key),
            "lost": sum(1 for r in final if r["loser"] == key),
            "fines_total": sum(fines_total[e] for e in ids),
            "fines_outstanding": sum(fines_out[e] for e in ids),
        }

    hero_gw = live_gw or (finished[-1] if finished else None)
    gameweek = {
        "hero_gw": hero_gw,
        "hero_status": status_of(hero_gw) if hero_gw else None,
        "live_gw": live_gw,
        "last_finished_gw": finished[-1] if finished else None,
        "next_gw": int(nxt["id"]) if nxt else None,
        "next_deadline": nxt.get("deadline_time") if nxt else None,
        # After the last finished GW: what the next result is worth.
        "next_stake": fine * (1 + len(ties_run)),
        "rollover_from": ties_run,
    }

    # Manager table.
    season = {eid: sum(r["net"] for r in rows[eid]) for eid in members}
    ordered = sorted(members, key=lambda e: -season[e])
    rank = {}
    for i, eid in enumerate(ordered):
        prev = ordered[i - 1] if i else None
        rank[eid] = rank[prev] if prev is not None and season[prev] == season[eid] else i + 1

    managers = []
    for key in ("A", "B"):
        for eid in teams[key]["manager_ids"]:
            hero_row = next((r for r in rows[eid] if r["gw"] == hero_gw), None)
            managers.append({
                "id": eid,
                "name": display[eid],
                "fpl_name": members[eid]["player_name"],
                "entry_name": members[eid]["entry_name"],
                "team": key,
                "rank": rank[eid],
                "gw_net": hero_row["net"] if hero_row else 0,
                "season_net": season[eid],
                "hits": sum(r["hits"] for r in rows[eid]),
                "fines_total": fines_total[eid],
                "fines_paid": fines_total[eid] - fines_out[eid],
                "fines_outstanding": fines_out[eid],
                "history": rows[eid],
            })

    warnings = [t for lvl, t in issues if lvl == "warning"]
    return {
        "meta": {
            "title": "FPL Team Battle",
            "league_id": config["league_id"],
            "league_name": league_name,
            "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fine_per_player": fine,
            "season_fine_per_player": season_fine,
            "settled_up_to_gw": settled,
            "team_size": TEAM_SIZE,
        },
        "status": {
            "ok": not warnings,
            "messages": [{"level": lvl, "text": t} for lvl, t in issues],
        },
        "gameweek": gameweek,
        "teams": teams,
        "standings": standings,
        "results": results,
        "managers": managers,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def without_timestamp(d):
    d = copy.deepcopy(d)
    d.get("meta", {}).pop("last_updated", None)
    return d


def og_description(data) -> str:
    s, t = data["standings"], data["teams"]
    a, b = t["A"]["name"], t["B"]["name"]
    if not s["played"]:
        desc = f"{a} v {b}, every gameweek in {data['meta']['league_name']}."
    else:
        desc = f"Overall: {a} {s['A']['won']}–{s['B']['won']} {b}"
        if s["ties"]:
            desc += f" ({s['ties']} tied)"
        desc += f" in gameweeks won ({gw_span([s['first_gw'], s['last_gw']])})."
    live = next((r for r in data["results"] if r["status"] == "live"), None)
    last = next((r for r in reversed(data["results"]) if r["status"] != "live"), None)
    if live:
        desc += (f" GW{live['gw']} live: {a} {live['scores']['A']}–"
                 f"{live['scores']['B']} {b}.")
    elif last:
        hi, lo = max(last["scores"].values()), min(last["scores"].values())
        if last["winner"] == "tie":
            desc += f" GW{last['gw']} tied {hi}–{lo}."
        else:
            desc += f" GW{last['gw']}: {t[last['winner']]['name']} won {hi}–{lo}."
    if data["gameweek"]["rollover_from"] and not live:
        desc += f" {money(data['gameweek']['next_stake'])} rollover in play."
    season = s.get("season")
    if season and s["played"]:
        if season["leader"] == "tie":
            desc += " Season totals level."
        else:
            verb = "won" if season["final"] else "lead"
            desc += (f" Season total: {t[season['leader']]['name']} {verb} by "
                     f"{season['margin']} pts.")
    return desc


def site_url(config, index_text: str) -> str:
    if config.get("site_url"):
        return config["site_url"].rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        host = f"{owner.lower()}.github.io"
        return f"https://{host}/" if name.lower() == host else f"https://{host}/{name}/"
    m = re.search(r'<meta property="og:url" content="([^"]+)"', index_text)
    return m.group(1) if m else ""


OG_BLOCK = re.compile(r"(<!-- og:start -->\n)(.*?)(\s*<!-- og:end -->)", re.S)


def update_og_tags(data, config) -> bool:
    if not INDEX_FILE.exists():
        return False
    text = INDEX_FILE.read_text(encoding="utf-8")
    url = site_url(config, text)
    desc = html.escape(og_description(data))
    image = f"{url}og-image.png" if url else "og-image.png"
    tags = [
        f'<meta name="description" content="{desc}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="FPL Team Battle">',
        '<meta property="og:title" content="FPL Team Battle">',
        f'<meta property="og:description" content="{desc}">',
    ]
    if url:
        tags.append(f'<meta property="og:url" content="{url}">')
    tags += [
        f'<meta property="og:image" content="{image}">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        '<meta property="og:image:alt" content="FPL Team Battle">',
        '<meta name="twitter:card" content="summary_large_image">',
        '<meta name="twitter:title" content="FPL Team Battle">',
        f'<meta name="twitter:description" content="{desc}">',
    ]
    block = "\n".join("  " + t for t in tags)
    new_text, n = OG_BLOCK.subn(lambda m: m.group(1) + block + m.group(3), text, count=1)
    if n == 0 or new_text == text:
        return False
    INDEX_FILE.write_text(new_text, encoding="utf-8")
    return True


def summarise(data) -> str:
    t, s, g = data["teams"], data["standings"], data["gameweek"]
    lines = [f"### {data['meta']['league_name']} – FPL Team Battle", ""]
    if s["played"]:
        lines.append(
            f"**Overall ({gw_span([s['first_gw'], s['last_gw']])})**: {t['A']['name']} "
            f"{s['A']['won']} – {s['B']['won']} {t['B']['name']}, {s['ties']} tied. "
            f"Fines: {t['A']['name']} {money(s['A']['fines_total'])}, "
            f"{t['B']['name']} {money(s['B']['fines_total'])}."
        )
        se = s["season"]
        lines.append(
            f"**Season total (to GW{se['through_gw']})**: {t['A']['name']} "
            f"{se['totals']['A']} – {se['totals']['B']} {t['B']['name']}"
        )
    hero = next((r for r in data["results"] if r["gw"] == g["hero_gw"]), None)
    if hero:
        lines.append(
            f"**GW{hero['gw']} ({hero['status']})**: {t['A']['name']} {hero['scores']['A']} "
            f"– {hero['scores']['B']} {t['B']['name']}"
        )
    for m in data["status"]["messages"]:
        lines.append(f"- {m['level'].upper()}: {m['text']}")
    lines.append("")
    lines.append("| GW | " + t["A"]["name"] + " | " + t["B"]["name"] + " | Winner | Fine | Note |")
    lines.append("|---|---|---|---|---|---|")
    for r in reversed(data["results"]):
        w = "Tie" if r["winner"] == "tie" else t[r["winner"]]["name"]
        lines.append(f"| {r['gw']}{'*' if r['status'] == 'live' else ''} | {r['scores']['A']} | "
                     f"{r['scores']['B']} | {w} | {money(r['fine']) if r['fine'] else '–'} | {r['note']} |")
    return "\n".join(lines)


def main() -> int:
    strict = "--strict" in sys.argv
    config = {**DEFAULT_CONFIG, **(load_json(CONFIG_FILE, {}) or {})}
    config["league_id"] = int(config["league_id"])
    config["settled_up_to_gw"] = max(0, int(config.get("settled_up_to_gw") or 0))
    for key in ("fine_per_player", "season_fine_per_player"):
        config[key] = float(config[key])
        if config[key].is_integer():
            config[key] = int(config[key])

    issues: list[tuple[str, str]] = []
    try:
        bootstrap = get_json("/bootstrap-static/")
        league_name, members = fetch_league(config["league_id"])
        events = bootstrap["events"]
        current = next((e for e in events if e.get("is_current")), None)
        live_gw = int(current["id"]) if current and not current.get("finished") else None
        histories = fetch_histories(list(members))
        provisional = fetch_provisional(live_gw, list(members)) if live_gw else {}
    except FetchError as exc:
        msg = f"FPL fetch failed, keeping the previous data.json. {exc}"
        print(f"::warning::{msg}")
        return 1 if strict else 0

    teams_cfg = load_json(TEAMS_FILE)
    if teams_cfg is None:
        teams_cfg = default_teams(members)
        TEAMS_FILE.write_text(json.dumps(teams_cfg, indent=2, ensure_ascii=False) + "\n",
                              encoding="utf-8")
        print("Created teams.json")

    data = build_data(config, teams_cfg, league_name, members, bootstrap,
                      histories, provisional, live_gw, issues)

    old = load_json(DATA_FILE)
    if old is not None and without_timestamp(old) == without_timestamp(data):
        print("No change in the data; data.json left as it was.")
        data = old
    else:
        DATA_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n",
                             encoding="utf-8")
        print("Wrote data.json")

    if update_og_tags(data, config):
        print("Updated Open Graph tags in index.html")

    summary = summarise(data)
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary + "\n")
    for m in data["status"]["messages"]:
        if m["level"] == "warning":
            print(f"::warning::{m['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
