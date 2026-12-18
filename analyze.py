#!/usr/bin/env python3
"""
analyze.py — fetch one day of chess.com blitz games and run Stockfish over every move.

Usage:
    python3 analyze.py              # yesterday (in the configured timezone)
    python3 analyze.py 2026-12-17   # a specific local date
    python3 analyze.py --time 0.15  # seconds of engine time per position (default 0.10)

Outputs (all under data/<date>/):
    games.json        raw games as returned by api.chess.com (for reproducibility)
    report.json       per-game, per-move evaluations plus day summary and chosen study boards
    boards/board_N.png  diagrams for the chosen positions (player's side at the bottom,
                        red arrow = move played, green arrow = engine's best move)
and appends/replaces one line for the date in data/history.jsonl.

Configuration lives in config.json next to this file (username, timezone, thresholds).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import chess
import chess.engine
import chess.pgn
import chess.svg
import requests

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CONFIG = json.loads((HERE / "config.json").read_text())

USERNAME: str = CONFIG["username"]
TZ = ZoneInfo(CONFIG["timezone"])
TIME_CLASS: str = CONFIG.get("time_class", "blitz")
LOW_CLOCK: float = CONFIG.get("low_clock_seconds", 20)        # "time trouble" threshold
MAX_BOARDS: int = CONFIG.get("max_boards", 5)
BOARDS_PER_GAME: int = CONFIG.get("max_boards_per_game", 2)
ENGINE_CMD = [str(HERE / "sf.sh")]
MATE_CP = 10000
CLAMP_CP = 1500          # evals are clamped to ±1500 before computing losses
PIECE_VALUE = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 300,
               chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 20000}
UA = {"User-Agent": f"chess-coach/1.0 (daily coaching report for {USERNAME})"}


# --------------------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def win_pct(cp: int) -> float:
    """Lichess-style expected score in percent from a centipawn eval."""
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def classify(wp_loss: float) -> str:
    if wp_loss >= 20:
        return "blunder"
    if wp_loss >= 10:
        return "mistake"
    if wp_loss >= 5:
        return "inaccuracy"
    return "ok"


class Eval:
    """Engine evaluation from the player's point of view. cp is clamped-free raw cp (mates mapped near ±MATE_CP)."""
    __slots__ = ("cp", "mate", "text")

    def __init__(self, cp: int, mate: int | None, text: str):
        self.cp, self.mate, self.text = cp, mate, text


def eval_of(board: chess.Board, info: dict | None, me: chess.Color) -> Eval:
    """Evaluation of `board` for `me`. Terminal positions are scored without the engine."""
    if board.is_checkmate():
        winner = not board.turn
        return Eval(MATE_CP, 0, "#") if winner == me else Eval(-MATE_CP, 0, "-#")
    if board.is_game_over() or info is None:
        return Eval(0, None, "0.0")
    s = info["score"].pov(me)
    if s.is_mate():
        m = s.mate()
        cp = MATE_CP - abs(m) if m > 0 else -MATE_CP + abs(m)
        return Eval(cp, m, f"M{m}" if m > 0 else f"-M{abs(m)}")
    cp = int(s.score())
    return Eval(cp, None, f"{cp / 100:+.1f}")


def clamp(cp: int) -> int:
    return max(-CLAMP_CP, min(CLAMP_CP, cp))


def parse_clock(comment: str) -> float | None:
    m = re.search(r"\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]", comment)
    if not m:
        return None
    h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mi * 60 + s


def parse_time_control(tc: str) -> tuple[int, int]:
    base, _, inc = tc.partition("+")
    try:
        return int(base), int(inc or 0)
    except ValueError:
        return 0, 0


def least_valuable_attacker(board: chess.Board, square: chess.Square, colour: chess.Color):
    attackers = board.attackers(colour, square)
    best = None
    for sq in attackers:
        p = board.piece_at(sq)
        if p is None:
            continue
        if best is None or PIECE_VALUE[p.piece_type] < PIECE_VALUE[best[1]]:
            best = (sq, p.piece_type)
    return best


