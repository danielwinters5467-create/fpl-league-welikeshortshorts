"""Stats for the site's Stats tab (stats.json), built from the cached gameweeks.

- captains: points from each manager's armband, blanks and points missed
- hits: transfer hits taken and whether they paid off
- mavericks: points from starters owned by under 10% of all FPL managers
- risk: players one team is much more exposed to than the other
"""

from __future__ import annotations

from collections import defaultdict

from fpl import pick_multiplier

MAVERICK_OWNERSHIP = 0.10   # under 10% of all FPL managers that gameweek
RISK_THRESHOLD = 3          # flag a net exposure difference of 3 or more
TRANSFER_WINDOW = 3         # judge a transfer while the player was kept, up to 3 gameweeks
CAPTAIN_BLANK = 2           # a captain on 2 points or fewer has blanked


def players(bootstrap):
    clubs = {int(t["id"]): t["short_name"] for t in bootstrap["teams"]}
    return {
        int(e["id"]): {"name": e["web_name"], "club": clubs.get(int(e["team"]), ""),
                       "club_id": int(e["team"]), "pos": int(e["element_type"])}
        for e in bootstrap["elements"]
    }


def _pts(cache, el) -> int:
    return int(cache["elements"].get(str(el), {}).get("pts", 0))


def effective_captain(team):
    """The pick that actually got the armband multiplier (the vice-captain if
    the captain didn't play). None if neither played."""
    best = max(team["picks"], key=lambda p: p[2])
    return best if best[2] >= 2 else None


def captain_week(team, cache):
    cap = effective_captain(team)
    mult = 3 if team.get("chip") == "3xc" else 2
    scorers = [p for p in team["picks"] if p[2] > 0]
    best_option = max((_pts(cache, p[0]) for p in scorers), default=0) * mult
    if cap is None:
        return {"el": None, "base": 0, "mult": mult, "total": 0, "missed": best_option}
    base = _pts(cache, cap[0])
    return {"el": cap[0], "base": base, "mult": cap[2], "total": base * cap[2],
            "missed": max(0, best_option - base * cap[2])}


def maverick_week(team, cache):
    """[(element, points incl. multiplier, ownership %)] for under-owned starters."""
    rc = cache.get("ranked_count") or 0
    out = []
    if not rc:
        return out
    for p in team["picks"]:
        if p[2] <= 0:
            continue
        row = cache["elements"].get(str(p[0]), {})
        sel = row.get("sel")
        if sel and sel / rc < MAVERICK_OWNERSHIP:
            out.append((p[0], int(row.get("pts", 0)) * p[2], round(100 * sel / rc, 1)))
    return out


def transfer_week(team, cache):
    """[(in, in_pts, out, out_pts)] for the week's transfers."""
    return [(i, _pts(cache, i), o, _pts(cache, o)) for i, o in team.get("transfers", [])]


