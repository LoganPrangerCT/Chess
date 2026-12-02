"""Saved games, review jobs, imports, and training workflows."""
from concurrent.futures import Future, ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Event, Lock, Thread
import hashlib
import json
import sys
import time

import chess
import chess.engine
import chess.pgn

from chess_core import build_board, position
from coach_lessons import lesson_feedback, lesson_line, reply_feedback
from engine import LEELA, terminal_row
from game_review import ArchivedGame, archive_page, replay_nodes
from grading import grade_move
from maia_engine import MAIA, available as maia_available
from rating import MAIA_RATINGS, rating_profile
from review_engine import review_game

ROOT = Path(__file__).resolve().parent
_REVIEW_TTL = 24 * 60 * 60
_REVIEW_CACHE_VERSION = 2  # Bump when review output or grading changes.
_REVIEW_LOCK = Lock()
_REVIEWS_RUNNING = {}


def _nodes_from_uci_list(uci_moves):
    game = chess.pgn.Game()
    node = game
    board = chess.Board()
    for uci in uci_moves:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise ValueError("Invalid move sequence for review.")
        board.push(move)
        node = node.add_variation(move)
    return (game, *game.mainline())


def _parse_elo_header(value):
    try:
        elo = int(value)
        return elo if 100 <= elo <= 4000 else None
    except (TypeError, ValueError):
        return None


def full_review(data):
    recorded_ratings = {"white": None, "black": None}
    bot_info = None
    if isinstance(data.get("moves"), list):
        nodes = _nodes_from_uci_list(data["moves"])
        white = data.get("white", "White")
        black = data.get("black", "Black")
        title = data.get("title") or f"{white} vs {black}"
        result = data.get("result") or "*"
        flipped = bool(data.get("flipped"))
        player_color = data.get("player_color")
        if data.get("bot_rating") is not None and player_color in {"white", "black"}:
            bot_side = "black" if player_color == "white" else "white"
            level = rating_profile(data["bot_rating"]).rating
            bot_info = {"side": bot_side, "level": level or "max"}
    else:
        game = ArchivedGame(
            pgn=data["pgn"],
            white=data.get("white", "White"),
            black=data.get("black", "Black"),
            result=data.get("result", "*"),
            time_class=data.get("time_class", ""),
            ended=int(data.get("ended", 0)),
            player=data.get("player", ""),
        )
        nodes = replay_nodes(game)
        white = game.white
        black = game.black
        title = game.title
        flipped = bool(data.get("flipped", game.black.lower() == game.player))
        headers = nodes[0].headers
        result = data.get("result") or headers.get("Result", "*")
        recorded_ratings["white"] = _parse_elo_header(headers.get("WhiteElo"))
        recorded_ratings["black"] = _parse_elo_header(headers.get("BlackElo"))

    reviewed = _cached_review(nodes, recorded_draw=result == "1/2-1/2")

    # Every reviewed game is saved, and the player's mistakes become puzzles.
    try:
        if isinstance(data.get("moves"), list):
            player_color = data.get("player_color")
            key = data.get("game_key") or f"bot-{abs(hash(' '.join(data['moves'])))}"
            source, meta = "bot", {"bot_rating": data.get("bot_rating"), "time_control": data.get("time_control"),
                                   "times": data.get("times")}
        else:
            player = (data.get("player") or "").lower()
            player_color = "white" if white.lower() == player else "black" if black.lower() == player else None
            key = "cc-" + _game_hash(data["pgn"])
            source, meta = "chesscom", {"pgn": data["pgn"], "time_class": data.get("time_class"),
                                        "ratings": recorded_ratings}
        persist_review(key, source, white, black, result, player_color, nodes, meta, reviewed)
    except Exception as exc:
        print(f"Could not save reviewed game: {exc}", file=sys.stderr)

    payload = {
        "title": title,
        "white": white,
        "black": black,
        "result": result,
        "flipped": flipped,
        "recorded_ratings": recorded_ratings,
        "bot": bot_info,
        "summary": reviewed["summary"],
        "moves": reviewed["moves"],
    }
    if data.get("include_nodes"):
        payload["nodes"] = [
            {
                "position": position(node.board()),
                "played": nodes[i + 1].move.uci() if i + 1 < len(nodes) else None,
                "san": node.san() if i else None,
            }
            for i, node in enumerate(nodes)
        ]
    return payload


