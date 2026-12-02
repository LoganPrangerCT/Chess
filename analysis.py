"""Analysis lines and coach responses for an individual position."""
from dataclasses import dataclass, replace
import sys

import chess
import chess.engine

import maia_engine
from chess_core import game_outcome, position
from engine import ANALYSIS_TIMES, LEELA, score_text, terminal_row
from grading import grade_move, is_sacrifice, win_percent
from rating import nearest_rating
from review_engine import opponent_mate_line, played_move_row
from training import load_book, tablebase_verdict


@dataclass(frozen=True)
class Candidate:
    pv: tuple[chess.Move, ...]
    san: str
    score: chess.engine.Score | None
    white_score: chess.engine.Score | None
    depth: int | None
    gap: int | None
    white_wp: float


_MATE_CP = 100_000


def _eval_key(line):
    return line.score.score(mate_score=_MATE_CP) if line.score is not None else float("-inf")


def candidates(board, rows):
    result = []
    for row in rows[:3]:
        moves = row["pv"]
        replay = board.copy(stack=False)
        valid = []
        for move in moves:
            if move not in replay.legal_moves:
                break
            valid.append(move)
            replay.push(move)
        if not valid:
            continue
        pv = tuple(valid)
        evaluation = row.get("score")
        score = evaluation.pov(board.turn) if evaluation is not None else None
        result.append(Candidate(pv, board.san(pv[0]), score,
                                evaluation.white() if evaluation is not None else None,
                                row.get("depth"), None, win_percent(row, chess.WHITE)))
    # Leela's MultiPV order follows visit counts, so a line it searched more can show a
    # lower eval. Rank by eval so the top line is always the highest-scoring move;
    # the stable sort keeps Leela's order between equal scores.
    result.sort(key=_eval_key, reverse=True)
    best = result[0].score.score() if result and result[0].score is not None else None
    ranked = []
    for line in result[:3]:
        cp = line.score.score() if line.score is not None else None
        gap = best - cp if cp is not None and best is not None else None
        ranked.append(replace(line, gap=gap))
    return ranked


def insight(board, lines):
    leader = lines[0]
    if leader.score is not None and (mate := leader.score.mate()) is not None and mate > 0:
        return f"Forced mate in {mate}", "Leela found a mating line."
    if board.legal_moves.count() == 1:
        return "Only legal move", "There is one legal move in this position."
    gap = lines[1].gap if len(lines) > 1 else None
    cp = leader.score.score() if leader.score is not None else None
    if (gap is not None and gap >= 60 and cp is not None and cp >= -15
            and is_sacrifice(board, leader.pv[0], leader.pv, require_recapture=True)):
        return ("Brilliant candidate",
                "A material sacrifice leads by at least 0.60 in this search. Local heuristic.")
    if gap is not None and gap >= 80:
        return "Clear best move", f"Leela ranks it {gap / 100:.2f} ahead of the next line."
    if gap is not None and abs(gap) <= 20:
        return "Close alternatives", "The two leading lines are within 0.20."
    return "Engine recommendation", "Ranked by Leela at the selected search time."


def analyze(board, speed, played, *, search=LEELA, include_pv=True):
    if not any(board.legal_moves):
        return {"lines": [], "summary": "Checkmate" if board.is_check() else "Stalemate"}
    budget = speed if speed in (*ANALYSIS_TIMES, "insight") else "standard"
    rows = search.lines(board, budget)
    played_score = None
    if played is not None:
        row = next((row for row in rows if row["pv"][0] == played), None)
        if row is None:
            played_budget = "standard" if budget == "insight" else budget
            row = search.score_move(board, played, played_budget)
        if row.get("score") is not None:
            played_score = score_text(row["score"].pov(board.turn))
    lines = candidates(board, rows)
    heading, detail = insight(board, lines) if lines else ("No engine line", "Try a longer search.")
    result = []
    for line in lines:
        moves = []
        if include_pv:
            cursor = board.copy(stack=False)
            for move in line.pv[:10]:
                san = cursor.san(move)
                cursor.push(move)
                moves.append({"move": move.uci(), "san": san, "position": position(cursor)})
        result.append({"move": line.pv[0].uci(), "san": line.san, "score": score_text(line.score),
                       "white": score_text(line.white_score), "white_wp": line.white_wp,
                       "gap": line.gap, "depth": line.depth, "pv": moves})
    return {"lines": result, "summary": heading, "detail": detail, "played_score": played_score}