def see(board: chess.Board, move: chess.Move) -> int:
    """Static exchange evaluation of a capture, in centipawns, for the side making `move`.
    Positive = the capture wins material after all sensible recaptures."""
    if not board.is_capture(move):
        return 0
    target = board.piece_at(move.to_square)
    if board.is_en_passant(move):
        gain = [PIECE_VALUE[chess.PAWN]]
    else:
        gain = [PIECE_VALUE[target.piece_type]]
    attacker = board.piece_at(move.from_square)
    b = board.copy(stack=False)
    b.push(move)
    occupant_value = PIECE_VALUE[attacker.piece_type]
    side = b.turn
    while True:
        lva = least_valuable_attacker(b, move.to_square, side)
        if lva is None:
            break
        sq, ptype = lva
        gain.append(occupant_value - gain[-1])
        occupant_value = PIECE_VALUE[ptype]
        cap = chess.Move(sq, move.to_square)
        # promotions on the capture square are rare in this context; treat as plain capture
        if not b.is_legal(cap):
            promo = chess.Move(sq, move.to_square, promotion=chess.QUEEN)
            if b.is_legal(promo):
                cap = promo
            else:
                break
        b.push(cap)
        side = b.turn
    # negamax back up the gain list
    while len(gain) > 1:
        gain[-2] = -max(-gain[-2], gain[-1])
        gain.pop()
    return gain[0]


def free_captures(board: chess.Board, min_gain: int = 200) -> list[chess.Move]:
    """Captures available to the side to move that win at least `min_gain` cp by SEE."""
    out = []
    for mv in board.legal_moves:
        if board.is_capture(mv) and see(board, mv) >= min_gain:
            out.append(mv)
    return out


def piece_name(board: chess.Board, square: chess.Square) -> str:
    p = board.piece_at(square)
    return chess.piece_name(p.piece_type) if p else "piece"


# --------------------------------------------------------------------------- fetch
def fetch_games(day: date) -> list[dict]:
    """All of the user's games (any time class) that ENDED on `day` in the local timezone."""
    months = set()
    for d in (day - timedelta(days=1), day, day + timedelta(days=1)):
        months.add((d.year, d.month))
    seen, games = set(), []
    for y, m in sorted(months):
        url = f"https://api.chess.com/pub/player/{USERNAME.lower()}/games/{y}/{m:02d}"
        r = requests.get(url, headers=UA, timeout=30)
        if r.status_code == 404:
            continue
        r.raise_for_status()
        for g in r.json().get("games", []):
            if g["url"] in seen:
                continue
            seen.add(g["url"])
            local = datetime.fromtimestamp(g["end_time"], TZ).date()
            if local == day:
                games.append(g)
    games.sort(key=lambda g: g["end_time"])
    return games


