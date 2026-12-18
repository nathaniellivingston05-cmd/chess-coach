# chess-coach

Daily coaching report for a chess.com blitz player. A scheduled Claude task clones this
repo, runs the two scripts below, writes the coaching prose, and publishes the page.

```
setup.sh          installs Stockfish 19 (npm `stockfish`, WASM) + Python libs; idempotent
sf.sh             UCI wrapper so python-chess can drive the WASM engine like a binary
config.json       username, timezone, time class, thresholds
analyze.py        fetch one day's games from api.chess.com, evaluate every move, pick study boards
build_report.py   assemble data/<date>/site/index.html with board diagrams and trend charts
TASK_PROMPT.md    the prompt the scheduled task runs (self-bootstrapping)
```

## Run it by hand

```bash
git clone <this repo> chess-coach && cd chess-coach
bash setup.sh
python3 analyze.py                 # yesterday, in the configured timezone
python3 analyze.py 2026-12-17      # a specific day
# write data/2026-12-17/notes.json  (see schema below)
python3 build_report.py 2026-12-17
open data/2026-12-17/site/index.html
```

`analyze.py` takes ~5–10 s per game on two cores (`--time 0.10` s per position by default,
depth cap 22). It never installs anything; if `./sf.sh` fails to start, fix `setup.sh` first.

## What analyze.py produces

`data/<date>/report.json`

| key | meaning |
|---|---|
| `summary` | W–L–D, result sequence (e.g. `LWWLWWLL`), longest losing streak, by-colour record, rating start/end/delta/path, blunder/mistake/inaccuracy totals, `blunders_under_20s`, `hung_pieces`, `missed_free_pieces`, `allowed_mates`, `missed_mates`, average centipawn loss, time-trouble games/share, session start/end times |
| `boards` | up to 5 study positions (max 2 per game): FEN before the move, move played, engine best move and line (SAN), eval before/after from the player's view, clock, tags, which piece hung on which square |
| `games[]` | one entry per game with every move: SAN, FEN before, clock, eval before/after, win-probability loss, class, tags, free captures that were available |

Definitions (all from the player's point of view, Stockfish 19):

* **blunder / mistake / inaccuracy** – the move cost ≥ 20 / ≥ 10 / ≥ 5 percentage points of
  expected score (Lichess win-probability formula on evals clamped to ±15 pawns).
* **hung_piece** – after the move the engine's best reply captures a non-pawn piece and wins
  material by static exchange (≥ 2 pawns net); only counted on blunders/mistakes.
* **missed_free_piece** – before the move a capture winning ≥ 2 pawns net by static exchange
  was available, the engine's best move was that capture, and a different, worse move was played.
* **allowed_mate / missed_mate** – the position went from not-lost to a forced mate against the
  player / from a forced mate for the player to no mate.
* **low_clock** – the player had under `low_clock_seconds` (20) when the move was made.
* `rating.start` is the previous day's end rating from `history.jsonl`; on the first recorded
  day it falls back to the post-game rating of the day's first game (`start_is_estimate: true`).

`data/history.jsonl` gets one line per analysed day (re-running a day replaces its line).
`build_report.py` draws the trend charts from it: blunders per game with running average,
hung vs missed pieces, win rate by colour, time-trouble share, longest losing streak, rating.

## notes.json schema (written by the coach)

```json
{
  "headline": "one sentence: the day's single biggest lesson",
  "big_picture": ["paragraph 1", "paragraph 2"],
  "patterns": [{"title": "...", "body": ["..."]}],
  "boards": {"board_1.png": {"title": "...", "body": ["best move and why", "played move, what it allowed, the rule"]}},
  "drills": ["...", "...", "..."],
  "history_note": "one paragraph vs the running average"
}
```

Board images are named `board_N.png` in the order of `report["boards"]`; the page labels
them "Position N", which is how the prose should refer to them.

## Scheduled task

`TASK_PROMPT.md` is the prompt the Claude scheduled task runs each morning. It clones this
repo fresh if `/home/claude/chess-coach` is missing, runs `setup.sh`, then follows the
coaching steps. Because the run starts in a fresh container, `data/` (including the
rolling `history.jsonl`) is **not** preserved between runs unless the task commits it back —
so the prompt's last step pushes `data/history.jsonl`, `data/<date>/report.json` and
`data/<date>/notes.json` to this repo's `main` branch, and the first step pulls them. The bulky
regenerable files (`games.json`, board PNGs, the built site) are git-ignored.
