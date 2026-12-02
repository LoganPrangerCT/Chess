"""Choose a move with Maia human priors regularized by Leela evaluation."""
import math
import random
import sys

import chess
import chess.engine

import maia_engine
from chess_core import position
from engine import LEELA, score_text, terminal_row
from grading import win_percent
from rating import is_human_level, nearest_rating, rating_profile

_BLUNDER_LOSS = 25.0
_MIN_PRIOR = 0.001
_MIN_BLUNDER_PRIOR = 0.02
_CANDIDATE_FLOOR = 0.015
_MAX_EXTRA_CANDIDATES = 9


def _clamp(value, low, high):
    return max(low, min(high, value))


def _select_ranked_move(ranked, color, profile, rng):
    best = ranked[0]
    if len(ranked) == 1 or not profile.temperature or best["score"].pov(color).is_mate():
        return best

    candidates = [row for row in ranked if not row["score"].pov(color).is_mate()]
    scores = [win_percent(row, color) for row in candidates]
    high = max(scores)
    weights = [math.exp((score - high) / profile.temperature) for score in scores]
    return rng.choices(candidates, weights=weights, k=1)[0]


def _blend_priors(first, second, first_weight):
    keys = set(first) | set(second)
    blended = {
        uci: first_weight * first.get(uci, 0.0) + (1.0 - first_weight) * second.get(uci, 0.0)
        for uci in keys
    }
    total = sum(blended.values())
    return {uci: p / total for uci, p in blended.items()} if total > 0 else {}


def _prior_distribution(board, profile, search, human):
    """Return a human-like or blended policy prior {uci: prob}, or None for engine-only mode."""
    if not human or profile.rating is None:
        return None
    rating = profile.rating
    maia_ok = maia_engine.available()

    maia_prior = None
    if maia_ok and rating < 2100:
        maia_rating = min(1900, rating) if rating > 1900 else rating
        try:
            pol = maia_engine.MAIA.policy(board, maia_rating)
            if isinstance(pol, dict) and pol:
                maia_prior = pol
        except Exception as exc:
            print(f"Maia policy failed, falling back to Leela: {exc}", file=sys.stderr)

    if rating <= 1900:
        return maia_prior

    leela_prior = None
    policy_fn = getattr(search, "policy", None)
    if callable(policy_fn):
        try:
            pol = policy_fn(board)
            if isinstance(pol, dict) and pol:
                leela_prior = pol
        except Exception as exc:
            print(f"Leela policy failed, falling back to search: {exc}", file=sys.stderr)

    if maia_prior and leela_prior:
        return _blend_priors(maia_prior, leela_prior, (2100.0 - rating) / 200.0)
    return leela_prior or maia_prior


def _score_candidates(board, prior, search, budget):
    """Score Leela top lines plus plausible Maia moves and promotions without PUCT starvation."""
    color = board.turn
    top_lines = sorted(
        search.lines(board, budget),
        key=lambda row: row["score"].pov(color),
        reverse=True,
    )
    if not top_lines or not prior:
        return top_lines

    seen = {row["pv"][0] for row in top_lines if row.get("pv")}
    extras = []
    for move in board.legal_moves:
        if move.promotion == chess.QUEEN and move not in seen:
            extras.append(move)
            seen.add(move)
    ranked_prior = sorted(prior.items(), key=lambda kv: kv[1], reverse=True)
    for uci, prob in ranked_prior:
        if len(extras) >= _MAX_EXTRA_CANDIDATES:
            break
        if prob < _CANDIDATE_FLOOR:
            break
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            continue
        if move in board.legal_moves and move not in seen:
            extras.append(move)
            seen.add(move)

    cand_budget = "bot_cand" if budget == "bot" else budget
    scored = list(top_lines)
    for move in extras:
        row = search.score_move(board, move, cand_budget)
        if row and row.get("score"):
            if not row.get("pv"):
                row = {**row, "pv": [move]}
            scored.append(row)

    scored.sort(key=lambda row: row["score"].pov(color), reverse=True)
    return scored


def _move_loss(row, best_row, color):
    """Return win-probability loss, augmented by centipawns in decided positions and mate drops."""
    best_wp = win_percent(best_row, color)
    wp = win_percent(row, color)
    delta = max(0.0, best_wp - wp)
    best_score = best_row["score"].pov(color)
    score = row["score"].pov(color)

    if best_score.is_mate() and best_score > chess.engine.Cp(0):
        if not (score.is_mate() and score > chess.engine.Cp(0)):
            return max(delta, 35.0)
        return max(delta, 0.5 * max(0, score.mate() - best_score.mate()))

    if (best_wp >= 90.0 or best_wp <= 10.0) and not best_score.is_mate() and not score.is_mate():
        cp_diff = max(0, best_score.score() - score.score())
        delta = max(delta, 0.025 * min(cp_diff, 1000))
    return delta