# --------------------------------------------------------------------------- analysis
def analyse_game(engine: chess.engine.SimpleEngine, g: dict, limit: chess.engine.Limit) -> dict:
    pgn = chess.pgn.read_game(StringIO(g["pgn"]))
    me_white = g["white"]["username"].lower() == USERNAME.lower()
    me = chess.WHITE if me_white else chess.BLACK
    opp = g["black"] if me_white else g["white"]
    mine = g["white"] if me_white else g["black"]
    base, inc = parse_time_control(g.get("time_control", "0"))

    my_result = mine["result"]
    if my_result == "win":
        result = "W"
    elif my_result in ("agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"):
        result = "D"
    else:
        result = "L"

    board = pgn.board()
    info = engine.analyse(board, limit) if not board.is_game_over() else None
    moves = []
    my_clock_prev = base
    last_my_clock = base
    for node in pgn.mainline():
        mv = node.move
        mover = board.turn
        san = board.san(mv)
        is_me = mover == me
        best_mv = info["pv"][0] if info and info.get("pv") else None
        best_san = board.san(best_mv) if best_mv else None
        ev_before = eval_of(board, info, me)
        clock = parse_clock(node.comment or "")

        entry = {
            "ply": board.ply() + 1,
            "move_no": board.fullmove_number,
            "colour": "white" if mover == chess.WHITE else "black",
            "me": is_me,
            "san": san,
            "uci": mv.uci(),
            "fen_before": board.fen(),
            "clock": clock,
            "eval_before": ev_before.text,
        }
        if is_me:
            # tactical context in the position BEFORE the move
            fc = free_captures(board)
            entry["best"] = best_san
            entry["best_is_free_capture"] = bool(best_mv and best_mv in fc)
            entry["played_is_free_capture"] = mv in fc
            entry["free_captures_available"] = [board.san(m) for m in fc]
            pv = []
            b2 = board.copy()
            for pm in (info.get("pv", []) if info else [])[:6]:
                pv.append(b2.san(pm))
                b2.push(pm)
            entry["best_line"] = pv
            if clock is not None:
                entry["move_time"] = round(my_clock_prev - clock + inc, 1)
                my_clock_prev = clock
                last_my_clock = clock

        board.push(mv)
        info = engine.analyse(board, limit) if not board.is_game_over() else None
        ev_after = eval_of(board, info, me)
        entry["eval_after"] = ev_after.text

        if is_me:
            cp_b = clamp(ev_before.cp)
            cp_a = clamp(ev_after.cp)
            wp_loss = max(0.0, win_pct(cp_b) - win_pct(cp_a))
            entry["cp_before"] = cp_b
            entry["cp_after"] = cp_a
            entry["cp_loss"] = max(0, cp_b - cp_a)
            entry["wp_loss"] = round(wp_loss, 1)
            entry["class"] = classify(wp_loss)
            tags = []
            had_mate = ev_before.mate is not None and ev_before.cp > 0        # I had a forced mate
            have_mate = ev_after.mate is not None and ev_after.cp > 0         # I still do (or just delivered it)
            was_lost = ev_before.mate is not None and ev_before.cp < 0        # opponent already had forced mate
            now_lost = ev_after.mate is not None and ev_after.cp < 0
            if had_mate and not have_mate:
                tags.append("missed_mate")
            if now_lost and not was_lost:
                tags.append("allowed_mate")
            # hung piece: opponent's best reply is a capture of a non-pawn that wins material by SEE
            reply = info["pv"][0] if info and info.get("pv") else None
            if reply and board.is_capture(reply) and entry["class"] in ("blunder", "mistake"):
                victim = board.piece_at(reply.to_square)
                if victim and victim.piece_type != chess.PAWN and see(board, reply) >= 200:
                    tags.append("hung_piece")
                    entry["hung"] = {"piece": chess.piece_name(victim.piece_type),
                                     "square": chess.square_name(reply.to_square),
                                     "captured_by": board.san(reply)}
            if entry["best_is_free_capture"] and not entry["played_is_free_capture"] and entry["class"] != "ok":
                tags.append("missed_free_piece")
            if clock is not None and clock < LOW_CLOCK:
                tags.append("low_clock")
            entry["tags"] = tags
        moves.append(entry)

    my_moves = [m for m in moves if m["me"]]
    counts = {
        "blunders": sum(m["class"] == "blunder" for m in my_moves),
        "mistakes": sum(m["class"] == "mistake" for m in my_moves),
        "inaccuracies": sum(m["class"] == "inaccuracy" for m in my_moves),
        "blunders_under_20s": sum(m["class"] == "blunder" and "low_clock" in m["tags"] for m in my_moves),
        "hung_pieces": sum("hung_piece" in m["tags"] for m in my_moves),
        "missed_free_pieces": sum("missed_free_piece" in m["tags"] for m in my_moves),
        "allowed_mates": sum("allowed_mate" in m["tags"] for m in my_moves),
        "missed_mates": sum("missed_mate" in m["tags"] for m in my_moves),
        "avg_cpl": round(sum(m["cp_loss"] for m in my_moves) / max(1, len(my_moves)), 1),
        "moves": len(my_moves),
    }
    clocks = [m["clock"] for m in my_moves if m["clock"] is not None]
    eco = g.get("eco", "")
    opening = eco.rsplit("/", 1)[-1].replace("-", " ") if eco else ""
    return {
        "url": g["url"],
        "end_time": g["end_time"],
        "end_local": datetime.fromtimestamp(g["end_time"], TZ).strftime("%H:%M"),
        "time_control": g.get("time_control"),
        "colour": "white" if me_white else "black",
        "result": result,
        "result_detail": my_result if result != "W" else opp["result"],
        "termination": pgn.headers.get("Termination", ""),
        "opponent": opp["username"],
        "opponent_rating": opp["rating"],
        "my_rating": mine["rating"],
        "opening": opening,
        "eco": pgn.headers.get("ECO", ""),
        "plies": len(moves),
        "min_clock": min(clocks) if clocks else None,
        "final_clock": clocks[-1] if clocks else None,
        "time_trouble": bool(clocks) and min(clocks) < LOW_CLOCK,
        "counts": counts,
        "moves": moves,
    }


