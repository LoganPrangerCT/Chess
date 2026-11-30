from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest

import chess
import chess.engine

from engine import Leela, ranked_rows


class CountingEngine:
    def __init__(self):
        self.calls = []
        self.options = []

    def analyse(self, board, limit, multipv=None, root_moves=None, game=None, options=None):
        self.calls.append((limit.nodes, multipv, tuple(m.uci() for m in root_moves or ())))
        self.options.append(options)
        moves = list(board.legal_moves)
        score = lambda cp: chess.engine.PovScore(chess.engine.Cp(cp), board.turn)
        if root_moves:
            return {"pv": [root_moves[0]], "score": score(-5)}
        if multipv is None:
            return {"pv": [moves[0]], "score": score(10)}
        return [{"pv": [m], "score": score(50 - 10 * i)} for i, m in enumerate(moves[:multipv])]


class EngineCacheTests(unittest.TestCase):
    def setUp(self):
        self.fake = CountingEngine()
        self.leela = Leela(factory=lambda: self.fake)
        self.board = chess.Board()

    def searches(self):
        return [c for c in self.fake.calls if c[0] is not None]  # ignore the warm-up probe

    def test_review_reuses_the_coach_search_for_the_same_position(self):
        coach = self.leela.lines(self.board, "insight")   # 900 nodes, multipv 3
        review = self.leela.lines(self.board, "review")   # 400 nodes, multipv 2
        self.assertEqual(len(self.searches()), 1)
        self.assertEqual([r["pv"][0] for r in review], [r["pv"][0] for r in coach[:2]])

    def test_lighter_cache_does_not_serve_a_deeper_request(self):
        self.leela.lines(self.board, "review")
        self.leela.lines(self.board, "insight")
        self.assertEqual(len(self.searches()), 2)

    def test_root_move_scores_are_shared(self):
        move = chess.Move.from_uci("a2a3")
        self.leela.score_move(self.board, move, "insight_reply")  # 450 nodes
        self.leela.score_move(self.board, move, "review")         # 400 nodes -> cached
        self.assertEqual(len([c for c in self.searches() if c[2]]), 1)

    def test_time_based_searches_are_never_cached(self):
        self.leela.lines(self.board, "quick")
        self.leela.lines(self.board, "quick")
        self.assertEqual(len([c for c in self.fake.calls if c[1] == 3]), 2)

    def test_explicit_thread_limit_only_applies_to_node_budget_searches(self):
        self.leela.lines(self.board, "insight")
        self.leela.lines(self.board, "deep")
        self.leela.score_move(self.board, self.board.parse_uci("a2a3"), "review")
        self.leela.lines(self.board, "bot_max")
        self.assertEqual(self.fake.options, [None, {"Threads": 1}, {}, {"Threads": 1}, {}])

    def test_analysis_preserves_uci_order_when_scores_disagree(self):
        rows = self.leela.lines(self.board, "insight")
        engine_order = [rows[1], rows[0], rows[2]]
        self.assertEqual(ranked_rows(self.board, engine_order), engine_order)

    def test_same_fen_with_different_history_misses_cache(self):
        for san in ("Nf3", "Nf6", "Ng1", "Ng8"):
            self.board.push_san(san)
        self.leela.lines(self.board, "insight")
        self.leela.lines(chess.Board(self.board.fen()), "insight")
        self.assertEqual(len(self.searches()), 2)

    def test_bot_search_cannot_replace_the_hint_search(self):
        self.leela.lines(self.board, "insight")
        self.leela.lines(self.board, "bot", multipv=3)
        self.leela.lines(self.board, "insight")
        self.assertEqual([call[0] for call in self.searches()], [900, 850])

    def test_cached_results_do_not_wait_for_an_unrelated_engine_search(self):
        lines = self.leela.lines(self.board, "insight")
        move = self.board.parse_uci("a2a3")
        score = self.leela.score_move(self.board, move, "review")
        started, finish = Event(), Event()
        analyse = self.fake.analyse

        def blocking_search(*args, **kwargs):
            started.set()
            if not finish.wait(5):
                raise AssertionError("Timed out waiting to release the engine")
            return analyse(*args, **kwargs)

        self.fake.analyse = blocking_search
        with ThreadPoolExecutor(max_workers=2) as workers:
            active = workers.submit(self.leela.lines, self.board, "quick")
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(workers.submit(self.leela.lines, self.board, "review").result(2), lines[:2])
                self.assertEqual(workers.submit(self.leela.score_move, self.board, move, "review").result(2), score)
            finally:
                finish.set()
            active.result()


if __name__ == "__main__":
    unittest.main()