# ---------------------------------------------------------------------------
# Review extras, saved games, background analysis
# ---------------------------------------------------------------------------

_STORE = None
_STORE_LOCK = Lock()
WORKER_WAKE = Event()
WORKER_FAILURES = {}
WORKER_STATE = {"status": "idle", "current": None, "done": 0}
META_THEMES = {"short", "long", "veryLong", "oneMove", "crushing", "advantage", "equality", "master",
               "masterVsMaster", "superGM", "middlegame", "opening", "endgame", "mix", "playerGames"}
IMPORT_STATE = {"status": "idle", "phase": None, "done": 0, "total": 0, "kept": 0, "error": None}


def store():
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            from puzzles import PuzzleStore
            _STORE = PuzzleStore()
        return _STORE


def load_book():
    try:
        from openings import BOOK
        BOOK.is_book(chess.Board())  # force load
        return BOOK
    except Exception as exc:
        print(f"Opening book unavailable: {exc}", file=sys.stderr)
        return None


def _game_hash(text):
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


def review_extras(nodes, *, chunked=False):
    """Maia move probabilities and tablebase verdicts, gathered outside the Leela lock."""
    boards = [node.board() for node in nodes]
    maia_policies = None
    if maia_available():
        try:
            if chunked:  # background work: release the Maia net between ratings so bot moves stay snappy
                maia_policies = {}
                for rating in MAIA_RATINGS:
                    maia_policies.update(MAIA.policies_for_game(boards, (rating,)))
            else:
                maia_policies = MAIA.policies_for_game(boards)
        except Exception as exc:
            print(f"Maia unavailable: {exc}", file=sys.stderr)
            maia_policies = None
    tb = {}
    for i, board in enumerate(boards[:-1]):
        verdict = tablebase_verdict(board, nodes[i + 1].move)
        if verdict:
            tb[i] = verdict
    return maia_policies, tb


def _analyze_review(nodes, *, background=False, recorded_draw=False):
    with ThreadPoolExecutor(max_workers=1) as workers:
        extras = workers.submit(review_extras, nodes, chunked=True)
        return review_game(nodes, search=LEELA, background=background, recorded_draw=recorded_draw,
                           book=load_book(), load_extras=extras.result)


def _cached_review(nodes, *, background=False, recorded_draw=False):
    board = nodes[0].board()
    identity = [_REVIEW_CACHE_VERSION, board.uci_variant, board.chess960, board.fen(), recorded_draw,
                [node.move.uci() for node in nodes[1:]]]
    key = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    with _REVIEW_LOCK:
        try:
            cached = store().get_cached_review(key)
            if cached is not None:
                return cached
        except Exception as exc:
            print(f"Could not read review cache: {exc}", file=sys.stderr)
        pending = _REVIEWS_RUNNING.get(key)
        if pending is None:
            current = _REVIEWS_RUNNING[key] = Future()
    if pending is not None:
        return pending.result()

    try:
        reviewed = _analyze_review(nodes, background=background, recorded_draw=recorded_draw)
        try:
            store().cache_review(key, reviewed, _REVIEW_TTL)
        except Exception as exc:
            print(f"Could not write review cache: {exc}", file=sys.stderr)
        current.set_result(reviewed)
        return reviewed
    except BaseException as exc:
        current.set_exception(exc)
        raise
    finally:
        with _REVIEW_LOCK:
            del _REVIEWS_RUNNING[key]


def tablebase_verdict(board, move):
    try:
        from tablebase import judge_move
        return judge_move(board, move.uci())
    except Exception as exc:
        print(f"Tablebase unavailable: {exc}", file=sys.stderr)
        return None