def choose_boards(games: list[dict]) -> list[dict]:
    """Pick the most instructive positions: biggest win-probability drops, spread across games."""
    cands = []
    for gi, g in enumerate(games):
        for m in g["moves"]:
            if m["me"] and m["class"] in ("blunder", "mistake"):
                # weight pieces hung and mates higher so the boards show concrete lessons
                weight = m["wp_loss"] + (10 if "hung_piece" in m["tags"] or "missed_free_piece" in m["tags"] else 0) \
                         + (10 if "allowed_mate" in m["tags"] or "missed_mate" in m["tags"] else 0)
                cands.append((weight, gi, m))
    cands.sort(key=lambda t: -t[0])
    chosen, per_game = [], {}
    for weight, gi, m in cands:
        if per_game.get(gi, 0) >= BOARDS_PER_GAME:
            continue
        per_game[gi] = per_game.get(gi, 0) + 1
        chosen.append((gi, m))
        if len(chosen) >= MAX_BOARDS:
            break
    # present them in game order, then move order
    chosen.sort(key=lambda t: (t[0], t[1]["ply"]))
    boards = []
    for i, (gi, m) in enumerate(chosen, 1):
        g = games[gi]
        boards.append({
            "image": f"board_{i}.png",
            "game_index": gi + 1,
            "game_url": g["url"],
            "opponent": g["opponent"],
            "colour": g["colour"],
            "move_no": m["move_no"],
            "fen": m["fen_before"],
            "played": m["san"],
            "played_uci": m["uci"],
            "best": m["best"],
            "best_line": m["best_line"],
            "eval_before": m["eval_before"],
            "eval_after": m["eval_after"],
            "wp_loss": m["wp_loss"],
            "clock": m["clock"],
            "tags": m["tags"],
            "hung": m.get("hung"),
            "free_captures_available": m["free_captures_available"],
        })
    return boards


def render_board(b: dict, out: Path) -> None:
    import cairosvg
    board = chess.Board(b["fen"])
    played = chess.Move.from_uci(b["played_uci"])
    arrows = [chess.svg.Arrow(played.from_square, played.to_square, color="#d64545")]
    try:
        best = board.parse_san(b["best"]) if b["best"] else None
        if best and best != played:
            arrows.append(chess.svg.Arrow(best.from_square, best.to_square, color="#2e9e5b"))
    except ValueError:
        pass
    svg = chess.svg.board(board, orientation=chess.WHITE if b["colour"] == "white" else chess.BLACK,
                          arrows=arrows, size=480, coordinates=True)
    cairosvg.svg2png(bytestring=svg.encode(), write_to=str(out))


def summarise(day: date, games: list[dict], prev_rating: int | None) -> dict:
    seq = "".join(g["result"] for g in games)
    longest = max((len(s) for s in re.findall(r"L+", seq)), default=0)
    by_colour = {}
    for c in ("white", "black"):
        gs = [g for g in games if g["colour"] == c]
        by_colour[c] = {"games": len(gs), "wins": sum(g["result"] == "W" for g in gs),
                        "losses": sum(g["result"] == "L" for g in gs), "draws": sum(g["result"] == "D" for g in gs)}
    tot = lambda k: sum(g["counts"][k] for g in games)
    my_moves = sum(g["counts"]["moves"] for g in games)
    ratings = [g["my_rating"] for g in games]
    start = prev_rating if prev_rating is not None else ratings[0]
    gaps = [games[i + 1]["end_time"] - games[i]["end_time"] for i in range(len(games) - 1)]
    return {
        "games": len(games),
        "wins": seq.count("W"), "losses": seq.count("L"), "draws": seq.count("D"),
        "sequence": seq,
        "longest_loss_streak": longest,
        "by_colour": by_colour,
        "rating": {"start": start, "end": ratings[-1], "delta": ratings[-1] - start, "path": ratings,
                   "start_is_estimate": prev_rating is None},
        "blunders": tot("blunders"), "mistakes": tot("mistakes"), "inaccuracies": tot("inaccuracies"),
        "blunders_under_20s": tot("blunders_under_20s"),
        "hung_pieces": tot("hung_pieces"), "missed_free_pieces": tot("missed_free_pieces"),
        "allowed_mates": tot("allowed_mates"), "missed_mates": tot("missed_mates"),
        "blunders_per_game": round(tot("blunders") / len(games), 2),
        "avg_cpl": round(sum(g["counts"]["avg_cpl"] * g["counts"]["moves"] for g in games) / max(1, my_moves), 1),
        "time_trouble_games": sum(g["time_trouble"] for g in games),
        "time_trouble_share": round(sum(g["time_trouble"] for g in games) / len(games), 2),
        "lost_on_time": sum(g["result"] == "L" and g["result_detail"] == "timeout" for g in games),
        "session_first": games[0]["end_local"], "session_last": games[-1]["end_local"],
        "max_gap_minutes": round(max(gaps) / 60) if gaps else 0,
        "my_moves": my_moves,
    }


