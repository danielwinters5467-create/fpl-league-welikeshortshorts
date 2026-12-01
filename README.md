# FPL Team Battle

A phone-first scoreboard for the weekly 7 v 7 team battle in the
**We Like Short Shorts** FPL classic league (ID 549694).

Site: https://danielwinters5467-create.github.io/fpl-league-welikeshortshorts/

## What's on the site

The bar along the bottom has five sections:

- **Battle**: the current gameweek (Live/Provisional, Finished or Confirmed), the latest
  gameweek report, the season-total race, the weekly head-to-head record, and every
  gameweek newest first. Tap a gameweek for each manager's points or that week's report.
- **Tables**: the **Live table** (all 14 managers with this GW's points, season total, hits,
  rank and fines), **History** (every manager's points for every gameweek, weekly or as a
  running total) and **All-time** (average finish and average points over past seasons).
  Tap a column to sort, or a manager for more detail.
- **H2H**: the seven season-long individual match-ups. Whoever is behind at the end of the
  season does a shot of tequila.
- **Stats**: **Risk** (players one team is much more exposed to), **Captains**, **Hits**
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
  captain, triple captain and bench boost but not auto-subs. They're labelled **Provisional**
  and don't count towards fines. Once FPL finishes the gameweek, official points are used.

### Stats definitions

- **Captains**: points from the armband (captain ×2, triple captain ×3). Blanks = captain on
  2 points or fewer. Missed = points lost against the best captain choice in their own team.
- **Hits**: number of −4s taken, their cost, and the return: what the players brought in
  scored minus the players sold, after the hit.
- **Mavericks**: points from starters owned by under 10% of all FPL managers that gameweek
  (captain multiplier counts).
- **Risk & opportunity**: each starter counts 1, captain 2, triple captain 3; a player is
  flagged when one team's exposure is 3 or more higher. Before the deadline it uses everyone's
  most recent teams; once the deadline passes, the real teams.

### All-time

Each completed season, the members who played FPL that season are ranked by total points.
Average finish and average points only use the seasons each person played, so joining later
doesn't count against anyone. FPL doesn't keep old league tables or former members, so positions
are among the current members. Seasons count from `alltime_from_season` in `config.json` (for
example `"2019/20"`), or from when FPL says this league was created if that's blank.

## Gameweek reports

At **09:15 UK time the day after a gameweek's last match** (or as soon as FPL locks the points,
if that's later; FPL normally locks them at 09:00), the workflow writes a report with Claude:
the result and fines, star and flop, captaincy, transfer verdicts, the tequila match-ups and
the season race. It's published at `reports/gwN.html`. Once the site has updated, the workflow posts the report in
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
- **The gameweek report** at 09:15 UK the day after the last match.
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
| `config.json` | `settled_up_to_gw` (fines up to that gameweek count as paid), `fine_per_player` (5), `season_fine_per_player` (50), `reports_from_gw` (first gameweek to write reports for), `alltime_from_season` (first season for the All-time tab) and `site_url` (leave blank). |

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
