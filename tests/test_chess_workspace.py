import random
import unittest
from unittest.mock import patch

import chess
import chess.engine

import bot_engine
import training
import web_app
from puzzles import PuzzleStore
from bot_engine import _select_ranked_move
from chess_core import build_board, game_outcome
from engine import terminal_row
from grading import grade_move, phase, win_percent
from rating import rating_profile


def scored_row(uci, score):
    return {
        "pv": [chess.Move.from_uci(uci)],
        "score": chess.engine.PovScore(score, chess.WHITE),
    }


class ChessWorkspaceTests(unittest.TestCase):
    def test_scan_orientation_detects_black_at_bottom(self):
        from chess_core import board_from_scan, detect_flipped
        start = list("rnbqkbnrpppppppp" + "." * 32 + "PPPPPPPPRNBQKBNR")
        self.assertFalse(detect_flipped(start))
        self.assertTrue(detect_flipped(start[::-1]))
        # A middlegame captured from Black's side (Black castled kingside, at the bottom).
        seen = list(".K.R...R" "PPP....P" ".....P.." "....PB.Q" "...p...." ".....p.." "p.pqb..p" ".kr....r")
        flipped = detect_flipped(seen)
        self.assertTrue(flipped)
        board = board_from_scan(seen, flipped, chess.BLACK)
        self.assertEqual(board.king(chess.BLACK), chess.G8)
        self.assertEqual(board.king(chess.WHITE), chess.G1)
        self.assertTrue(detect_flipped(list("." * 64), default=True))
        self.assertFalse(detect_flipped(list("." * 64), default=False))

    def test_analysis_candidates_rank_by_eval(self):
        from analysis import candidates
        board = chess.Board()
        rows = [scored_row("e2e4", chess.engine.Cp(30)), scored_row("d2d4", chess.engine.Cp(55)),
                scored_row("g1f3", chess.engine.Mate(3))]
        lines = candidates(board, rows)
        self.assertEqual([line.san for line in lines], ["Nf3", "d4", "e4"])
        self.assertIsNone(lines[1].gap)  # no centipawn gap against a mate
        rows = [scored_row("e2e4", chess.engine.Cp(30)), scored_row("d2d4", chess.engine.Cp(55))]
        self.assertEqual([(line.san, line.gap) for line in candidates(board, rows)], [("d4", 0), ("e4", 25)])

    def test_mate_beats_large_centipawn_score(self):
        board = chess.Board()
        mate = scored_row("e2e4", chess.engine.Mate(3))
        tempting = scored_row("d2d4", chess.engine.Cp(11759))
        with patch.object(bot_engine.LEELA, "lines", return_value=[tempting, mate]):
            for level in (400, 600, 2600, "max"):
                move, _, _, _ = bot_engine.choose_bot_move(board, level, human=False)
                self.assertEqual(move, mate["pv"][0])

    def test_bot_api_takes_mate_in_one_before_sampling(self):
        board = chess.Board("8/8/5Q2/4K2k/4R3/p7/8/8 w - - 0 1")
        with (patch.object(bot_engine.maia_engine, "available", return_value=True),
              patch.object(bot_engine.maia_engine.MAIA, "choose") as sample,
              patch.object(bot_engine.LEELA, "lines") as search):
            for position, move, sampled, san, result, white_wp in (
                (board, "e4h4", "f6h4", "Rh4#", "1-0", 100),
                (board.mirror(), "e5h5", "f3h5", "Rh5#", "0-1", 0),
            ):
                with self.subTest(turn=position.turn):
                    sample.return_value = chess.Move.from_uci(sampled), {}
                    mate_score = chess.engine.Mate(1 if position.turn else -1)
                    search.return_value = [scored_row(move, mate_score), scored_row(sampled, chess.engine.Cp(0))]
                    reply = web_app.bot_move({"fen": position.fen(), "rating": 1800})
                    self.assertEqual(reply["move"], move)
                    self.assertEqual(reply["san"], san)
                    self.assertEqual(reply["position"]["outcome"]["result"], result)
                    self.assertEqual(reply["pre_white"], str(mate_score))
                    self.assertEqual(reply["white_wp"], white_wp)
            sample.assert_not_called()
            search.assert_not_called()

    def test_higher_levels_sample_lower_losses(self):
        rows = [scored_row(uci, chess.engine.Cp(-loss)) for uci, loss in (
            ("e2e4", 0), ("d2d4", 35), ("g1f3", 70), ("c2c4", 120),
            ("b1c3", 180), ("b2b3", 240), ("a2a3", 315), ("h2h3", 365),
        )]
        means = []
        for level in (400, 600, 1000, 1800, 2600, "max"):
            rng = random.Random(12)
            profile = rating_profile(level)
            losses = [-_select_ranked_move(rows, chess.WHITE, profile, rng)["score"].white().score()
                      for _ in range(3000)]
            means.append(sum(losses) / len(losses))
        self.assertEqual(sorted(means, reverse=True), means)
        self.assertGreater(means[1], means[-2])
        self.assertEqual(means[-1], 0)

    def test_api_ignores_legacy_loss_budget(self):
        row = scored_row("e2e4", chess.engine.Cp(20))
        profile = rating_profile(600)
        with patch.object(
            bot_engine, "choose_bot_move", return_value=(row["pv"][0], row, row, profile),
        ) as choose:
            results = [web_app.bot_move({"moves": [], "rating": 600, "cpl_sum": loss, "bot_moves": 10})
                       for loss in (0, 1200, 1800)]
        self.assertTrue(all(result == results[0] for result in results))
        for call in choose.call_args_list:
            self.assertEqual(call.args[1:], (600,))
            self.assertEqual(call.kwargs, {})

    def test_expected_score_reads_native_wdl_and_signed_mate(self):
        row = scored_row("e2e4", chess.engine.Cp(27))
        row["wdl"] = chess.engine.PovWdl(chess.engine.Wdl(324, 460, 216), chess.WHITE)
        self.assertAlmostEqual(win_percent(row, chess.WHITE), 55.4)
        self.assertAlmostEqual(win_percent(row, chess.BLACK), 44.6)
        self.assertEqual(win_percent(terminal_row(chess.WHITE), chess.WHITE), 100)
        self.assertEqual(win_percent(terminal_row(chess.WHITE), chess.BLACK), 0)

    def test_bot_auto_claims_only_after_reaching_repetition(self):
        board = build_board({"moves": "g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1".split()})
        self.assertTrue(board.can_claim_threefold_repetition())
        self.assertFalse(game_outcome(board)["over"])
        board.push_uci("f6g8")
        self.assertEqual(game_outcome(board)["reason"], "Threefold repetition")

    def test_bot_auto_claims_only_after_fifty_moves(self):
        board = chess.Board("4k3/8/8/8/8/8/8/R3K3 w - - 99 50")
        self.assertTrue(board.can_claim_fifty_moves())
        self.assertFalse(game_outcome(board)["over"])
        board.push_uci("a1a2")
        self.assertEqual(game_outcome(board)["reason"], "50-move rule")

    def test_retry_replays_from_the_pgn_starting_position(self):
        board = build_board({
            "start_fen": "6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 40",
            "moves": ["g1f1", "g8f8"],
        })
        self.assertEqual(board.fullmove_number, 41)
        self.assertEqual(len(board.move_stack), 2)
        self.assertEqual(phase(board, False), "endgame")

    def test_near_equivalent_alternative_is_not_called_the_only_strong_move(self):
        board = chess.Board()
        best = scored_row("e2e4", chess.engine.Cp(30))
        second = scored_row("c2c4", chess.engine.Cp(-120))
        played = scored_row("d2d4", chess.engine.Cp(35))
        grade = grade_move(board, played["pv"][0], [best, second], played)
        self.assertEqual(grade.classification, "excellent")

    def test_later_mate_detection_does_not_blame_best_move(self):
        board = chess.Board()
        best = scored_row("e2e4", chess.engine.Cp(-500))
        after = scored_row("e7e5", chess.engine.Mate(-5))
        grade = grade_move(board, best["pv"][0], [best], after)
        self.assertEqual(grade.classification, "best")

    def test_empty_terminal_review_uses_missing_metrics(self):
        pgn = (
            '[SetUp "1"]\n[FEN "7k/5K2/6Q1/8/8/8/8/8 b - - 0 1"]\n'
            '[WhiteElo "612"]\n[BlackElo "?"]\n\n1/2-1/2'
        )
        db = PuzzleStore(":memory:")
        self.addCleanup(db._db.close)
        with (patch.object(training, "store", return_value=db),
              patch.object(training, "LEELA") as search,
              patch.object(training, "review_extras", return_value=(None, {})),
              patch.object(training, "persist_review")):
            review = training.full_review({"pgn": pgn})
        search.lines.assert_not_called()
        search.score_move.assert_not_called()
        self.assertEqual(review["result"], "1/2-1/2")
        self.assertEqual(review["recorded_ratings"], {"white": 612, "black": None})
        self.assertEqual(review["summary"]["accuracy"], {"white": None, "black": None})
        self.assertEqual(review["summary"]["acpl"], {"white": None, "black": None})
        self.assertNotIn("game_rating", review["summary"])


if __name__ == "__main__":
    unittest.main()
