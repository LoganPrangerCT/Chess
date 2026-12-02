"""Whole-game review from Leela lines and shared move grades."""
from functools import partial

import chess
import chess.engine

from chess_core import board_outcome, position
from engine import LEELA, review_budget, score_text, terminal_row
from grading import CLASSIFICATIONS, PHASES, game_accuracy, grade_move, phase, phase_rating, win_percent
from rating import estimate_rating, nearest_rating


def played_move_row(search, board, move, rows, after_row, budget, *, terminal=False, game=None):
    """Use terminal and mating results, then an existing line or a root-move search."""
    if terminal or (after_row and after_row["score"].white().is_mate()):
        return after_row
    played = next((row for row in rows if row["pv"][0] == move), None)
    if played is None:
        played = search.score_move(board, move, budget, game=game)
    return played


def opponent_mate_line(after, move, after_row, played_row):
    """Return the attacker's moves from a mate in up to three, rooted after the played move."""
    replies = after_row.get("pv", ()) if after_row else ()
    mate = after_row["score"].pov(after.turn).mate() if replies else None
    if mate is None:
        played_pv = played_row.get("pv", ())
        if not played_pv or played_pv[0] != move:
            return []
        mate = played_row["score"].pov(after.turn).mate()
        replies = played_pv[1:]
    if mate not in (1, 2, 3):
        return []
    cursor = after.copy(stack=False)
    attacks = []
    for index, reply in enumerate(replies[:2 * mate - 1]):
        if reply not in cursor.legal_moves:
            break
        if index % 2 == 0:
            attacks.append(reply.uci())
        cursor.push(reply)
    return attacks


def _grade_fields(grade):
    """A review timeline item is the move plus its grade, flattened (see ARCHITECTURE.md)."""
    return {**grade.as_dict(), "tablebase": grade.tablebase}


