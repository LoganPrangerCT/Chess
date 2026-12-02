"""Unit tests for review_engine extras (tablebase, book, Maia policies) and rating.estimate_rating."""
from __future__ import annotations

from functools import partial
import unittest

import chess
import chess.engine
import chess.pgn

import rating
import openings
import review_engine
from engine import Leela


class FakeEngine:
    """Minimal fake UCI engine implementing analyse() for review_game without launching lc0."""

    def __init__(self, move_scores=None, default_cp=20):
        # Optional mapping: (fen, uci) -> cp_white
        self.move_scores = move_scores or {}
        self.default_cp = default_cp

    def _score_for(self, board, move):
        cp = self.move_scores.get((board.fen(), move.uci()), self.default_cp)
        return chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE)

    def analyse(self, board, limit, multipv=None, root_moves=None, game=None, options=None):
        if root_moves is not None:
            move = root_moves[0]
            return {"pv": [move], "score": self._score_for(board, move)}

        legal = list(board.legal_moves)
        # Order moves so any explicitly scored moves appear first, highest score for turn first.
        scored = [
            {"pv": [m], "score": self._score_for(board, m)}
            for m in legal
        ]
        scored.sort(key=lambda r: r["score"].pov(board.turn), reverse=True)
        count = multipv if multipv is not None else 1
        return scored[:count]


def _nodes_from_moves(ucis, start_fen=None):
    game = chess.pgn.Game()
    if start_fen is not None:
        game.setup(start_fen)
    node = game
    for uci in ucis:
        node = node.add_variation(chess.Move.from_uci(uci))
    return (game, *game.mainline())