def history_line(day: date, s: dict) -> dict:
    wr = lambda c: round(s["by_colour"][c]["wins"] / s["by_colour"][c]["games"], 2) if s["by_colour"][c]["games"] else None
    return {
        "date": day.isoformat(), "games": s["games"], "wins": s["wins"], "losses": s["losses"], "draws": s["draws"],
        "sequence": s["sequence"], "rating_start": s["rating"]["start"], "rating_end": s["rating"]["end"],
        "blunders": s["blunders"], "blunders_per_game": s["blunders_per_game"],
        "blunders_under_20s": s["blunders_under_20s"],
        "hung_pieces": s["hung_pieces"], "missed_free_pieces": s["missed_free_pieces"],
        "allowed_mates": s["allowed_mates"], "missed_mates": s["missed_mates"],
        "avg_cpl": s["avg_cpl"], "time_trouble_share": s["time_trouble_share"],
        "longest_loss_streak": s["longest_loss_streak"],
        "white_win_rate": wr("white"), "black_win_rate": wr("black"),
    }


def read_history() -> list[dict]:
    p = DATA / "history.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def write_history(lines: list[dict]) -> None:
    DATA.mkdir(exist_ok=True)
    lines.sort(key=lambda l: l["date"])
    (DATA / "history.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?", help="local date YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--time", type=float, default=0.10, help="engine seconds per position")
    ap.add_argument("--depth", type=int, default=22, help="engine depth cap per position")
    args = ap.parse_args()

    day = date.fromisoformat(args.date) if args.date else (datetime.now(TZ).date() - timedelta(days=1))
    out = DATA / day.isoformat()
    log(f"[analyze] {USERNAME} {TIME_CLASS} games for {day} ({CONFIG['timezone']})")

    raw = fetch_games(day)
    games_raw = [g for g in raw if g.get("time_class") == TIME_CLASS and g.get("rules", "chess") == "chess"]
    log(f"[analyze] fetched {len(raw)} games that day, {len(games_raw)} {TIME_CLASS}")
    if not games_raw:
        print(f"0 games: no {TIME_CLASS} games found for {day}")
        return 0

    out.mkdir(parents=True, exist_ok=True)
    (out / "boards").mkdir(exist_ok=True)
    (out / "games.json").write_text(json.dumps(games_raw, indent=1))

    engine = chess.engine.SimpleEngine.popen_uci(ENGINE_CMD)
    try:
        engine.configure({"Threads": max(1, min(4, (os.cpu_count() or 1))), "Hash": 64})
    except chess.engine.EngineError:
        pass
    limit = chess.engine.Limit(time=args.time, depth=args.depth)
    games = []
    t0 = time.time()
    try:
        for i, g in enumerate(games_raw, 1):
            t = time.time()
            games.append(analyse_game(engine, g, limit))
            c = games[-1]["counts"]
            log(f"[analyze] game {i}/{len(games_raw)} {games[-1]['colour']:5s} {games[-1]['result']} vs {games[-1]['opponent']:<18s} "
                f"blunders={c['blunders']} hung={c['hung_pieces']} missed_free={c['missed_free_pieces']} ({time.time() - t:.1f}s)")
    finally:
        engine.quit()

    history = read_history()
    prev = [h for h in history if h["date"] < day.isoformat()]
    prev_rating = prev[-1]["rating_end"] if prev else None
    summary = summarise(day, games, prev_rating)
    boards = choose_boards(games)
    for b in boards:
        render_board(b, out / "boards" / b["image"])

    report = {
        "date": day.isoformat(), "username": USERNAME, "timezone": CONFIG["timezone"], "time_class": TIME_CLASS,
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "engine": {"name": "Stockfish 19 (WASM, npm stockfish)", "time_per_position": args.time, "depth_cap": args.depth,
                   "low_clock_seconds": LOW_CLOCK},
        "summary": summary, "boards": boards, "games": games,
    }
    (out / "report.json").write_text(json.dumps(report, indent=1))

    history = [h for h in history if h["date"] != day.isoformat()] + [history_line(day, summary)]
    write_history(history)

    s = summary
    print(f"{s['games']} games  {s['wins']}-{s['losses']}-{s['draws']}  rating {s['rating']['start']}->{s['rating']['end']} "
          f"({s['rating']['delta']:+d})  blunders={s['blunders']} (under {LOW_CLOCK:.0f}s: {s['blunders_under_20s']})  "
          f"hung={s['hung_pieces']} missed_free={s['missed_free_pieces']}  boards={len(boards)}  "
          f"wrote {out / 'report.json'}  ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