def persist_review(key, source, white, black, result, player_color, nodes, meta, reviewed, *, game_id=None):
    """Save a reviewed game and its puzzles.

    With ``game_id`` (background worker) the stored game is not rewritten: if it changed
    while we were reviewing (more moves, a new result), the stale review is dropped and the
    game stays queued for a fresh pass.
    """
    db = store()
    moves = [node.move.uci() for node in nodes[1:]]
    if game_id is None:
        game_id = db.save_game(key, source=source, white=white, black=black, result=result,
                               player_color=player_color, moves=moves, start_fen=nodes[0].board().fen(), meta=meta)
    estimate = (reviewed["summary"].get("estimate") or {}).get(player_color) if player_color else None
    fens = [node.board().fen() for node in nodes] if player_color else ()
    recorded = {key: reviewed["summary"].get(key) for key in ("estimate", "accuracy", "opening")}
    if db.complete_review(game_id, moves, result, reviewed["moves"], fens, player_color,
                          estimate["rating"] if estimate else None, recorded):
        return game_id
    return None


def _review_saved_game(game):
    meta = game.get("meta") or {}
    if meta.get("pgn"):
        parsed = chess.pgn.read_game(StringIO(meta["pgn"]))
        if parsed is None:
            raise ValueError("Saved PGN could not be parsed.")
        nodes = (parsed, *parsed.mainline())
    else:
        nodes = _nodes_from_uci_list(game["moves"])
    if len(nodes) < 2:
        store().mark_reviewed(game["id"], None)
        return
    reviewed = _cached_review(nodes, background=True, recorded_draw=game.get("result") == "1/2-1/2")
    persist_review(game["key"], game["source"], game["white"], game["black"], game["result"],
                   game.get("player_color"), nodes, meta, reviewed, game_id=game["id"])


def review_worker():
    """Turns every saved game into puzzles in the background."""
    time.sleep(8)
    while True:
        WORKER_WAKE.wait(timeout=30)
        WORKER_WAKE.clear()
        while True:
            try:
                pending = store().unreviewed_games(limit=1)
            except Exception as exc:
                print(f"Game store unavailable: {exc}", file=sys.stderr)
                break
            if not pending:
                break
            game = pending[0]
            WORKER_STATE.update(status="analyzing", current=f"{game['white']} vs {game['black']}")
            try:
                _review_saved_game(game)
                WORKER_STATE["done"] += 1
                WORKER_FAILURES.pop(game["id"], None)
            except (chess.engine.EngineError, chess.engine.EngineTerminatedError, TimeoutError, RuntimeError, OSError) as exc:
                failures = WORKER_FAILURES.get(game["id"], 0) + 1
                WORKER_FAILURES[game["id"]] = failures
                print(f"Background review of game {game.get('id')} failed ({failures}/3): {exc}", file=sys.stderr)
                if failures >= 3:
                    try:
                        store().mark_reviewed(game["id"], {"error": str(exc)})
                    except Exception:
                        pass
                time.sleep(min(60, 5 * failures))
                break  # back off; the game stays queued
            except Exception as exc:
                print(f"Background review failed for game {game.get('id')}: {exc}", file=sys.stderr)
                try:
                    store().mark_reviewed(game["id"], {"error": str(exc)})
                except Exception:
                    pass
            time.sleep(0.5)
        WORKER_STATE.update(status="idle", current=None)


def save_game(data):
    moves = data.get("moves")
    if not isinstance(moves, list) or not moves:
        raise ValueError("Nothing to save yet.")
    build_board({"moves": moves})
    player_color = data.get("player_color") if data.get("player_color") in ("white", "black") else None
    meta = {k: data.get(k) for k in ("bot_rating", "time_control", "times", "style")}
    game_id = store().save_game(str(data.get("key") or f"bot-{time.time_ns()}")[:80], source="bot",
                                white=str(data.get("white", "White"))[:60], black=str(data.get("black", "Black"))[:60],
                                result=str(data.get("result", "*"))[:8], player_color=player_color, moves=moves,
                                played_at=int(time.time()), meta=meta)
    WORKER_WAKE.set()
    return {"id": game_id}