class TestReviewExtras(unittest.TestCase):
    def test_tablebase_override_blunder_and_optimal(self) -> None:
        # 3-piece <=7-piece position (Kf6, Re2 vs Kh8); White to move.
        fen = "7k/8/5K2/8/8/8/4R3/8 w - - 0 1"
        played_uci = "e2a2"
        tb_best_uci = "e2h2"

        # Fake engine ranks e2a2 as its top line (higher cp than e2h2),
        # while the tablebase verdict says e2a2 drops a win to a draw and e2h2 is best.
        engine = FakeEngine(
            move_scores={
                (fen, played_uci): 500,
                (fen, tb_best_uci): 450,
            },
            default_cp=200,
        )
        nodes = _nodes_from_moves([played_uci], start_fen=fen)
        tb_verdict = {
            "before": "win",
            "after": "draw",
            "best": [tb_best_uci],
            "optimal": False,
        }

        result = review_engine.review_game(
            nodes,
            lambda b: {"fen": b.fen()},
            search=Leela(lambda: engine),
            tablebase={0: tb_verdict},
        )
        item = result["moves"][1]
        self.assertEqual(item["uci"], played_uci)
        self.assertEqual(item["class"], "blunder")
        self.assertEqual(item["best_move"], tb_best_uci)
        self.assertNotEqual(item["best_move"], played_uci)
        self.assertEqual(
            item["tablebase"],
            {"before": "win", "after": "draw", "optimal": False},
        )
        self.assertGreaterEqual(len(item["pv"]), 1)
        self.assertEqual(item["pv"][0]["move"], tb_best_uci)

        # Optimal tablebase move: classified "best" with accuracy 100.0 even if engine preferred another move.
        nodes_opt = _nodes_from_moves([tb_best_uci], start_fen=fen)
        opt_verdict = {
            "before": "win",
            "after": "win",
            "best": [tb_best_uci],
            "optimal": True,
        }
        result_opt = review_engine.review_game(
            nodes_opt,
            lambda b: {"fen": b.fen()},
            search=Leela(lambda: engine),
            tablebase={0: opt_verdict},
        )
        opt_item = result_opt["moves"][1]
        self.assertEqual(opt_item["class"], "best")
        self.assertEqual(opt_item["accuracy"], 100.0)
        self.assertEqual(opt_item["best_move"], tb_best_uci)
        self.assertEqual(
            opt_item["tablebase"],
            {"before": "win", "after": "win", "optimal": True},
        )

    def test_book_moves_and_opening_classification(self) -> None:
        # 1. e4 c6 2. d4 d5 -> Caro-Kann Defense
        nodes = _nodes_from_moves(["e2e4", "c7c6", "d2d4", "d7d5"])
        engine = FakeEngine(default_cp=20)

        result = review_engine.review_game(
            nodes,
            lambda b: {"fen": b.fen()},
            search=Leela(lambda: engine),
            book=openings.BOOK,
        )
        move_items = result["moves"][1:]
        self.assertEqual(len(move_items), 4)
        for item in move_items:
            self.assertEqual(item["class"], "book")

        self.assertEqual(result["summary"]["counts"]["white"]["book"], 2)
        self.assertEqual(result["summary"]["counts"]["black"]["book"], 2)
        self.assertIsNotNone(result["summary"]["opening"])
        self.assertEqual(result["summary"]["opening"]["family"], "Caro-Kann Defense")

    def test_maia_estimate_rating(self) -> None:
        # Fewer than 12 judged moves -> None
        for count in (0, 4, 11):
            samples = [{r: 0.2 for r in rating.MAIA_RATINGS} for _ in range(count)]
            self.assertIsNone(rating.estimate_rating(samples, 75.0))

        # Peak at 1100 -> edge="low", clamped safely, chesscom < rating, bracketed by low/high
        low_sample = {r: (0.8 if r == 1100 else 0.02) for r in rating.MAIA_RATINGS}
        low_est = rating.estimate_rating([low_sample] * 16, 55.0)
        self.assertIsNotNone(low_est)
        self.assertEqual(low_est["edge"], "low")
        self.assertLessEqual(low_est["rating"], 1125)
        self.assertGreaterEqual(low_est["rating"], 950)
        self.assertIn("chesscom", low_est)
        self.assertLess(low_est["chesscom"], low_est["rating"])
        self.assertLessEqual(low_est["low"], low_est["rating"])
        self.assertLessEqual(low_est["rating"], low_est["high"])
        self.assertIn("loglik", low_est)

        # Peak at 1900 -> edge="high", no wild extrapolation even with 96% accuracy
        high_sample = {r: (0.8 if r == 1900 else 0.02) for r in rating.MAIA_RATINGS}
        high_est = rating.estimate_rating([high_sample] * 16, 96.0)
        self.assertIsNotNone(high_est)
        self.assertEqual(high_est["edge"], "high")
        self.assertGreaterEqual(high_est["rating"], 1875)
        self.assertLessEqual(high_est["rating"], 2050)
        self.assertLessEqual(high_est["low"], high_est["rating"])
        self.assertLessEqual(high_est["rating"], high_est["high"])

        # Mid-peak at 1500 -> unaffected by misleading accuracy, poolable across games
        mid_sample = {r: (0.8 if r == 1500 else 0.02) for r in rating.MAIA_RATINGS}
        mid_est = rating.estimate_rating([mid_sample] * 16, 40.0)
        self.assertIsNotNone(mid_est)
        self.assertIsNone(mid_est["edge"])
        self.assertGreaterEqual(mid_est["rating"], 1400)
        self.assertLessEqual(mid_est["rating"], 1600)

        pooled = rating.pool_estimates([mid_est, mid_est])
        self.assertIsNotNone(pooled)
        self.assertEqual(pooled["rating"], mid_est["rating"])
        self.assertLess(pooled["high"] - pooled["low"], mid_est["high"] - mid_est["low"] + 25)

    def test_review_game_skips_empty_maia_policies(self) -> None:
        # 10-ply game (5 White moves, 5 Black moves), none forced.
        ucis = ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5a4", "g8f6", "e1g1", "f8e7"]
        nodes = _nodes_from_moves(ucis)
        boards = [n.board() for n in nodes]
        engine = FakeEngine(default_cp=20)

        # Give White 1 empty policy board (index 2) -> 4 valid samples -> moves == 4.
        # Give Black 2 empty policy boards (indices 3, 7) -> 3 valid samples -> None (< 4).
        empty_indices = {2, 3, 7}
        maia_policies = {r: [] for r in rating.MAIA_RATINGS}
        for i, board in enumerate(boards):
            for r in rating.MAIA_RATINGS:
                if i in empty_indices or i >= len(ucis):
                    maia_policies[r].append({})
                else:
                    played = ucis[i]
                    other = next(m.uci() for m in board.legal_moves if m.uci() != played)
                    prob = 0.7 if r == 1500 else 0.1
                    maia_policies[r].append({played: prob, other: 1.0 - prob})

        result = review_engine.review_game(
            nodes,
            lambda b: {"fen": b.fen()},
            search=Leela(lambda: engine),
            maia_policies=maia_policies,
            estimate_fn=partial(rating.estimate_rating, min_moves=4),
        )

        white_est = result["summary"]["estimate"]["white"]
        self.assertIsNotNone(white_est)
        self.assertEqual(white_est["moves"], 4)
        self.assertIsNone(result["summary"]["estimate"]["black"])

        # White's move at board index 2 (ply 3) had {} policy and should not get "human" metadata.
        white_items = [m for m in result["moves"][1:] if m["mover"] == "white"]
        self.assertNotIn("human", white_items[1])
        self.assertIn("human", white_items[0])


if __name__ == "__main__":
    unittest.main()
