"""Gameweek reports: facts -> write-up (Claude, or a free template) -> page + notification.

A report is written once per gameweek, 15 minutes after the refresh that first
sees FPL's lock (normally just after 09:00 UK the morning after the last match),
and never before 09:15 UK that morning, so nobody gets a notification at night.

If FPL hasn't locked the gameweek by 09:15, a draft is written from our own
provisional scores (auto-subs included), labelled "Draft – pending final
confirmation of results from FPL". When FPL locks it, the draft becomes final
without another Claude call if the scores match, or is rewritten if they don't.
It is saved as reports/gwN.json and reports/gwN.html (its own link, with a
WhatsApp preview), and a phone notification is sent through ntfy with a
one-tap "send to WhatsApp" link.

Cost control: at most one Claude call per run, one report per gameweek, and a
hard cap on output length. If the call fails for any reason (no key, no credit,
API error) the free template version is used instead.
"""

from __future__ import annotations

import html
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fpl import FetchError
from stats import captain_week, maverick_week, players, transfer_week

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "reports"
UK = ZoneInfo("Europe/London")

MODEL = "claude-opus-5-5"
MAX_TOKENS = 8000          # hard cap on each report's output (incl. thinking)
REPORT_TIME = (9, 15)      # earliest: 09:15 UK on the day after the last match
AFTER_LOCK = timedelta(minutes=15)
DRAFT_LABEL = "Draft – pending final confirmation of results from FPL"
CHIPS = {"bboost": "Bench Boost", "3xc": "Triple Captain", "freehit": "Free Hit",
         "wildcard": "Wildcard", "manager": "Assistant Manager"}


class ReportError(Exception):
    """The AI write-up couldn't be produced; the template is used instead."""


# --------------------------------------------------------------------------
# When
# --------------------------------------------------------------------------

def due_at(cache):
    """When the report is due (UTC): 15 minutes after the lock was first seen,
    but not before 09:15 UK on the day after the gameweek's last kick-off."""
    times = []
    lk = cache.get("last_kickoff")
    if lk:
        day = datetime.fromisoformat(lk.replace("Z", "+00:00")).astimezone(UK).date() + timedelta(days=1)
        times.append(datetime(day.year, day.month, day.day, *REPORT_TIME, tzinfo=UK).astimezone(timezone.utc))
    if cache.get("locked_at"):
        times.append(datetime.fromisoformat(cache["locked_at"].replace("Z", "+00:00")) + AFTER_LOCK)
    return max(times) if times else datetime.now(timezone.utc)


def path(gw: int, ext: str) -> Path:
    return REPORTS_DIR / f"gw{gw}.{ext}"


def load(gw: int):
    return json.loads(path(gw, "json").read_text(encoding="utf-8"))


def index():
    """[{gw, headline, teaser, source}] newest first, for data.json."""
    out = []
    if REPORTS_DIR.exists():
        for p in REPORTS_DIR.glob("gw*.json"):
            r = json.loads(p.read_text(encoding="utf-8"))
            first = (r.get("sections") or [{}])[0].get("text", "")
            out.append({"gw": r["gw"], "headline": r["headline"], "source": r.get("source"),
                        "status": r.get("status", "final"),
                        "teaser": first[:240].rsplit(" ", 1)[0] + ("…" if len(first) > 240 else "")})
    return sorted(out, key=lambda r: -r["gw"])


# --------------------------------------------------------------------------
# Facts
# --------------------------------------------------------------------------

def basis(data, gw):
    """The numbers a report was written from, to tell if a draft is still right."""
    r = next(x for x in data["results"] if x["gw"] == gw)
    return {"scores": r["scores"],
            "nets": {str(m["id"]): next((h["net"] for h in m["history"] if h["gw"] == gw), 0)
                     for m in data["managers"]}}