def bot_games(limit=30):
    """Saved Play Bot games, newest first, with what the review endpoint needs to reopen them."""
    games = []
    for game in store().recent_games(limit, source="bot"):
        meta = game.get("meta") or {}
        estimate = game.get("estimate") or {}
        accuracy = (estimate.get("accuracy") or {}).get(game["player_color"]) if game["player_color"] else None
        games.append({
            "key": game["key"], "white": game["white"], "black": game["black"], "result": game["result"],
            "player_color": game["player_color"], "moves": game["moves"], "played_at": game["played_at"],
            "bot_rating": meta.get("bot_rating"), "time_control": meta.get("time_control"),
            "times": meta.get("times") or [], "accuracy": accuracy, "reviewed": game["reviewed"],
        })
    return {"games": games}


def puzzle_payload(puzzle):
    if not puzzle:
        return None
    board = chess.Board(puzzle["fen"])
    start = position(board)
    setup = None
    if puzzle.get("setup_move"):
        move = chess.Move.from_uci(puzzle["setup_move"])
        setup = {"move": puzzle["setup_move"], "san": board.san(move)}
        board.push(move)
    return {**puzzle, "start": start, "setup": setup, "position": position(board),
            "color": "white" if board.turn else "black"}


def puzzles_overview(_data=None):
    db = store()
    stats = db.stats()
    return {
        "stats": stats,
        "weak": [item for item in db.weak_themes(limit=16) if item["theme"] not in META_THEMES][:6],
        "import": dict(IMPORT_STATE),
        "worker": dict(WORKER_STATE),
        "maia": maia_available(),
        "lichess_file": (ROOT / "data" / "lichess_db_puzzle.csv.zst").exists(),
    }


def next_puzzle(data):
    mode = data.get("mode", "adaptive")
    if mode not in ("adaptive", "mine", "theme", "rush", "due"):
        raise ValueError("Unknown puzzle mode.")
    exclude = [str(x) for x in data.get("exclude", [])][-200:]
    puzzle = store().next_puzzle(mode, theme=data.get("theme"), exclude=exclude,
                                 rush_index=int(data.get("rush_index") or 0))
    return {"puzzle": puzzle_payload(puzzle)}


def puzzle_result(data):
    if data.get("id") == "RUSH":  # end-of-rush score only
        db = store()
        best = max(int(db.get_profile("rush_best", 0) or 0), int(data.get("rush_score") or 0))
        db.set_profile("rush_best", best)
        return {"rush_best": best}
    result = store().record_result(str(data["id"]), bool(data.get("success")), rated=bool(data.get("rated", True)),
                                   time_ms=data.get("time_ms"), mode=data.get("mode"), themes=data.get("themes"))
    if data.get("mode") == "rush" and data.get("rush_score") is not None:
        db = store()
        if int(data["rush_score"]) > int(db.get_profile("rush_best", 0) or 0):
            db.set_profile("rush_best", int(data["rush_score"]))
    return result