def review_game(nodes, position_fn=position, *, search=LEELA, background=False, recorded_draw=False,
                maia_policies=None, book=None, tablebase=None, estimate_fn=estimate_rating, load_extras=None):
    """Evaluate the main line with comparable searches for the best and played moves."""
    boards = [node.board() for node in nodes]
    total_plies = len(boards) - 1
    budget = review_budget(total_plies, background=background)
    search_game = object()
    opened_from_start = boards[0].fen() == chess.STARTING_FEN

    outcomes = [
        board_outcome(board, claim_reached=recorded_draw and i == total_plies)
        for i, board in enumerate(boards)
    ]
    if any(outcomes[:-1]):
        raise ValueError("The recorded game continues after an automatic ending.")

    rows_by_ply = []
    for board, outcome in zip(boards, outcomes):
        rows = [terminal_row(outcome.winner)] if outcome else search.lines(board, budget, game=search_game)
        if not rows:
            raise chess.engine.EngineError("Leela did not return a scored line for the review.")
        rows_by_ply.append(rows)

    played_rows = []
    for i, board in enumerate(boards[:-1]):
        played_row = played_move_row(search, board, nodes[i + 1].move, rows_by_ply[i], rows_by_ply[i + 1][0],
                                     budget, terminal=outcomes[i + 1] is not None, game=search_game)
        if not played_row or not played_row.get("score"):
            raise chess.engine.EngineError("Leela did not score the recorded move.")
        played_rows.append(played_row)

    if load_extras is not None:
        maia_policies, tablebase = load_extras()

    side_items = {"white": [], "black": []}
    initial = rows_by_ply[0][0]
    initial_move = (initial.get("pv") or [None])[0]
    timeline = [{
        "ply": 0, "san": None, "uci": None, "mover": None, "class": None,
        "white_score": score_text(initial["score"].white()),
        "white_wp": round(win_percent(initial, chess.WHITE), 1),
        "best_move": initial_move.uci() if initial_move else None,
        "best_san": boards[0].san(initial_move) if initial_move else None,
        "explanation": "Starting position.", "pv": [], "accuracy": None, "cp_loss": None, "win_loss": None,
    }]
    previous_loss = 0.0
    graders = []
    for i, board in enumerate(boards[:-1]):
        played_move = nodes[i + 1].move
        mover = "white" if board.turn else "black"
        rows = rows_by_ply[i]
        best_row = rows[0]
        after_row = rows_by_ply[i + 1][0]
        played_row = played_rows[i]
        grader = partial(grade_move, board, played_move, rows, played_row, prev_win_loss=previous_loss,
                         is_book=book.is_book if book is not None else None,
                         tablebase=tablebase.get(i) if tablebase else None)
        grade = grader()
        graders.append(grader)
        previous_loss = grade.win_loss
        line_source = best_row["pv"][:8]
        if line_source[0].uci() != grade.best_move:
            line_source = [chess.Move.from_uci(grade.best_move)]

        cursor = board.copy()
        pv_moves = []
        for pv_move in line_source:
            if pv_move not in cursor.legal_moves:
                break
            pv_san = cursor.san(pv_move)
            cursor.push(pv_move)
            pv_moves.append({"move": pv_move.uci(), "san": pv_san, "position": position_fn(cursor)})

        item = {
            "ply": i + 1,
            "san": board.san(played_move),
            "uci": played_move.uci(),
            "mover": mover,
            "phase": phase(board, opened_from_start),
            "white_score": score_text(after_row["score"].white()),
            "white_wp": round(win_percent(after_row, chess.WHITE), 1),
            "pv": pv_moves,
            "reply": after_row["pv"][0].uci() if after_row.get("pv") else None,
            "reply_line": [reply.uci() for reply in after_row.get("pv", ())[:5]],
            "mate_line": opponent_mate_line(boards[i + 1], played_move, after_row, played_row),
            "_index": i,
            "_forced": board.legal_moves.count() == 1,
            "_best_wp": win_percent(best_row, board.turn),
            "_played_wp": win_percent(played_row, board.turn),
            **_grade_fields(grade),
        }
        mate = played_row["score"].pov(not board.turn).mate()
        if grade.walks_into_mate and mate is not None and mate > 0:
            item["mate_in"] = mate
        timeline.append(item)
        side_items[mover].append(item)

    summary = {"counts": {}, "accuracy": {}, "acpl": {}, "phases": {}, "estimate": {}}
    for side, items in side_items.items():
        summary["accuracy"][side] = game_accuracy(items)

    # Human-likeness: estimate each side's strength from the Maia nets, then use the
    # probability at that strength to make Great/Brilliant rating-aware.
    for side, items in side_items.items():
        if not estimate_fn:
            summary["estimate"][side] = None
            continue
        if not maia_policies:
            summary["estimate"][side] = estimate_fn([], summary["accuracy"][side])
            continue
        ratings = sorted(maia_policies)
        samples = [
            {r: maia_policies[r][item["_index"]].get(item["uci"], 0.0) for r in ratings}
            for item in items if not item["_forced"] and item["class"] != "book"
            and all(maia_policies[r][item["_index"]] for r in ratings)
        ]
        estimate = estimate_fn(samples, summary["accuracy"][side])
        summary["estimate"][side] = estimate
        if not estimate:
            continue
        level = nearest_rating(estimate["rating"], ratings)
        for item in items:
            policy = maia_policies[level][item["_index"]]
            if not policy:
                continue
            board = boards[item["_index"]]
            prob = policy.get(item["uci"], 0.0)
            top = max(policy.items(), key=lambda kv: kv[1])[0]
            item["human"] = {"level": level, "prob": round(prob, 4), "top": top,
                             "top_san": board.san(chess.Move.from_uci(top))}
            grade = graders[item["_index"]](human_probability=prob, human_level=level)
            item.update(_grade_fields(grade))

    for side, items in side_items.items():
        counts = dict.fromkeys(CLASSIFICATIONS, 0)
        for item in items:
            counts[item["class"]] += 1
        summary["counts"][side] = counts
        losses = [item["cp_loss"] for item in items if item["cp_loss"] is not None]
        summary["acpl"][side] = round(sum(losses) / len(losses), 1) if losses else None
        summary["phases"][side] = {phase: phase_rating(items, phase) for phase in PHASES}
    summary["opening"] = (book.classify([node.move.uci() for node in nodes[1:]], boards[0].fen())
                          if book is not None else None)
    for item in timeline:
        for key in [k for k in item if k.startswith("_")]:
            del item[key]
    return {"summary": summary, "moves": timeline}