def build_facts(data, finals, bootstrap, gw, cache=None):
    pl = players(bootstrap)
    nm = lambda el: pl.get(el, {}).get("name", f"#{el}") if el else None
    cache = cache or finals[gw]
    teams = data["teams"]
    tname = {k: teams[k]["name"] for k in ("A", "B")}
    r = next(x for x in data["results"] if x["gw"] == gw)
    ev = next((e for e in bootstrap["events"] if int(e["id"]) == gw), {})

    rows = []
    season_to_date = {}
    for m in data["managers"]:
        h = next((x for x in m["history"] if x["gw"] == gw), None)
        season_to_date[m["id"]] = sum(x["net"] for x in m["history"] if x["gw"] <= gw)
        if not h:
            continue
        row = {"name": m["name"], "team": tname[m["team"]], "points": h["points"],
               "hit": h["hits"], "net": h["net"]}
        t = cache["managers"].get(str(m["id"]))
        if t:
            c = captain_week(t, cache)
            row["captain"] = {
                "player": nm(c["el"]) or "nobody (captain and vice both missed out)",
                "points_with_multiplier": c["total"], "base_points": c["base"],
                "multiplier": c["mult"], "blanked": c["base"] <= 2,
                "points_missed_vs_best_captain_option": c["missed"],
            }
            row["bench_points"] = t.get("bench", 0)
            if t.get("chip"):
                row["chip"] = CHIPS.get(t["chip"], t["chip"])
            moves = transfer_week(t, cache)
            if moves:
                row["transfers"] = [{"in": nm(i), "in_points": ip, "out": nm(o), "out_points": op}
                                    for i, ip, o, op in moves]
                row["transfer_gain_after_hit"] = sum(ip - op for _, ip, _, op in moves) - h["hits"]
            mav = maverick_week(t, cache)
            if mav:
                row["maverick_picks_under_10pct_owned"] = [
                    {"player": nm(el), "points": p, "owned_pct": own} for el, p, own in mav]
        rows.append(row)
    rows.sort(key=lambda x: -x["net"])
    for i, row in enumerate(rows, 1):
        row["rank_this_gw"] = i

    by_id = {m["id"]: m for m in data["managers"]}
    pairs = []
    for p in (data.get("h2h") or {}).get("pairs", []):
        a, b = by_id.get(p["a"]), by_id.get(p["b"])
        if not a or not b:
            continue
        ga = next((x["net"] for x in a["history"] if x["gw"] == gw), 0)
        gb = next((x["net"] for x in b["history"] if x["gw"] == gw), 0)
        sa, sb = season_to_date[a["id"]], season_to_date[b["id"]]
        drinking = ([a["name"], b["name"]] if sa == sb else [b["name"] if sa > sb else a["name"]])
        pairs.append({"pair": f"{a['name']} v {b['name']}", "this_gw": {a["name"]: ga, b["name"]: gb},
                      "season_so_far": {a["name"]: sa, b["name"]: sb},
                      "currently_doing_the_tequila": drinking})

    size = {k: len(teams[k]["manager_ids"]) for k in ("A", "B")}
    final_upto = [x for x in data["results"]
                  if x["gw"] <= gw and (x["status"] != "live" or x["gw"] == gw)]
    return {
        "league": data["meta"]["league_name"],
        "gameweek": gw,
        "results_status": ("provisional: FPL hasn't confirmed this gameweek yet (bonus and "
                           "automatic substitutions applied by us)" if r["status"] == "live"
                           else "final, confirmed by FPL"),
        "fpl_average_score_this_gw": ev.get("average_entry_score"),
        "teams": {tname[k]: {"score": r["scores"][k],
                             "managers": [by_id[i]["name"] for i in teams[k]["manager_ids"]]}
                  for k in ("A", "B")},
        "result": {
            "winner": "tie" if r["winner"] == "tie" else tname[r["winner"]],
            "margin": r["margin"],
            "losing_team": tname[r["loser"]] if r["loser"] else None,
            "fine_per_losing_player": r["fine"],
            "total_fines_this_gw": r["fine"] * size[r["loser"]] if r["loser"] else 0,
            "note": r["note"] or None,
        },
        "weekly_record_so_far": {
            tname["A"]: sum(1 for x in final_upto if x["winner"] == "A"),
            tname["B"]: sum(1 for x in final_upto if x["winner"] == "B"),
            "ties": sum(1 for x in final_upto if x["winner"] == "tie"),
        },
        "season_totals_so_far": {tname[k]: r["cumulative"][k] for k in ("A", "B")},
        "season_fine_per_player_for_lower_total": data["meta"].get("season_fine_per_player"),
        "managers_best_to_worst": rows,
        "tequila_head_to_heads": pairs,
    }


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "whatsapp": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "text": {"type": "string"}},
                "required": ["title", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["headline", "whatsapp", "sections"],
    "additionalProperties": False,
}


