# FPL Team Battle

A phone-first scoreboard for the weekly 7 v 7 team battle in the
**We Like Short Shorts** FPL classic league (ID 549694).

- **Teams view**: the current gameweek (Live/Provisional, Finished or Confirmed), the season
  total race, the weekly head-to-head record, and every gameweek newest first. Tap a gameweek
  to see each manager's points and the season totals after that week.
- **Players view**: all 14 managers with this GW's points, season total, hits, rank and fines.
  Tap a column to sort, or a manager to see their gameweek-by-gameweek points.
- **History view**: every manager's points for every gameweek, grouped by team with team-total
  rows. Switch between weekly points and running totals; tap a column to sort.

## Rules the site applies

- A team's gameweek score is the sum of its 7 managers' points **net of transfer hits**.
- The higher score wins. Every player on the losing team is fined **£5**.
- A tie rolls the fine over: nobody pays that week, and the next losers pay £10 each
  (£15 after two ties in a row, and so on).
- **Season total**: each team's points (net of hits) are added up across the whole season.
  The team with the lower total pays **£50 per player**. The site shows who would pay if the
  season ended now; the fine is only added to people's totals once the last gameweek finishes.
- Live gameweeks are scored from each manager's picks and live player points, counting
  captain, triple captain and bench boost but not auto-subs. They're labelled **Provisional**
  and don't count towards fines. Once FPL marks the gameweek finished, official points are used.

## Files you might edit

| File | What it's for |
|---|---|
| `teams.json` | Team names (`name`, and `short` for the table tag) and who's in each team. Managers are matched to the league by name (case-insensitive), falling back to `entry_id`. Anyone in the league who isn't listed goes into Team B. |
| `config.json` | `settled_up_to_gw`: set it to the last gameweek whose fines have been paid. The site then shows both total fines and what's outstanding since. Also `fine_per_player` (weekly, default 5), `season_fine_per_player` (season total, default 50) and `site_url` (leave blank; it's worked out automatically). |

Edit them on GitHub (pencil icon → Commit). The workflow runs on every push, so the site
updates within a couple of minutes.

If a Team A name doesn't match anyone in the league, or either team doesn't have exactly
7 managers, a warning appears on the site's status line and in the Actions run summary.

## How it updates

`.github/workflows/update.yml` runs every 30 minutes, on every push to `main`, and from
the **Run workflow** button. It:

1. runs `scripts/update_data.py` (standard-library Python, no installs), which reads the public
   FPL API and rebuilds `data.json`;
2. commits `data.json` only if the data changed (and the WhatsApp preview text in `index.html`);
3. publishes the site to GitHub Pages.

If any FPL request fails (for example while FPL shows "the game is being updated"), the
script keeps the previous `data.json` and the run ends with a warning instead of an error.

Run it locally with `python3 scripts/update_data.py`, then serve the folder
(`python3 -m http.server`) and open http://localhost:8000.

## One-time GitHub setup

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Actions → Update FPL data → Run workflow** to publish the first time.

The site will be at `https://<your-username>.github.io/<repo-name>/`.

GitHub pauses scheduled workflows in public repos after 60 days without activity (for
example over the summer). If that happens, re-enable it from the Actions tab.
