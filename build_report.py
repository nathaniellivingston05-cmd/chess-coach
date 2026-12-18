#!/usr/bin/env python3
"""
build_report.py — assemble the coaching page for one day.

Usage:  python3 build_report.py 2026-12-17

Reads   data/<date>/report.json   (from analyze.py)
        data/<date>/notes.json    (written by the coach; optional — page is built without prose if absent)
        data/history.jsonl        (all days; drives the trend charts)
Writes  data/<date>/site/index.html plus the board PNGs and chart PNGs beside it.
The site folder is self-contained: publish index.html and every PNG in it.
"""
from __future__ import annotations

import html
import json
import shutil
import sys
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"

# validated default data-viz palette (light surface): blue, orange; text inks
BLUE, ORANGE, INK, INK2, GRID = "#257de0", "#f47230", "#191919", "#666666", "#e6e6e6"


def esc(s) -> str:
    return html.escape(str(s))


def paras(items) -> str:
    if isinstance(items, str):
        items = [items]
    return "".join(f"<p>{esc(p)}</p>" for p in items)


# --------------------------------------------------------------------------- charts
def _style(ax, title: str):
    ax.set_title(title, loc="left", fontsize=11, color=INK, pad=10)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=8.5, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_facecolor("white")


def _xlabels(hist):
    return [date.fromisoformat(h["date"]).strftime("%-d %b") for h in hist]


def _series(ax, x, ys, color, label=None, pct=False, below=False):
    pts = [(i, y) for i, y in zip(x, ys) if y is not None]
    if not pts:
        return
    xs, vals = zip(*pts)
    ax.plot(xs, vals, color=color, linewidth=2, marker="o", markersize=5, markeredgecolor="white",
            markeredgewidth=1.5, solid_capstyle="round")
    v = vals[-1]
    txt = f"{v:.0%}" if pct else f"{v:g}"
    if label:
        # name + value side by side at the line end, pushed up or down to avoid a neighbour
        ax.annotate(f"{label} {txt}", (xs[-1], vals[-1]), xytext=(6, -9 if below else 6), textcoords="offset points",
                    va="center", fontsize=8.5, color=INK)
    else:
        ax.annotate(txt, (xs[-1], vals[-1]), xytext=(0, -13 if below else 7),
                    textcoords="offset points", ha="center", fontsize=8.5, color=INK)


def _running_avg(vals, weights):
    """Running average weighted by games played, so a one-game day does not swing it."""
    out, acc, n = [], 0.0, 0
    for v, w in zip(vals, weights):
        if v is None:
            out.append(None)
            continue
        acc, n = acc + v * w, n + w
        out.append(acc / n if n else None)
    return out