def system_prompt(facts):
    teams = list(facts["teams"])
    return f"""You write the weekly gameweek report for 14 friends in a Fantasy Premier League \
mini-league called "{facts['league']}". They're split into two teams of seven, {teams[0]} and \
{teams[1]}, who battle every gameweek: the team with the higher combined score (points net of \
transfer hits) wins, and every player on the losing team pays a fine (a tie rolls the fine over to \
the next week). There's also a season-long race on total points, where the lower team pays \
£{facts['season_fine_per_player_for_lower_total']} a head at the end, and seven season-long \
individual head-to-heads where whoever is behind at the end does a shot of tequila.

Tone: cheeky British pundit banter. Roast bad FPL decisions (captain blanks, hits that backfired, \
big points left on the bench, transfers that went the wrong way) and give credit for good ones. \
Keep it good-natured: only joke about FPL decisions and results, never about anyone's appearance, \
job, relationships or anything personal. Mild language only.

If results_status says the results are provisional, write the report as normal but don't describe the result as confirmed or official; a draft label is added automatically.

Accuracy matters more than jokes. Use only the facts provided: don't invent scores, players, \
matches, events or history, and use people's names exactly as given. Points are net of transfer \
hits unless a fact says otherwise.

Return:
- headline: one punchy line under 90 characters.
- whatsapp: the message to post in the group chat, under 900 characters, using WhatsApp formatting \
(*bold*, _italics_) and a few emojis at most. Cover the result and who pays, the star and the flop, \
and one standout captain or transfer moment. Don't include a link; one is added automatically.
- sections: 4 to 6 sections for the full report page, each with a short title and one to three \
short paragraphs of plain text (no markdown; separate paragraphs with a blank line). Cover the \
result and fines, star man and wooden spoon, captaincy, transfers and hits, the tequila \
head-to-heads, and the season race."""