def build_stats(data, finals, bootstrap, fixtures, risk_ctx, captain_ctx=None):
    pl = players(bootstrap)
    name = lambda el: pl.get(el, {}).get("name", f"#{el}")
    gws = sorted(finals)
    managers = data["managers"]

    captains, hits, mavericks = [], [], []
    for m in managers:
        sid = str(m["id"])
        weeks = [(g, finals[g]["managers"].get(sid)) for g in gws]
        weeks = [(g, t) for g, t in weeks if t]

        # Captains
        caps = [(g, captain_week(t, finals[g])) for g, t in weeks]
        total = sum(c["total"] for _, c in caps)
        best = max(caps, key=lambda gc: gc[1]["total"], default=None)
        captains.append({
            "id": m["id"], "name": m["name"], "team": m["team"],
            "total": total,
            "avg": round(total / len(caps), 1) if caps else 0,
            "blanks": sum(1 for _, c in caps if c["base"] <= CAPTAIN_BLANK),
            "missed": sum(c["missed"] for _, c in caps),
            "best": ({"gw": best[0], "player": name(best[1]["el"]), "pts": best[1]["total"]}
                     if best and best[1]["el"] else None),
            "weeks": [{"gw": g, "player": name(c["el"]) if c["el"] else "–", "pts": c["total"],
                       "mult": c["mult"], "missed": c["missed"]} for g, c in caps],
        })

        # Hits
        rows = {r["gw"]: r for r in m["history"]}
        hit_weeks = []
        for g, t in weeks:
            cost = t.get("hits", 0)
            if cost > 0:
                moves = transfer_week(t, finals[g])
                gain = sum(ip - op for _, ip, _, op in moves)
                hit_weeks.append({"gw": g, "cost": cost, "gain": gain, "return": gain - cost,
                                  "moves": [f"{name(i)} ({ip}) for {name(o)} ({op})"
                                            for i, ip, o, op in moves]})
        hit_points = sum(r.get("hits", 0) for r in m["history"])
        worst = min(hit_weeks, key=lambda h: h["return"], default=None)
        hits.append({
            "id": m["id"], "name": m["name"], "team": m["team"],
            "hits": hit_points // 4,
            "hit_points": hit_points,
            "transfers": sum(r.get("transfers", 0) for r in rows.values()),
            "hit_return": sum(h["return"] for h in hit_weeks),
            "worst": ({"gw": worst["gw"], "return": worst["return"], "moves": worst["moves"]}
                      if worst else None),
            "weeks": hit_weeks,
        })

        # Mavericks
        picks = []
        for g, t in weeks:
            for el, p, own in maverick_week(t, finals[g]):
                picks.append({"gw": g, "player": name(el), "pts": p, "own": own})
        top = max(picks, key=lambda x: x["pts"], default=None)
        mavericks.append({
            "id": m["id"], "name": m["name"], "team": m["team"],
            "points": sum(x["pts"] for x in picks),
            "picks": len(picks),
            "best": top,
        })

    return {
        "gws": gws,
        "rules": {"maverick_ownership_pct": int(MAVERICK_OWNERSHIP * 100),
                  "captain_blank": CAPTAIN_BLANK, "risk_threshold": RISK_THRESHOLD},
        "captains": captains,
        "hits": hits,
        "mavericks": mavericks,
        "risk": build_risk(data, pl, fixtures, risk_ctx),
        "transfers": build_transfer_verdicts(data, finals, pl),
        "gw_captains": build_gw_captains(data, pl, fixtures, captain_ctx),
    }


def _fixtures_for(pl, fixtures, gw):
    """{club_id: [{opp, home, kickoff}]} for one gameweek."""
    club_name = {info["club_id"]: info["club"] for info in pl.values()}
    by_club = defaultdict(list)
    for f in fixtures:
        if f["event"] == gw:
            by_club[f["h"]].append({"opp": club_name.get(f["a"], "?"), "home": True, "kickoff": f["kickoff"]})
            by_club[f["a"]].append({"opp": club_name.get(f["h"], "?"), "home": False, "kickoff": f["kickoff"]})
    return by_club


def build_gw_captains(data, pl, fixtures, ctx):
    """Every manager's captain choice for the current gameweek (or the last
    one, before the next deadline), with the captain's points so far."""
    if not ctx:
        return None
    pts = lambda el: int(ctx["pts"].get(el, 0))
    name = lambda el: pl.get(el, {}).get("name", f"#{el}")
    by_club = _fixtures_for(pl, fixtures, ctx["gw"])
    names = {m["id"]: m["name"] for m in data["managers"]}
    rows, players, totals = [], {}, {"A": 0, "B": 0}
    for key in ("A", "B"):
        for eid in data["teams"][key]["manager_ids"]:
            team = ctx["teams"].get(str(eid))
            if not team:
                continue
            cap = next((p for p in team["picks"] if p[3]), None)
            if not cap:
                continue
            vice = next((p for p in team["picks"] if p[4]), None)
            mult = 3 if team.get("chip") == "3xc" else 2
            row = {"id": eid, "name": names.get(eid, "?"), "team": key,
                   "captain": name(cap[0]), "vice": name(vice[0]) if vice else None,
                   "triple": mult == 3, "pts": pts(cap[0]), "total": pts(cap[0]) * mult, "note": None}
            if ctx["status"] == "final":
                eff = effective_captain(team)
                if eff is None:
                    row.update(total=0, note="Captain and vice both missed out")
                elif eff[0] != cap[0]:
                    row.update(total=pts(eff[0]) * eff[2],
                               note=f"Captain didn't play; {name(eff[0])} took the armband")
            else:  # live: the armband moves to the vice once the captain has missed out
                lu = ctx.get("lineups", {}).get(str(eid))
                if lu and lu["captain"] != cap[0]:
                    if lu["captain"] is None:
                        row.update(total=0, note="Captain and vice both missed out")
                    else:
                        row.update(total=pts(lu["captain"]) * mult,
                                   note=f"Captain didn't play; {name(lu['captain'])} took the armband")
            rows.append(row)
            totals[key] += row["total"]
            info = pl.get(cap[0], {"club": "", "club_id": 0})
            pr = players.setdefault(cap[0], {
                "name": name(cap[0]), "club": info["club"], "pts": pts(cap[0]), "A": 0, "B": 0,
                "fixtures": [{"opp": f["opp"], "home": f["home"]}
                             for f in sorted(by_club.get(info["club_id"], []), key=lambda f: f["kickoff"] or "")]})
            pr[key] += 1
    return {
        "gw": ctx["gw"], "status": ctx["status"], "next_deadline": ctx.get("next_deadline"),
        "rows": rows, "totals": totals,
        "players": sorted(players.values(), key=lambda x: (-(x["A"] + x["B"]), x["name"])),
    }