def chart(hist, out: Path, name: str, title: str, series: list[tuple[str, str, str]], pct=False, avg_of=None,
          per_game=False, from_zero=True):
    """series: list of (history key, colour, direct label or ''). per_game divides each value by that day's games."""
    fig, ax = plt.subplots(figsize=(6.4, 3.0), dpi=160)
    x = list(range(len(hist)))
    _style(ax, title)

    def vals(key):
        out = []
        for h in hist:
            v = h.get(key)
            if v is not None and per_game:
                v = round(v / max(1, h.get("games", 1)), 2)
            out.append(v)
        return out

    ra = _running_avg([h.get(avg_of) for h in hist], [h.get("games", 1) for h in hist]) if avg_of else None
    lasts = {key: next((v for v in reversed(vals(key)) if v is not None), None) for key, _, _ in series}
    for key, colour, label in series:
        last = lasts[key]
        others = [v for k, v in lasts.items() if k != key and v is not None]
        if ra and ra[-1] is not None and last is not None:
            below = ra[-1] >= last
        elif others and last is not None:
            below = last < max(others)          # the lower of two close lines takes the lower label
        else:
            below = False
        _series(ax, x, vals(key), colour, label or None, pct=pct, below=below)
    if ra:
        ax.plot(x, ra, color=INK2, linewidth=1.2, linestyle=(0, (3, 3)))
        ax.annotate("running avg", (x[-1], ra[-1]), xytext=(6, 0), textcoords="offset points", va="center",
                    fontsize=8, color=INK2)
    ax.set_xticks(x)
    ax.set_xticklabels(_xlabels(hist), rotation=0 if len(hist) <= 10 else 45)
    if len(hist) > 14:
        step = max(1, len(hist) // 10)
        for i, lab in enumerate(ax.get_xticklabels()):
            lab.set_visible(i % step == 0 or i == len(hist) - 1)
    ax.set_xlim(-0.5, len(hist) - 0.5 + (1.2 if any(s[2] for s in series) or avg_of else 0.3))
    if from_zero:
        ax.set_ylim(bottom=0)
    else:
        lo, hi = ax.get_ylim()
        pad = (hi - lo) * 0.25 or 10
        ax.set_ylim(lo - pad, hi + pad)
    if pct:
        ax.set_ylim(0, 1.05)
        ax.set_yticks([0, .25, .5, .75, 1])
        ax.set_yticklabels(["0%", "25%", "50%", "75%", "100%"])
    fig.tight_layout()
    fig.savefig(out / name, facecolor="white")
    plt.close(fig)
    return name


def build_charts(hist, out: Path) -> list[tuple[str, str]]:
    charts = []
    charts.append((chart(hist, out, "chart_blunders.png", "Blunders per game", [("blunders_per_game", BLUE, "")],
                         avg_of="blunders_per_game"), "Blunders per game, with the running average dashed."))
    charts.append((chart(hist, out, "chart_pieces.png", "Pieces hung vs free pieces missed (per game)",
                         [("hung_pieces", BLUE, "hung"), ("missed_free_pieces", ORANGE, "missed")], per_game=True),
                   "Per game. Blue: own pieces left to be taken. Orange: opponent pieces that could have been taken for free."))
    charts.append((chart(hist, out, "chart_colour.png", "Win rate by colour",
                         [("white_win_rate", BLUE, "white"), ("black_win_rate", ORANGE, "black")], pct=True),
                   "Share of games won as White (blue) and as Black (orange)."))
    charts.append((chart(hist, out, "chart_clock.png", "Games that reached time trouble",
                         [("time_trouble_share", BLUE, "")], pct=True),
                   "Share of games where the clock dropped under 20 seconds."))
    charts.append((chart(hist, out, "chart_streak.png", "Longest losing streak in the session",
                         [("longest_loss_streak", BLUE, "")]), "Consecutive losses; a proxy for playing on while tilted."))
    charts.append((chart(hist, out, "chart_rating.png", "Rating at end of session", [("rating_end", BLUE, "")], from_zero=False),
                   "Blitz rating after the last game of the day."))
    return charts


# --------------------------------------------------------------------------- page
CSS = """
:root{--bg:#fafaf8;--card:#ffffff;--ink:#191919;--ink2:#5c5c5c;--line:#e4e2dd;--accent:#257de0;--accent2:#f47230;--bad:#c62828;--good:#2e7d32}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#141414;--card:#1e1e1e;--ink:#ededed;--ink2:#a3a3a3;--line:#2e2e2e;--accent:#338ced;--accent2:#e76624;--bad:#ef6b6b;--good:#5ec46a}}
:root[data-theme="dark"]{--bg:#141414;--card:#1e1e1e;--ink:#ededed;--ink2:#a3a3a3;--line:#2e2e2e;--accent:#338ced;--accent2:#e76624;--bad:#ef6b6b;--good:#5ec46a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 16px 64px}
h1{font-size:1.6rem;margin:0 0 4px;letter-spacing:-.01em}
h2{font-size:1.15rem;margin:40px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--line)}
h3{font-size:1rem;margin:0 0 6px}
p{margin:0 0 12px}
.sub{color:var(--ink2);margin-bottom:18px}
.headline{font-size:1.25rem;font-weight:600;line-height:1.35;padding:16px 18px;border-left:4px solid var(--accent);background:var(--card);border-radius:0 8px 8px 0;margin:18px 0 22px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:0 0 8px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.tile .k{font-size:.75rem;color:var(--ink2);text-transform:uppercase;letter-spacing:.04em}
.tile .v{font-size:1.4rem;font-weight:600;line-height:1.2;margin-top:2px}
.tile .n{font-size:.8rem;color:var(--ink2)}
.pattern{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:0 0 12px}
.board{display:grid;grid-template-columns:minmax(0,300px) 1fr;gap:18px;align-items:start;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:0 0 14px}
.board img{width:100%;height:auto;border-radius:4px;display:block}
.board .meta{font-size:.85rem;color:var(--ink2);margin-bottom:8px}
.board .meta a{color:var(--accent)}
.legend{font-size:.8rem;color:var(--ink2);margin:-4px 0 14px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 4px 0 10px;vertical-align:-1px}
ol.drills{padding-left:22px}ol.drills li{margin:0 0 8px}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
.chart{background:#fff;border:1px solid var(--line);border-radius:8px;padding:6px}
.chart img{width:100%;height:auto;display:block}
.chart p{font-size:.8rem;color:#5c5c5c;margin:4px 6px 6px}
table{width:100%;border-collapse:collapse;font-size:.88rem;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line)}th{color:var(--ink2);font-weight:600;font-size:.78rem;text-transform:uppercase;letter-spacing:.04em}
td.W{color:var(--good);font-weight:600}td.L{color:var(--bad);font-weight:600}td.D{color:var(--ink2);font-weight:600}
td a{color:var(--accent);text-decoration:none}
.note{font-size:.85rem;color:var(--ink2)}
.tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.tablewrap table{min-width:640px}
.warn{background:#fff4e5;color:#7a4b00;border:1px solid #f0c48a;border-radius:8px;padding:10px 14px;margin:0 0 18px}
@media (max-width:600px){.board{grid-template-columns:1fr}.tile .v{font-size:1.2rem}table{font-size:.8rem}th,td{padding:6px}}
"""


def build_page(report: dict, notes: dict | None, charts: list[tuple[str, str]], hist: list[dict]) -> str:
    s = report["summary"]
    d = date.fromisoformat(report["date"])
    title = f"Chess coaching notes – {d.strftime('%-d %b %Y')}"
    delta = s["rating"]["delta"]
    low = int(report["engine"]["low_clock_seconds"])
    out = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>{esc(title)}</title><style>{CSS}</style></head><body><main>"]
    out.append(f"<h1>{esc(title)}</h1><div class='sub'>{esc(report['username'])} · chess.com {esc(report['time_class'])} · "
               f"{s['games']} games between {esc(s['session_first'])} and {esc(s['session_last'])} ({esc(report['timezone'])})</div>")
    if notes is None:
        out.append("<div class='warn'>notes.json was not found for this date, so this page shows the engine data only — no coaching prose.</div>")
    else:
        out.append(f"<div class='headline'>{esc(notes.get('headline', ''))}</div>")

    # tiles
    est = " (est.)" if s["rating"].get("start_is_estimate") else ""
    tiles = [
        ("Result", f"{s['wins']}–{s['losses']}–{s['draws']}", "W–L–D"),
        ("Rating", f"{s['rating']['end']}", f"{delta:+d} on the day{est}"),
        ("Blunders", str(s["blunders"]), f"{s['blunders_per_game']:.1f} per game"),
        (f"Under {low}s", str(s["blunders_under_20s"]), "blunders in time trouble"),
        ("Pieces hung", str(s["hung_pieces"]), "left to be taken"),
        ("Free pieces missed", str(s["missed_free_pieces"]), "could have been taken"),
        ("Mates allowed", str(s["allowed_mates"]), f"missed: {s['missed_mates']}"),
        ("Sequence", esc(s["sequence"]), f"longest losing run {s['longest_loss_streak']}"),
    ]
    out.append("<div class='tiles'>" + "".join(
        f"<div class='tile'><div class='k'>{esc(k)}</div><div class='v'>{v}</div><div class='n'>{esc(n)}</div></div>" for k, v, n in tiles) + "</div>")
    out.append(f"<p class='note'>Blunder = a move that cost at least 20 percentage points of winning chances according to Stockfish 19 "
               f"({report['engine']['time_per_position']}s per position). Average centipawn loss today: {s['avg_cpl']}.</p>")

    if notes:
        out.append("<h2>Big picture</h2>" + paras(notes.get("big_picture", [])))
        out.append("<h2>Patterns across the games</h2>")
        for p in notes.get("patterns", []):
            out.append(f"<div class='pattern'><h3>{esc(p.get('title', ''))}</h3>{paras(p.get('body', []))}</div>")

    # boards
    out.append("<h2>Study positions</h2>")
    out.append("<div class='legend'>Your side is at the bottom.<i style='background:#d64545'></i>move played"
               "<i style='background:#2e9e5b'></i>engine's best move</div>")
    for i, b in enumerate(report["boards"], 1):
        nb = (notes or {}).get("boards", {}).get(b["image"], {})
        mover = "White" if b["colour"] == "white" else "Black"
        clk = f" · {b['clock']:.0f}s on the clock" if b.get("clock") is not None else ""
        line = " ".join(b["best_line"][:5])
        out.append(
            f"<div class='board'><div><img src='{esc(b['image'])}' alt='Position {i}: {mover} to play, move {b['move_no']}' width='480' height='480'></div>"
            f"<div><h3>Position {i}{(' – ' + esc(nb['title'])) if nb.get('title') else ''}</h3>"
            f"<div class='meta'>Game {b['game_index']} vs {esc(b['opponent'])} · {mover} to play, move {b['move_no']}{clk} · "
            f"played <b>{esc(b['played'])}</b> ({esc(b['eval_before'])} → {esc(b['eval_after'])}) · best <b>{esc(b['best'])}</b>"
            f"{(' then ' + esc(line)) if line else ''} · <a href='{esc(b['game_url'])}' target='_blank' rel='noopener'>open game</a></div>"
            f"{paras(nb.get('body', []))}</div></div>")

    if notes:
        out.append("<h2>Drills for the next session</h2><ol class='drills'>" +
                   "".join(f"<li>{esc(x)}</li>" for x in notes.get("drills", [])) + "</ol>")

    # history
    out.append(f"<h2>Trend over {len(hist)} day{'s' if len(hist) != 1 else ''}</h2>")
    if notes and notes.get("history_note"):
        out.append(paras(notes["history_note"]))
    if len(hist) == 1:
        out.append("<p class='note'>First day on record — the charts start filling in from tomorrow.</p>")
    out.append("<div class='charts'>" + "".join(
        f"<div class='chart'><img src='{esc(n)}' alt='{esc(cap)}'><p>{esc(cap)}</p></div>" for n, cap in charts) + "</div>")

    # games table
    out.append("<h2>Games</h2><div class='tablewrap'><table><thead><tr><th>#</th><th>Time</th><th>Colour</th><th>Opponent</th><th>Result</th>"
               "<th>Blunders</th><th>Hung</th><th>Missed</th><th>Low clock</th><th>Rating</th></tr></thead><tbody>")
    for i, g in enumerate(report["games"], 1):
        c = g["counts"]
        how = g["result_detail"].replace("timevsinsufficient", "time vs insufficient")
        mc = f"{g['min_clock']:.0f}s" if g.get("min_clock") is not None else "–"
        out.append(f"<tr><td>{i}</td><td>{esc(g['end_local'])}</td><td>{esc(g['colour'])}</td>"
                   f"<td><a href='{esc(g['url'])}' target='_blank' rel='noopener'>{esc(g['opponent'])}</a> ({g['opponent_rating']})</td>"
                   f"<td class='{g['result']}'>{g['result']} <span class='note'>{esc(how)}</span></td><td>{c['blunders']}</td>"
                   f"<td>{c['hung_pieces']}</td><td>{c['missed_free_pieces']}</td><td>{mc}</td><td>{g['my_rating']}</td></tr>")
    out.append("</tbody></table></div>")
    out.append(f"<p class='note' style='margin-top:28px'>Generated {esc(report['generated_at'])} · {esc(report['engine']['name'])}</p>")
    out.append("</main></body></html>")
    return "".join(out)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    day = sys.argv[1]
    folder = DATA / day
    report_p = folder / "report.json"
    if not report_p.exists():
        print(f"missing {report_p} — run analyze.py {day} first", file=sys.stderr)
        return 1
    report = json.loads(report_p.read_text())
    notes_p = folder / "notes.json"
    notes = json.loads(notes_p.read_text()) if notes_p.exists() else None
    if notes is None:
        print(f"warning: {notes_p} not found; building data-only page", file=sys.stderr)
    hist = [json.loads(l) for l in (DATA / "history.jsonl").read_text().splitlines() if l.strip()] if (DATA / "history.jsonl").exists() else []
    hist = sorted([h for h in hist if h["date"] <= day], key=lambda h: h["date"])

    site = folder / "site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir(parents=True)
    for b in report["boards"]:
        src = folder / "boards" / b["image"]
        if src.exists():
            shutil.copy(src, site / b["image"])
    charts = build_charts(hist, site) if hist else []
    (site / "index.html").write_text(build_page(report, notes, charts, hist))
    pngs = sorted(p.name for p in site.glob("*.png"))
    print(f"wrote {site / 'index.html'} + {len(pngs)} PNGs: {', '.join(pngs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
