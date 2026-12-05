# FPL Team Battle

A phone-first scoreboard for the weekly 7 v 7 team battle in the
**We Like Short Shorts** FPL classic league (ID 549694).

Site: https://danielwinters5467-create.github.io/fpl-league-welikeshortshorts/

## What's on the site

The bar along the bottom has five sections:

- **Battle**: the current gameweek (Live/Provisional, Finished or Confirmed), the latest
  gameweek report, the season-total race, the weekly head-to-head record, and every
  gameweek newest first. Tap a gameweek for each manager's points or that week's report.
  While a gameweek is live, tap its card to see who's still to play (and playing now) for
  each team, with kick-off times and how many own and captain each player.
- **Tables**: the **Live table** (all 14 managers with this GW's points, season total, hits,
  rank and fines), **History** (every manager's points for every gameweek, weekly or as a
  running total) and **All-time** (average finish and average points over past seasons).
  Tap a column to sort, or a manager for more detail.
- **H2H**: the seven season-long individual match-ups. Whoever is behind at the end of the
  season does a shot of tequila.
- **Stats**: **Risk** (players one team is much more exposed to), **Captains**, **Transfers**
  and **Mavericks**.
- **Fines**: the fines tracker (who's paid, who owes). Under construction.

Every page shows when the data was last refreshed.

## Rules the site applies

- A team's gameweek score is the sum of its 7 managers' points **net of transfer hits**.
- The higher score wins. Every player on the losing team is fined **£5**.
- A tie rolls the fine over: nobody pays that week, and the next losers pay £10 each
  (£15 after two ties in a row, and so on).
- **Season total**: each team's points (net of hits) are added up across the season. The team
  with the lower total pays **£50 per player**, added to fines once the last gameweek finishes.
- **Head-to-heads**: seven fixed pairings (in `teams.json`). Season totals decide them; if a
  pair finish level, both drink.
- Live gameweeks are scored from each manager's picks and live player points, counting
  captain, triple captain, bench boost and FPL's automatic substitutions: once a starter's
  match is over and he hasn't played, the highest-priority bench player who has played comes
  in (goalkeeper for goalkeeper, keeping a valid formation), and the vice-captain takes the
  armband if the captain didn't play. They're labelled **Provisional** and don't count towards
  fines. Once FPL locks the gameweek (normally 9am the morning after), official points are used.

### Stats definitions

- **Captains**: points from the armband (captain ×2, triple captain ×3). Blanks = captain on
  2 points or fewer. Missed = points lost against the best captain choice in their own team.
- **Transfers**: the hits table (number of −4s taken, their cost, and the return: what the
  players brought in scored minus the players sold that week, after the hit), plus the
  **worst and best transfers of the season**, in two views: **1 week** (the gameweek the
  transfer was made) and **3 weeks** (that gameweek and the next two). Each is points of the
  player bought minus the player sold over those weeks, less a share of any hit that week. Only
  transfers where both players played at least a minute in every week compared count, so forced
  moves (injured or suspended players sold) don't. Free Hit weeks and goalkeeper swaps where the
  new keeper was benched aren't counted either.
- **Mavericks**: points from starters owned by under 10% of all FPL managers that gameweek
  (captain multiplier counts).
- **Risk & opportunity**: each starter counts 1, captain 2, triple captain 3; a player is
  flagged when one team's exposure is 3 or more higher. Before the deadline it uses everyone's
  most recent teams; once the deadline passes, the real teams.

### All-time

Two views: the **last 5** and **last 10** completed seasons (`alltime_windows` in `config.json`).
Each season, the members who played FPL that season are ranked by total points. Average finish
and average points only use the seasons each person played, so missing seasons don't count
against anyone; in seasons where fewer of you played, positions are scaled to a full-size table.
FPL doesn't keep old league tables or former members, so positions are among the current members.

## Gameweek reports

**15 minutes after the refresh that first sees FPL lock the gameweek** (normally just after 9am the morning after the last match; never before 09:15, so no notifications at night), the workflow writes a report with Claude:
the result and fines, star and flop, captaincy, transfer verdicts, the tequila match-ups and
the season race. It's published at `reports/gwN.html`. If FPL hasn't locked the gameweek by 09:15, a **draft** is written from the site's own provisional scores (auto-subs included) and labelled *Draft – pending final confirmation of results from FPL*; when FPL locks it, the draft becomes final as-is if the scores match (no second Claude call), or is rewritten if they don't. Once the site has updated, the workflow posts the report in
the repo's **"Gameweek reports"** issue and tags the repo owner, which sends a notification
through the GitHub app and/or email. The post has a one-tap **Send to WhatsApp** link and a link
to the report. There's no share button on the site itself. Any past gameweeks without a report
are written too (once, without notifications).

- One report per gameweek, one Claude call each, with a capped length. To rewrite the latest
  one: **Actions → Update FPL data → Run workflow**, tick *Rewrite the latest gameweek report*.
- If the Claude call fails (no key, no credit, an API error), a free template version is used
  instead and the notification says so.

### Secrets (Settings → Secrets and variables → Actions)

| Name | What |
|---|---|
| `ANTHROPIC_API_KEY` | An API key from platform.claude.com. Use prepaid credit with auto-reload off to cap the spend. |
| `NTFY_TOPIC` | Optional. If set, the report notification is also pushed to this ntfy topic. |

## Refresh schedule

- **During a gameweek** (from the deadline until FPL locks the points): about every 30 minutes.
- **Every night** just after midnight UK time.
- **The gameweek report** 15 minutes after FPL locks the gameweek (normally ~9am the morning
  after the last match; checked every 10 minutes from 08:45), and never before 09:15.
- **On every push** and from the **Run workflow** button.

GitHub's scheduler often runs late or skips runs, so the workflow doesn't rely on it when it
matters: during a gameweek, and in the 24 hours before a deadline or report, each run waits
until the next refresh is due and then starts the next run itself (the `chain` job). The
30-minute schedule stays as a backup that restarts the chain if it ever stops. Only one chain
waits at a time.

If any FPL request fails (for example while FPL shows "the game is being updated" after a
deadline), the run keeps the existing data and ends with a warning instead of an error.

## Files you might edit

| File | What it's for |
|---|---|
| `teams.json` | Team names (`name`, and `short` for the tags), who's in each team, optional `display_name`s, and the `h2h` pairings with the `tie_rule`. Managers are matched by name (case-insensitive), falling back to `entry_id`. Anyone in the league who isn't listed goes into Team B. |
| `config.json` | `settled_up_to_gw` (fines up to that gameweek count as paid), `fine_per_player` (5), `season_fine_per_player` (50), `reports_from_gw` (first gameweek to write reports for), `alltime_windows` (the All-time periods, default `[5, 10]`) and `site_url` (leave blank). |

Edit them on GitHub (pencil icon → Commit). The workflow runs on every push, so the site
updates within a couple of minutes.

## How it fits together

- `scripts/update_data.py` builds `data.json` (everything the home page needs).
- `scripts/gw_cache.py` saves each locked gameweek's details once in `cache/gwN.json`
  (teams, captains, transfers, player points and ownership), so they're never fetched again.
- `scripts/stats.py` builds `stats.json` for the Stats tab from the cache.
- `scripts/report.py` writes the gameweek reports; `scripts/notify.py` sends the notification.
- `scripts/schedule_check.py` decides whether a scheduled run has anything to do.
- `scripts/fpl.py` talks to the public FPL API.

Run it locally with `NO_REPORT=1 python3 scripts/update_data.py` (skips writing reports),
then serve the folder (`python3 -m http.server`) and open http://localhost:8000.

GitHub pauses scheduled workflows in public repos after 60 days without activity (for
example over the summer). If that happens, re-enable it from the Actions tab.