def build_risk(data, pl, fixtures, ctx):
    """Exposure per team: each starter counts 1, captain 2, triple captain 3
    (bench boost counts the bench). Flags a net difference of 3 or more."""
    if not ctx:
        return None
    gw, basis, teams = ctx["gw"], ctx["basis"], ctx["teams"]
    names = {m["id"]: m["name"] for m in data["managers"]}
    exposure = {"A": defaultdict(int), "B": defaultdict(int)}
    owners = {"A": defaultdict(list), "B": defaultdict(list)}
    for key in ("A", "B"):
        for eid in data["teams"][key]["manager_ids"]:
            team = teams.get(str(eid))
            if not team:
                continue
            for p in team["picks"]:
                if basis == "confirmed":
                    mult = pick_multiplier(p, team.get("chip"))
                else:  # projected from last week's team: no chips known
                    mult = (1 if p[1] <= 11 else 0) * (2 if p[3] else 1)
                if mult > 0:
                    exposure[key][p[0]] += mult
                    owners[key][p[0]].append([names.get(eid, "?"), mult])

    by_club = defaultdict(list)
    for f in fixtures:
        if f["event"] == gw:
            by_club[f["h"]].append({"opp": f["a"], "home": True, "kickoff": f["kickoff"]})
            by_club[f["a"]].append({"opp": f["h"], "home": False, "kickoff": f["kickoff"]})
    club_name = {}
    for info in pl.values():
        club_name[info["club_id"]] = info["club"]

    flagged = []
    for el in set(exposure["A"]) | set(exposure["B"]):
        a, b = exposure["A"].get(el, 0), exposure["B"].get(el, 0)
        if abs(a - b) >= RISK_THRESHOLD:
            info = pl.get(el, {"name": f"#{el}", "club": "", "club_id": 0})
            flagged.append({
                "el": el, "name": info["name"], "club": info["club"],
                "fixtures": [{"opp": club_name.get(x["opp"], "?"), "home": x["home"],
                              "kickoff": x["kickoff"]}
                             for x in sorted(by_club.get(info["club_id"], []),
                                             key=lambda x: x["kickoff"] or "")],
                "A": a, "B": b, "net": a - b,
                "owners": {"A": owners["A"].get(el, []), "B": owners["B"].get(el, [])},
            })
    flagged.sort(key=lambda x: (-abs(x["net"]), x["name"]))
    return {"gw": gw, "basis": basis, "deadline": ctx.get("deadline"),
            "threshold": RISK_THRESHOLD, "players": flagged}