def puzzle_check(data, *, search=LEELA):
    """Grade alternatives against the puzzle's stored solution."""
    board = chess.Board(data["fen"])
    move = chess.Move.from_uci(data["move"])
    best = chess.Move.from_uci(data["best"])
    if move not in board.legal_moves or best not in board.legal_moves:
        raise ValueError("Illegal move.")
    after = board.copy(stack=False)
    after.push(move)
    mates = after.is_checkmate()
    if move == best or mates:
        # A stored solution or immediate mate needs no engine search.
        played = terminal_row(board.turn if mates else None)
        best_row = {**played, "pv": [best]}
        grade = grade_move(board, move, [best_row], played)
        return {"ok": True, "loss": 0, "grade": grade.as_dict()}

    best_row = search.score_move(board, best, "insight")
    played = search.score_move(board, move, "insight")
    if not best_row.get("score") or not played.get("score"):
        raise chess.engine.EngineError("Leela did not score the puzzle move.")
    best_row = {**best_row, "pv": best_row.get("pv") or [best]}
    grade = grade_move(board, move, [best_row], played, tablebase=tablebase_verdict(board, move))
    payload = grade.as_dict()
    replies = played.get("pv", ())
    reply = replies[1].uci() if len(replies) > 1 and replies[0] == move else None
    mate = played["score"].pov(not board.turn).mate()
    return {"ok": grade.classification in {"best", "excellent", "great", "brilliant"},
            "loss": payload["win_loss"], "best_san": board.san(best), "grade": payload,
            "reply": reply, "mate_in": mate if mate and mate > 0 else None}


def coach_next(data):
    from puzzles import COACH_THEMES

    theme = data.get("theme")
    if theme is not None and theme not in COACH_THEMES:
        raise ValueError("Unknown practice pattern.")
    game_key = data.get("game_key")
    if game_key is not None and (not isinstance(game_key, str) or len(game_key) > 80):
        raise ValueError("Invalid saved game.")
    puzzle, progress, matched = store().coach_queue(theme, game_key, fresh=data.get("fresh") is True)
    lesson = None
    if puzzle:
        payload = puzzle_payload(puzzle)
        lesson = {key: payload[key] for key in ("id", "position", "color", "title", "source", "due")}
        if puzzle["source"] == "lichess":
            lesson["title"] = "Related practice position"
        lesson["theme"] = matched or next((motif for motif in COACH_THEMES if motif in puzzle["themes"]), None)
    return {"lesson": lesson, "progress": progress}


def coach_answer(data, *, search=LEELA):
    db = store()
    puzzle = db.get_puzzle(str(data["id"]))
    if not puzzle or puzzle["source"] not in {"game", "lichess", "coach"}:
        raise ValueError("This practice position is unavailable.")
    board = chess.Board(puzzle["fen"])
    if puzzle["setup_move"]:
        board.push_uci(puzzle["setup_move"])
    best = puzzle["solution"][0]
    meta = puzzle["meta"]
    if puzzle["source"] == "game" and "line" not in meta:
        # Older reviews saved only the first move. Reconstruct a continuation when Leela is available.
        try:
            row = search.score_move(board, board.parse_uci(best), "insight")
            if row.get("pv") and row["pv"][0].uci() == best:
                meta["line"] = [move.uci() for move in row["pv"][:8]]
            if meta.get("played"):
                past = board.copy(stack=False)
                past.push_uci(meta["played"])
                replies = search.lines(past, "insight_reply", multipv=1)
                if replies:
                    meta["reply"] = replies[0]["pv"][0].uci()
                    mate = replies[0]["score"].pov(past.turn).mate()
                    if mate and mate > 0:
                        meta["mate_in"] = mate
        except (chess.engine.EngineError, RuntimeError, TimeoutError) as exc:
            print(f"Older coach line unavailable: {exc}", file=sys.stderr)
        if "line" in meta:
            db.save_coach_metadata(puzzle["id"], meta)
    line = lesson_line(board, puzzle)
    step = data.get("step", 0)
    if type(step) is not int or step < 0 or step % 2 or step >= len(line):
        raise ValueError("Invalid step in the practice line.")
    game_test = data.get("game_test") is True
    if game_test and step:
        raise ValueError("A practice game tests the opening decision.")
    cursor = board.copy(stack=False)
    for item in line[:step]:
        cursor.push_uci(item["move"])
    move = cursor.parse_uci(data["move"]) if data.get("move") else None
    if move is not None and not move:
        raise ValueError("Choose a legal move.")
    expected = line[step]["move"]
    result = puzzle_check({"fen": cursor.fen(), "move": move.uci(), "best": expected}, search=search) if move else {}
    accepted = bool(result.get("ok"))
    san = cursor.san(move) if move else None
    correction = reply_feedback(cursor, move, result.get("reply"), result.get("mate_in")) if move and not accepted else ""
    if move and not accepted and not data.get("retry") and not game_test:
        db.record_result(puzzle["id"], False, rated=False, mode="coach")
        hint = expected[:2]
        piece = chess.piece_name(cursor.piece_type_at(chess.parse_square(hint)))
        return {"state": "retry", "hint": hint, "message": correction or f"{san} misses the idea.",
                "repeated": step == 0 and move.uci() == meta.get("played"),
                "prompt": f"Try moving the {piece} on {hint}."}
    if accepted and move.uci() == expected and step + 2 < len(line) and not game_test:
        return {"state": "continue", "step": step + 2, "reply": line[step + 1], "attempted": san}
    feedback = lesson_feedback(board, puzzle, move if step == 0 else None, accepted and step == 0, line)
    if correction:
        feedback["insight"] = correction + " " + feedback["insight"]
    clean = accepted and not data.get("assisted") and not data.get("retry")
    schedule = db.record_result(puzzle["id"], clean, rated=False, mode="coach")
    return {**feedback, "state": "done", "accepted": accepted, "clean": clean, "attempted": san,
            "next_due": schedule["next_due"], "played": puzzle["meta"].get("played_san")}