def _safe_promotion_choice(scored, best_row, prior, color, rating, rng):
    """Prefer converting clearly winning, safe promotions rather than stalling."""
    best_wp = win_percent(best_row, color)
    if best_wp < 95.0:
        return None
    best_score = best_row["score"].pov(color)
    eligible = []
    for row in scored:
        move = row["pv"][0]
        if move.promotion is None:
            continue
        wp = win_percent(row, color)
        if wp < 95.0 or best_wp - wp > 2.0:
            continue
        score = row["score"].pov(color)
        if not best_score.is_mate() and not score.is_mate() and best_score.score() - score.score() > 150:
            continue
        eligible.append(row)
    if not eligible:
        return None

    convert_prob = _clamp(0.90 + (rating - 1300) * 0.00013, 0.82, 0.98)
    if rng.random() >= convert_prob:
        return None
    if len(eligible) == 1:
        return eligible[0]
    weights = [max(_MIN_PRIOR, prior.get(row["pv"][0].uci(), 0.01)) for row in eligible]
    return rng.choices(eligible, weights=weights, k=1)[0]


def _sample_joint_move(scored, prior, color, rating, rng):
    """Sample from candidates using Maia prior regularized by Leela eval loss and a blunder cap."""
    best_row = scored[0]
    if len(scored) == 1:
        return best_row

    promo = _safe_promotion_choice(scored, best_row, prior, color, rating, rng)
    if promo is not None:
        return promo

    alpha = _clamp(0.75 + (rating - 1000) * 0.0002, 0.55, 0.95)
    lam = _clamp(0.08 * (2.0 ** ((rating - 1300.0) / 600.0)), 0.02, 0.40)
    blunder_cap = _clamp(0.03 * (0.5 ** ((rating - 1300.0) / 500.0)), 0.004, 0.12)

    losses = [_move_loss(row, best_row, color) for row in scored]
    priors = [prior.get(row["pv"][0].uci(), 0.0) for row in scored]

    # Filter out extreme low-probability tactical hallucinations unless nothing else remains.
    eligible = [
        not (loss >= _BLUNDER_LOSS and p < _MIN_BLUNDER_PRIOR)
        for loss, p in zip(losses, priors)
    ]
    if not any(eligible):
        eligible = [True] * len(scored)

    logits = [
        alpha * math.log(max(_MIN_PRIOR, p)) - lam * loss
        for loss, p in zip(losses, priors)
    ]
    max_logit = max(l for l, ok in zip(logits, eligible) if ok)
    weights = [
        math.exp(l - max_logit) if ok else 0.0
        for l, ok in zip(logits, eligible)
    ]

    safe_idx = [i for i, (ok, loss) in enumerate(zip(eligible, losses)) if ok and loss < _BLUNDER_LOSS]
    blunder_idx = [i for i, (ok, loss) in enumerate(zip(eligible, losses)) if ok and loss >= _BLUNDER_LOSS]
    if safe_idx and blunder_idx:
        safe_mass = sum(weights[i] for i in safe_idx)
        blunder_mass = sum(weights[i] for i in blunder_idx)
        total_mass = safe_mass + blunder_mass
        if total_mass > 0 and blunder_mass / total_mass > blunder_cap:
            scale = (blunder_cap * safe_mass) / ((1.0 - blunder_cap) * blunder_mass)
            for i in blunder_idx:
                weights[i] *= scale

    if sum(weights) <= 0:
        return best_row
    return rng.choices(scored, weights=weights, k=1)[0]


def choose_bot_move(board, rating, *, search=LEELA, rng_seed=None, human=True):
    """Take immediate mate, otherwise combine human policy priors with Leela candidate scoring."""
    profile = rating_profile(rating)
    legal_moves = list(board.legal_moves)
    if not legal_moves:
        raise ValueError("No legal moves in this position.")

    for move in legal_moves:
        board.push(move)
        try:
            mates = board.is_checkmate()
        finally:
            board.pop()
        if mates:
            row = {"pv": [move], "score": chess.engine.PovScore(chess.engine.Mate(1), board.turn)}
            return move, row, row, profile

    rng = random.Random(rng_seed) if rng_seed is not None else random
    prior = _prior_distribution(board, profile, search, human)
    budget = "bot_max" if profile.rating is None else "bot"
    scored = _score_candidates(board, prior, search, budget)

    if scored:
        if prior and profile.rating is not None:
            choice = _sample_joint_move(scored, prior, board.turn, profile.rating, rng)
        else:
            choice = _select_ranked_move(scored, board.turn, profile, rng)
        return choice["pv"][0], scored[0], choice, profile

    # A healthy engine can return a legal bestmove without a scored principal variation.
    move = search.play(board, budget) if len(legal_moves) > 1 else legal_moves[0]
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