def ai_write(facts):
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ReportError("no ANTHROPIC_API_KEY secret set")
    try:
        import anthropic
    except ImportError as exc:
        raise ReportError("the anthropic package isn't installed") from exc

    client = anthropic.Anthropic(max_retries=2, timeout=300)
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
            system=system_prompt(facts),
            messages=[{"role": "user", "content":
                       "This gameweek's facts as JSON:\n" + json.dumps(facts, ensure_ascii=False)}],
        )
    except anthropic.AuthenticationError as exc:
        raise ReportError("the API key was rejected") from exc
    except anthropic.PermissionDeniedError as exc:
        raise ReportError("the API key isn't allowed to call Claude") from exc
    except anthropic.RateLimitError as exc:
        raise ReportError("rate limited by the API") from exc
    except anthropic.BadRequestError as exc:
        raise ReportError(f"request refused: {exc.message} (out of credit?)") from exc
    except anthropic.APIStatusError as exc:
        raise ReportError(f"API error {exc.status_code}") from exc
    except anthropic.APIConnectionError as exc:
        raise ReportError("couldn't reach the API") from exc

    if response.stop_reason in ("refusal", "max_tokens"):
        raise ReportError(f"the write-up stopped early ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        out = json.loads(text)
    except ValueError as exc:
        raise ReportError("the write-up wasn't valid JSON") from exc
    if not out.get("headline") or not out.get("whatsapp") or not out.get("sections"):
        raise ReportError("the write-up was missing parts")
    usage = response.usage
    print(f"Report written by {response.model}: {usage.input_tokens} in / "
          f"{usage.output_tokens} out tokens (request {response._request_id})")
    return {"headline": out["headline"].strip()[:140],
            "whatsapp": out["whatsapp"].strip()[:1500],
            "sections": [{"title": s["title"].strip(), "text": s["text"].strip()}
                         for s in out["sections"][:8]],
            "model": response.model}


def template_write(f):
    """Free, deterministic write-up from the same facts."""
    gw, res = f["gameweek"], f["result"]
    teams = f["teams"]
    names = list(teams)
    ms = f["managers_best_to_worst"]
    top, bottom = ms[0], ms[-1]
    hi_lo = sorted((teams[n]["score"] for n in names), reverse=True)
    score = f"{hi_lo[0]}–{hi_lo[1]}"
    if res["winner"] == "tie":
        headline = f"GW{gw}: all square at {score}, the fine rolls over"
        result = f"Honours even at {score}, so nobody pays this week and the fine rolls over."
    else:
        headline = f"GW{gw}: {res['winner']} win by {res['margin']}, {res['losing_team']} pay £{res['fine_per_losing_player']:g} each"
        result = (f"{res['winner']} win {score} by {res['margin']} points. Everyone on "
                  f"{res['losing_team']} owes £{res['fine_per_losing_player']:g} "
                  f"(£{res['total_fines_this_gw']:g} in total).")
    if res.get("note"):
        result += f" {res['note']}."

    caps = [m for m in ms if m.get("captain")]
    best_cap = max(caps, key=lambda m: m["captain"]["points_with_multiplier"], default=None)
    blanks = [m for m in caps if m["captain"]["blanked"]]
    moved = [m for m in ms if m.get("transfers")]
    best_tr = max(moved, key=lambda m: m["transfer_gain_after_hit"], default=None)
    worst_tr = min(moved, key=lambda m: m["transfer_gain_after_hit"], default=None)
    bench = max(ms, key=lambda m: m.get("bench_points", 0))

    def moves(m):
        return ", ".join(f"{t['in']} ({t['in_points']}) for {t['out']} ({t['out_points']})"
                         for t in m["transfers"])

    cap_text = (f"Best armband: {best_cap['name']} with {best_cap['captain']['player']} for "
                f"{best_cap['captain']['points_with_multiplier']} points." if best_cap else "")
    if blanks:
        cap_text += " Captain blanks for " + ", ".join(
            f"{m['name']} ({m['captain']['player']}, {m['captain']['base_points']})" for m in blanks) + "."
    tr_text = []
    if best_tr:
        tr_text.append(f"Best business: {best_tr['name']}, {moves(best_tr)}, net "
                       f"{best_tr['transfer_gain_after_hit']:+d}.")
    if worst_tr and worst_tr is not best_tr and worst_tr["transfer_gain_after_hit"] < 0:
        tr_text.append(f"Worst: {worst_tr['name']}, {moves(worst_tr)}, net "
                       f"{worst_tr['transfer_gain_after_hit']:+d}.")
    hits = [m for m in ms if m["hit"]]
    if hits:
        tr_text.append("Hits taken: " + ", ".join(f"{m['name']} (−{m['hit']})" for m in hits) + ".")

    tq = [f"{p['pair']}: {' and '.join(p['currently_doing_the_tequila'])} on the tequila"
          for p in f["tequila_head_to_heads"]]
    season = f["season_totals_so_far"]
    s_names = list(season)
    lead = max(season, key=season.get)
    season_text = (f"Season totals: {s_names[0]} {season[s_names[0]]:,} v {season[s_names[1]]:,} "
                   f"{s_names[1]}. " + ("Dead level." if season[s_names[0]] == season[s_names[1]] else
                                        f"{lead} lead by {abs(season[s_names[0]] - season[s_names[1]])}."))

    sections = [
        {"title": "Result", "text": result},
        {"title": "Star man and wooden spoon",
         "text": f"Top scorer: {top['name']} with {top['net']}. Bottom: {bottom['name']} with "
                 f"{bottom['net']}." + (f" Most left on the bench: {bench['name']} "
                                        f"({bench['bench_points']})." if bench.get("bench_points") else "")},
    ]
    if cap_text:
        sections.append({"title": "Captaincy", "text": cap_text})
    if tr_text:
        sections.append({"title": "Transfers and hits", "text": " ".join(tr_text)})
    if tq:
        sections.append({"title": "Tequila watch", "text": "\n\n".join(tq)})
    sections.append({"title": "Season race", "text": season_text})

    wa = [f"*GW{gw} report* ⚽", result,
          f"🌟 *Star:* {top['name']} ({top['net']}) · 🥄 *Spoon:* {bottom['name']} ({bottom['net']})"]
    if best_cap:
        wa.append(f"©️ {cap_text.split('.')[0]}.")
    if worst_tr and worst_tr["transfer_gain_after_hit"] < 0:
        wa.append(f"🔁 Transfer flop: {worst_tr['name']}, {moves(worst_tr)}.")
    wa.append(f"📈 {season_text}")
    return {"headline": headline, "whatsapp": "\n".join(wa), "sections": sections, "model": None}


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def render_page(report, data, site):
    e = html.escape
    gw = report["gw"]
    url = f"{site}reports/gw{gw}.html" if site else ""
    image = f"{site}og-image.png" if site else "../og-image.png"
    teams, r = data["teams"], next(x for x in data["results"] if x["gw"] == gw)
    body = "".join(
        f"<section><h2>{e(s['title'])}</h2>"
        + "".join(f"<p>{e(p.strip())}</p>" for p in s["text"].split("\n\n") if p.strip())
        + "</section>"
        for s in report["sections"])
    when = datetime.fromisoformat(report["generated_at"].replace("Z", "+00:00")).astimezone(UK)
    credit = "Written by Claude" if report["source"] == "ai" else "Automatic summary"
    draft = report.get("status") == "draft"
    banner = f'<p class="draft">{e(DRAFT_LABEL)}</p>' if draft else ""
    title = f"GW{gw} report · FPL Team Battle"
    return f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{e(title)}</title>
<meta name="description" content="{e(report['headline'])}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="FPL Team Battle">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(report['headline'])}">
{f'<meta property="og:url" content="{e(url)}">' if url else ''}
<meta property="og:image" content="{e(image)}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#f2f3f5" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0d0f13" media="(prefers-color-scheme: dark)">
<link rel="apple-touch-icon" href="../icon.png">
<style>
:root{{color-scheme:light;--bg:#f2f3f5;--card:#fff;--text:#16181c;--muted:#5c636e;--line:#e3e6ea;--a:#257de0;--b:#f47230;--a-soft:rgba(37,125,224,.12);--b-soft:rgba(244,114,48,.14)}}
@media (prefers-color-scheme:dark){{:root{{color-scheme:dark;--bg:#0d0f13;--card:#171a20;--text:#eef0f3;--muted:#a3aab4;--line:#272c34;--a:#338ced;--b:#e76624;--a-soft:rgba(51,140,237,.18);--b-soft:rgba(231,102,36,.2)}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:640px;margin:0 auto;padding:16px 16px 40px}}
a{{color:inherit}}
.back{{display:inline-block;font-size:14px;color:var(--muted);text-decoration:none;margin:4px 0 14px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 18px}}
.eyebrow{{font-size:13px;font-weight:700;color:var(--muted);letter-spacing:.02em;text-transform:uppercase;margin:0 0 6px}}
h1{{font-size:24px;line-height:1.25;margin:0 0 14px;letter-spacing:-.01em}}
.score{{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 6px}}
.chip{{display:inline-flex;align-items:center;gap:6px;font-weight:700;font-size:14px;padding:4px 10px;border-radius:999px;font-variant-numeric:tabular-nums}}
.chip i{{width:10px;height:10px;border-radius:3px;display:inline-block}}
.chip.a{{background:var(--a-soft)}}.chip.a i{{background:var(--a)}}
.chip.b{{background:var(--b-soft)}}.chip.b i{{background:var(--b)}}
section{{border-top:1px solid var(--line);margin-top:18px;padding-top:14px}}
h2{{font-size:17px;margin:0 0 6px}}
p{{margin:0 0 10px}}
.foot{{font-size:13px;color:var(--muted);margin-top:16px;text-align:center}}
.draft{{margin:0 0 14px;padding:8px 12px;border-radius:10px;background:#fff5dd;border:1px solid #f0d08a;color:#6e4600;font-size:14px;font-weight:600}}
@media (prefers-color-scheme:dark){{.draft{{background:#2a2111;border-color:#574318;color:#f3d38e}}}}
</style>
</head>
<body>
<div class="wrap">
<a class="back" href="../">← FPL Team Battle</a>
<article class="card">
<p class="eyebrow">Gameweek {gw} report{' · Draft' if draft else ''}</p>
{banner}
<h1>{e(report['headline'])}</h1>
<div class="score"><span class="chip a"><i></i>{e(teams['A']['name'])} {r['scores']['A']}</span><span class="chip b"><i></i>{e(teams['B']['name'])} {r['scores']['B']}</span></div>
{body}
</article>
<p class="foot">{credit} · {e(when.strftime('%a %-d %b %Y, %H:%M'))} UK time</p>
</div>
</body>
</html>
"""


THREAD_TITLE = "Gameweek reports"


def _links(report, site):
    page = f"{site}reports/gw{report['gw']}.html" if site else ""
    wa_text = ((f"_{DRAFT_LABEL}_\n\n" if report.get("status") == "draft" else "")
               + report["whatsapp"] + (f"\n\nFull report: {page}" if page else ""))
    return "https://wa.me/?text=" + urllib.parse.quote(wa_text), page


def _github(method, api_path, body=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{api_path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "fpl-team-battle"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read() or b"null")


TITLES = {
    "final": "GW{gw} report is ready",
    "draft": "GW{gw} report is ready (draft)",
    "confirmed": "GW{gw} confirmed by FPL: no changes",
    "updated": "GW{gw} final report (updated)",
}
DETAIL = {
    "draft": DRAFT_LABEL + ".",
    "confirmed": "FPL has confirmed the results and they match the draft, so it's now the final report.",
    "updated": "FPL's confirmed results differed from the draft, so the report has been rewritten.",
}


def notify_github(report, site, problem=None, kind="final") -> bool:
    """Post the report in the repo's "Gameweek reports" issue, tagging the owner.

    The tag sends a notification through the GitHub app and/or email.
    """
    if (os.environ.get("GITHUB_ACTIONS") != "true" or not os.environ.get("GITHUB_TOKEN")
            or not os.environ.get("GITHUB_REPOSITORY")):
        print("Not running in GitHub Actions; no GitHub notification.")
        return False
    owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    wa_link, page = _links(report, site)
    lines = [f"@{owner} **{TITLES[kind].format(gw=report['gw'])}** "
             + ("(written by Claude)" if report.get("source") == "ai" else "(basic version)")]
    if kind in DETAIL:
        lines += ["", DETAIL[kind]]
    lines += ["", f"> {report['headline']}", "", f"📲 **[Send to WhatsApp]({wa_link})**"]
    if page:
        lines.append(f"📰 [Read the report]({page})")
    if problem:
        lines += ["", f"⚠️ The AI write-up failed because {problem}, so this is the automatic "
                      "summary. Once that's fixed: Actions → Update FPL data → Run workflow, with "
                      "*Rewrite the latest gameweek report* ticked."]
    body = "\n".join(lines)
    try:
        issues = _github("GET", "/issues?state=all&per_page=100")
        thread = next((i for i in issues or [] if i.get("title") == THREAD_TITLE
                       and "pull_request" not in i), None)
        if thread:
            _github("POST", f"/issues/{thread['number']}/comments", {"body": body})
        else:
            intro = ("The FPL Team Battle workflow posts each gameweek report here and tags you, "
                     "so you get a notification. Leave this issue open.")
            _github("POST", "/issues", {"title": THREAD_TITLE, "body": intro + "\n\n---\n\n" + body})
        print("GitHub notification posted.")
        return True
    except (OSError, ValueError) as exc:
        print(f"::warning::Couldn't post the GitHub notification: {exc}")
        return False


def notify_ntfy(report, site, problem=None, kind="final") -> bool:
    """Optional extra: a push through the ntfy app, if the NTFY_TOPIC secret is set."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic or os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    wa_link, page = _links(report, site)
    message = report["headline"] + (f"\n{DETAIL[kind]}" if kind in DETAIL else "")
    if problem:
        message += f"\n(Basic version: the AI write-up failed because {problem}.)"
    payload = {
        "topic": topic,
        "title": TITLES[kind].format(gw=report["gw"]),
        "message": message,
        "click": wa_link,
        "tags": ["soccer"],
        "actions": [{"action": "view", "label": "Send to WhatsApp", "url": wa_link}]
                   + ([{"action": "view", "label": "Read report", "url": page}] if page else []),
    }
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"ntfy notification sent (HTTP {resp.status}).")
            return True
    except OSError as exc:
        print(f"::warning::Couldn't send the ntfy notification: {exc}")
        return False


def notify(report, site, problem=None, kind="final"):
    sent_github = notify_github(report, site, problem, kind)
    sent_ntfy = notify_ntfy(report, site, problem, kind)
    if not (sent_github or sent_ntfy):
        print("::warning::No notification was sent for this report.")


def write(gw, content, source, data, site, status="final", based_on=None, generated_at=None):
    REPORTS_DIR.mkdir(exist_ok=True)
    report = {"gw": gw,
              "generated_at": generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "source": source, "status": status, "basis": based_on or basis(data, gw), **content}
    path(gw, "json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n",
                                encoding="utf-8")
    path(gw, "html").write_text(render_page(report, data, site), encoding="utf-8")
    return report


MAX_REPORTS_PER_RUN = 12   # only reached when catching up on past gameweeks


def generate(gw, data, finals, bootstrap, site, status="final", cache=None):
    """Write one gameweek's report. Returns (report, problem or None)."""
    facts = build_facts(data, finals, bootstrap, gw, cache)
    problem = None
    try:
        content, source = ai_write(facts), "ai"
    except ReportError as exc:
        problem = str(exc)
        print(f"::warning::GW{gw}: AI report unavailable ({problem}); using the template version.")
        content, source = template_write(facts), "template"
    report = write(gw, content, source, data, site, status)
    print(f"Wrote the GW{gw} {status} report ({source}): {report['headline']}")
    return report, problem


def draft_due(last_kickoff):
    """09:15 UK on the day after the last kick-off (UTC), when a draft may be written."""
    day = datetime.fromisoformat(last_kickoff.replace("Z", "+00:00")).astimezone(UK).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, *REPORT_TIME, tzinfo=UK).astimezone(timezone.utc)


def run(data, finals, bootstrap, config, site, force=False, now=None, live=None):
    """Write the gameweek reports that are due.

    - The latest locked gameweek: 15 minutes after the lock was seen, not before
      09:15. A draft already written for it becomes final (no new Claude call)
      if the scores still match, or is rewritten if they don't.
    - Earlier gameweeks without a report (the first time this runs), quietly.
    - A draft for the live gameweek: at 09:15 the day after its last match, if
      FPL still hasn't locked it. live = {"gw", "last_kickoff", "cache": callable}.

    Returns (report_due, notify): report_due is {"gw", "due_at"} while the latest
    report is still waiting; notify is (gw, problem, kind) for the notification.
    """
    now = now or datetime.now(timezone.utc)
    start = int(config.get("reports_from_gw") or 1)
    report_due, to_notify = None, None
    eligible = sorted(g for g in finals if g >= start and any(r["gw"] == g for r in data["results"]))
    if eligible:
        latest = eligible[-1]
        existing = load(latest) if path(latest, "json").exists() else None
        was_draft = bool(existing) and existing.get("status") == "draft"
        latest_needed = force or existing is None or was_draft
        due = due_at(finals[latest])
        pending = {"gw": latest, "due_at": due.strftime("%Y-%m-%dT%H:%M:%SZ")}
        if os.environ.get("NO_REPORT"):
            return (pending if latest_needed else None), None
        for g in [g for g in eligible[:-1] if not path(g, "json").exists()][:MAX_REPORTS_PER_RUN]:
            generate(g, data, finals, bootstrap, site)
        if latest_needed:
            if now < due and not force:
                report_due = pending
            elif was_draft and not force and existing.get("basis") == basis(data, latest):
                content = {k: existing[k] for k in ("headline", "whatsapp", "sections", "model")}
                write(latest, content, existing["source"], data, site, "final",
                      generated_at=existing.get("generated_at"))
                print(f"GW{latest}: FPL's results match the draft; it's now the final report.")
                to_notify = (latest, None, "confirmed")
            else:
                _, problem = generate(latest, data, finals, bootstrap, site)
                to_notify = (latest, problem, "updated" if was_draft else "final")

    if (live and not to_notify and not os.environ.get("NO_REPORT") and live.get("last_kickoff")
            and live["gw"] >= start and not path(live["gw"], "json").exists()):
        over = now > datetime.fromisoformat(live["last_kickoff"].replace("Z", "+00:00")) + timedelta(hours=2, minutes=15)
        if over and now >= draft_due(live["last_kickoff"]):
            gw = live["gw"]
            try:
                cache = live["cache"]()
            except FetchError as exc:
                print(f"::warning::GW{gw} draft report skipped for now ({exc}); will retry next run.")
            else:
                _, problem = generate(gw, data, finals, bootstrap, site, "draft", cache=cache)
                to_notify = (gw, problem, "draft")
    return report_due, to_notify