def _run_lichess_import():
    from puzzles import download_lichess
    dest = ROOT / "data" / "lichess_db_puzzle.csv.zst"
    try:
        if not dest.exists():
            IMPORT_STATE.update(status="running", phase="download", done=0, total=0, error=None)
            download_lichess(dest, progress=lambda done, total: IMPORT_STATE.update(done=done, total=total or 0))
        IMPORT_STATE.update(status="running", phase="import", done=0, total=dest.stat().st_size, kept=0)
        count = store().import_lichess(
            dest, progress=lambda done, total, kept: IMPORT_STATE.update(done=done, total=total, kept=kept))
        IMPORT_STATE.update(status="done", phase=None, kept=count)
    except Exception as exc:
        IMPORT_STATE.update(status="error", error=str(exc))


def import_lichess(_data):
    if IMPORT_STATE["status"] != "running":
        IMPORT_STATE.update(status="running", phase="starting", error=None)
        Thread(target=_run_lichess_import, daemon=True).start()
    return dict(IMPORT_STATE)


def import_chesscom(data):
    username = str(data.get("username", "")).strip()
    count = max(1, min(50, int(data.get("count") or 20)))
    games, _remaining = archive_page(username)
    db = store()
    added = 0
    for game in games[:count]:
        player = game.player.lower()
        color = "white" if game.white.lower() == player else "black" if game.black.lower() == player else None
        try:
            parsed = chess.pgn.read_game(StringIO(game.pgn))
            moves = [m.uci() for m in parsed.mainline_moves()] if parsed else []
        except Exception:
            moves = []
        if not moves:
            continue
        db.save_game("cc-" + _game_hash(game.pgn), source="chesscom", white=game.white, black=game.black,
                     result=game.result, player_color=color, moves=moves, played_at=game.ended,
                     meta={"pgn": game.pgn, "time_class": game.time_class})
        added += 1
    db.set_profile("chesscom_user", username)
    WORKER_WAKE.set()
    return {"queued": added, "games": db.game_stats()}


def opening_families(_data=None):
    book = load_book()
    if book is None:
        raise RuntimeError("The opening book could not be loaded.")
    return {"families": book.families()}


def opening_drill(data):
    book = load_book()
    path = [str(m) for m in data.get("path", [])]
    color = "black" if data.get("color") == "black" else "white"
    drill = book.drill(str(data["family"]), path, color)
    board = chess.Board()
    sans = []
    for uci in path:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise ValueError("Invalid drill path.")
        sans.append(board.san(move))
        board.push(move)
    return {**drill, "position": position(board), "sans": sans}
