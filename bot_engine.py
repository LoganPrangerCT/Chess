"""Choose a move with Maia or Leela at the requested bot level."""
import math
import random
import sys

import chess.engine

import maia_engine
from chess_core import game_outcome, position
from engine import LEELA, score_text, terminal_row
from grading import win_percent
from rating import is_human_level, nearest_rating, rating_profile


def _select_ranked_move(ranked, color, profile, rng):
    best = ranked[0]
    if len(ranked) == 1 or not profile.temperature or best["score"].pov(color).is_mate():
        return best

    candidates = [row for row in ranked if not row["score"].pov(color).is_mate()]
    scores = [win_percent(row, color) for row in candidates]
    high = max(scores)
    weights = [math.exp((score - high) / profile.temperature) for score in scores]
    return rng.choices(candidates, weights=weights, k=1)[0]


def choose_bot_move(board, rating, *, search=LEELA, rng_seed=None, human=True):
    """Sample Maia before any Leela call, then score the chosen move for the graph."""
    profile = rating_profile(rating)
    legal_count = board.legal_moves.count()
    if not legal_count:
        raise ValueError("No legal moves in this position.")

    rng = random.Random(rng_seed) if rng_seed is not None else random
    move = None
    if human and is_human_level(profile.rating) and maia_engine.available():
        try:
            move, _policy = maia_engine.MAIA.choose(board, profile.rating, rng)
        except Exception as exc:
            print(f"Maia move failed, falling back to Leela: {exc}", file=sys.stderr)

    budget = "bot_max" if profile.rating is None else "bot"
    ranked = sorted(search.lines(board, budget), key=lambda row: row["score"].pov(board.turn), reverse=True)
    if ranked and move is not None and move in board.legal_moves:
        played = next((row for row in ranked if row["pv"][0] == move), None)
        if played is None:
            played = search.score_move(board, move, budget)
            if not played.get("score"):
                played = ranked[0]
        return move, ranked[0], played, profile
    if ranked:
        choice = _select_ranked_move(ranked, board.turn, profile, rng)
        return choice["pv"][0], ranked[0], choice, profile

    # A healthy engine can return a legal bestmove without a scored principal variation.
    move = search.play(board, budget) if legal_count > 1 else next(iter(board.legal_moves))
    if move not in board.legal_moves:
        raise chess.engine.EngineError("Leela did not return a legal move.")
    return move, {}, {}, profile


def bot_turn(board, rating):
    move, best_row, played_row, profile = choose_bot_move(board, rating)
    san = board.san(move)
    board.push(move)
    post = position(board)
    if post["outcome"]["over"]:
        played_row = terminal_row(not board.turn if board.is_checkmate() else None)
    pre_score = best_row.get("score")
    played_score = played_row.get("score")
    human = is_human_level(profile.rating) and maia_engine.available()
    return {
        "move": move.uci(), "san": san, "position": post,
        "pre_white": score_text(pre_score.white() if pre_score else None),
        "pre_white_wp": win_percent(best_row, chess.WHITE),
        "white": score_text(played_score.white() if played_score else None),
        "white_wp": win_percent(played_row, chess.WHITE),
        "rating": profile.rating or "max",
        "style": "human" if human else "engine",
        "maia_level": nearest_rating(profile.rating) if human else None,
    }