def coach_check(board, move, *, search=LEELA, previous_win_loss=0.0, player_rating=None,
                claim_reached=True):
    """Grade a trial move and show up to two opponent replies."""
    user_color = board.turn
    trial_san = board.san(move)
    after = board.copy(stack=True)
    after.push(move)
    after_outcome = game_outcome(after, claim_reached=claim_reached)

    rows = search.lines(board, "insight")
    if not rows:
        raise chess.engine.EngineError("Leela did not score a best move.")
    pre_row = rows[0]
    pre_score = pre_row["score"].pov(user_color)
    if after_outcome["over"]:
        after_rows = []
        after_row = terminal_row(user_color if after.is_checkmate() else None)
    else:
        after_rows = search.lines(after, "insight_reply")
        after_row = after_rows[0] if after_rows else None
    played_row = played_move_row(search, board, move, rows, after_row, "insight_reply",
                                 terminal=after_outcome["over"])
    if not played_row or not played_row.get("score"):
        if after_row is None:
            raise chess.engine.EngineError("Leela did not score the trial move.")
        played_row = after_row

    book = load_book()
    verdict = tablebase_verdict(board, move)
    level, prob = None, None
    if player_rating is not None and maia_engine.available():
        level = nearest_rating(player_rating)
        try:
            policy = maia_engine.MAIA.policy(board, level)
            if policy:
                prob = policy.get(move.uci(), 0.0)
        except Exception as exc:
            print(f"Maia unavailable: {exc}", file=sys.stderr)
    grade = grade_move(board, move, rows, played_row, prev_win_loss=previous_win_loss,
                       is_book=book.is_book if book is not None else None, tablebase=verdict,
                       human_probability=prob, human_level=level)
    played_score = played_row["score"].pov(user_color)
    post_row = after_row or played_row

    responses = []
    opp_color = after.turn
    pre_opp_wp = win_percent(pre_row, opp_color)
    for row in after_rows:
        pv_moves = row.get("pv") or ()
        cursor = after.copy(stack=False)
        pv_list = []
        for pv_move in pv_moves[:8]:
            if pv_move not in cursor.legal_moves:
                break
            pv_san = cursor.san(pv_move)
            cursor.push(pv_move)
            pv_list.append({"move": pv_move.uci(), "san": pv_san, "position": position(cursor)})
        if not pv_list:
            continue
        resp_move = pv_moves[0]
        sc = row.get("score")
        opp_sc = sc.pov(opp_color) if sc is not None else None
        user_sc = sc.pov(user_color) if sc is not None else None
        white_sc = sc.white() if sc is not None else None
        opp_mate = opp_sc.mate() if opp_sc is not None else None
        opp_wp = win_percent(row, opp_color)
        opp_gain = opp_wp - pre_opp_wp
        if opp_mate is not None and opp_mate > 0:
            threat = f"Mate in {opp_mate}"
        elif opp_gain >= 25:
            threat = "Wins material" if after.is_capture(resp_move) else "Crushing reply"
        elif opp_gain >= 12:
            threat = "Strong punishment"
        elif opp_wp >= 75:
            threat = "Winning edge"
        else:
            threat = ""
        responses.append({
            "move": resp_move.uci(),
            "san": pv_list[0]["san"],
            "score": score_text(opp_sc),
            "white": score_text(white_sc),
            "user_score": score_text(user_sc),
            "threat": threat,
            "pv": pv_list,
        })

    return {
        "trial_move": move.uci(),
        "trial_san": trial_san,
        "trial_position": position(after),
        "grade": grade.as_dict(),
        "pre_score": score_text(pre_score),
        "post_score": score_text(played_score),
        "post_white": score_text(post_row["score"].white()),
        "post_white_wp": win_percent(post_row, chess.WHITE),
        "responses": responses,
        "mate_line": opponent_mate_line(after, move, after_row, played_row),
    }