def build_to_play(data, pl, fixtures, gw, teams, lineups, live_pts):
    """Who is still to play in the live gameweek, for each team.

    Uses the effective line-ups (auto-subs and armband applied). A player is
    "playing" while one of his matches is in progress, "to_play" while he has
    a match still to kick off, and drops off once all his matches are over.
    """
    club_name = {info["club_id"]: info["club"] for info in pl.values()}
    by_club = defaultdict(list)
    for f in fixtures:
        if f["event"] == gw:
            by_club[f["h"]].append((f, f["a"], True))
            by_club[f["a"]].append((f, f["h"], False))
    names = {m["id"]: m["name"] for m in data["managers"]}
    out = {}
    for key in ("A", "B"):
        players_ = {}
        for eid in data["teams"][key]["manager_ids"]:
            team, lu = teams.get(str(eid)), lineups.get(str(eid))
            if not team or not lu:
                continue
            for el, mult in lu["mult"].items():
                if mult <= 0:
                    continue
                info = pl.get(el, {"name": f"#{el}", "club": "", "club_id": 0})
                games = by_club.get(info["club_id"], [])
                playing = [g for g in games if g[0]["started"] and not g[0]["over"]]
                upcoming = [g for g in games if not g[0]["started"]]
                if not playing and not upcoming:
                    continue
                row = players_.setdefault(el, {
                    "name": info["name"], "club": info["club"],
                    "state": "playing" if playing else "to_play",
                    "fixtures": [{"opp": club_name.get(opp, "?"), "home": home, "kickoff": f["kickoff"]}
                                 for f, opp, home in sorted(playing + upcoming, key=lambda g: g[0]["kickoff"] or "")],
                    "pts": int(live_pts.get(el, 0)), "owners": 0, "captains": 0, "picks": 0, "managers": []})
                row["owners"] += 1
                row["picks"] += mult
                row["captains"] += 1 if mult >= 2 else 0
                row["managers"].append([names.get(eid, "?"), mult])
        rows = sorted(players_.values(), key=lambda r: (r["state"] != "playing",
                                                         r["fixtures"][0]["kickoff"] or "", -r["picks"], r["name"]))
        out[key] = {
            "players": rows,
            "picks_left": sum(r["picks"] for r in rows if r["state"] == "to_play"),
            "picks_playing": sum(r["picks"] for r in rows if r["state"] == "playing"),
            "captains_left": sum(r["captains"] for r in rows),
        }
    return out



def build_transfer_verdicts(data, finals, pl):
    """Every transfer judged while the manager kept the player bought, up to
    3 gameweeks: what he scored minus the player sold over those same weeks,
    less a share of any hit taken that week. If the player was sold again
    sooner, only the weeks he was kept count. Free Hit weeks aren't counted
    (the team reverts), and goalkeeper swaps where the new keeper went straight
    on the bench are left out. A transfer is judged once it's settled: kept for
    3 finished gameweeks, or sold again."""
    name = lambda el: pl.get(el, {}).get("name", f"#{el}")
    is_gk = lambda el: pl.get(el, {}).get("pos") == 1
    pts = lambda el, g: int((finals[g].get("all_pts") or {}).get(str(el),
                            finals[g]["elements"].get(str(el), {}).get("pts", 0)))
    items, pending, skipped_gk = [], 0, 0
    for m in data["managers"]:
        sid = str(m["id"])
        for g in sorted(finals):
            team = finals[g]["managers"].get(sid)
            if not team or not team.get("transfers") or team.get("chip") == "freehit":
                continue
            hit = team.get("hits", 0) / len(team["transfers"])
            position = {p[0]: p[1] for p in team["picks"]}
            for el_in, el_out in team["transfers"]:
                if el_in not in position:
                    continue  # undone before the deadline (common on Wildcards)
                if is_gk(el_in) and is_gk(el_out) and position[el_in] > 11:
                    skipped_gk += 1
                    continue
                weeks, settled = [], False
                for w in range(g, g + TRANSFER_WINDOW):
                    if w not in finals:
                        break                       # still being played out
                    tw = finals[w]["managers"].get(sid)
                    if tw and tw.get("chip") == "freehit":
                        continue                    # Free Hit week: doesn't count
                    if not tw or el_in not in {p[0] for p in tw["picks"]}:
                        settled = True              # sold again: only kept weeks count
                        break
                    weeks.append(w)
                else:
                    settled = True                  # kept for the full window
                if not settled or not weeks:
                    pending += 1
                    continue
                p_in = sum(pts(el_in, w) for w in weeks)
                p_out = sum(pts(el_out, w) for w in weeks)
                items.append({
                    "gw": g, "id": m["id"], "name": m["name"], "team": m["team"],
                    "in": name(el_in), "out": name(el_out), "in_pts": p_in, "out_pts": p_out,
                    "weeks": len(weeks), "hit": round(hit, 1), "gain": round(p_in - p_out - hit),
                    "wildcard": team.get("chip") == "wildcard",
                })
    worst = sorted(items, key=lambda x: (x["gain"], x["gw"]))[:10]
    best = sorted(items, key=lambda x: (-x["gain"], x["gw"]))[:10]
    return {"window": TRANSFER_WINDOW, "judged": len(items), "pending": pending,
            "skipped_gk": skipped_gk, "worst": worst, "best": best}
