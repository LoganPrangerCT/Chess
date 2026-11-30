"""Exercise the backend through service entry points with no live engine or server."""
from functools import partial
from threading import Event
import unittest
from unittest.mock import Mock, patch

import chess
import chess.engine
import chess.pgn

import analysis
import bot_engine
import training
import web_app
from engine import Leela
from grading import grade_move
from review_engine import review_game


def scored(uci, cp):
    return {"pv": [chess.Move.from_uci(uci)], "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE)}


class BackendServiceTests(unittest.TestCase):
    def test_full_review_overlaps_leela_and_review_extras(self):
        extras_started, played_scored = Event(), Event()
        search = Mock()

        def extras(*args, **kwargs):
            extras_started.set()
            self.assertTrue(played_scored.wait(2), "Leela did not score the move alongside review extras")
            return None, {}

        def score_move(*args, **kwargs):
            self.assertTrue(extras_started.wait(2), "Review extras did not start alongside Leela")
            played_scored.set()
            return scored("d2d4", 0)

        search.lines.side_effect = [[scored("e2e4", 0)], [scored("e7e5", 0)]]
        search.score_move.side_effect = score_move
        game = chess.pgn.Game()
        played = game.add_variation(chess.Move.from_uci("d2d4"))
        with (patch.object(training, "LEELA", search),
              patch.object(training, "review_extras", side_effect=extras),
              patch.object(training, "load_book", return_value=None)):
            report = training._analyze_review([game, played])
        self.assertEqual(report["moves"][1]["best_move"], "e2e4")

    def test_coach_review_and_hint_share_the_same_grade_inputs(self):
        game = chess.pgn.Game()
        initial = game.add_variation(chess.Move.from_uci("e2e4"))
        played = initial.add_variation(chess.Move.from_uci("e7e5"))
        replies = [scored("g1f3", -80)]
        starting_lines = [scored("e7e5", -110), scored("c7c5", 0)]
        engine = Mock()
        engine.analyse.side_effect = lambda board, limit, **opts: (
            {} if "multipv" not in opts else starting_lines if len(board.move_stack) == 1 else replies
        )
        search = Leela(lambda: engine)
        payload = {"fen": initial.board().fen(), "moves": ["e2e4"]}

        with (patch.object(analysis, "load_book", return_value=None),
              patch.object(analysis, "tablebase_verdict", return_value=None),
              patch.object(web_app, "analyze", partial(analysis.analyze, search=search)),
              patch.object(web_app, "coach_check", partial(analysis.coach_check, search=search))):
            full_hint = web_app.board_command("analyze", {**payload, "speed": "insight"})
            with patch.object(analysis, "position", wraps=analysis.position) as serialize:
                hint = web_app.board_command("analyze", {**payload, "speed": "insight", "include_pv": False})
                serialize.assert_not_called()
            coach = web_app.coach_request({**payload, "move": "e7e5"})

        # Warmup, one cached position search, and one search for the opponent's replies.
        self.assertEqual([call.args[1].nodes for call in engine.analyse.call_args_list], [None, 900, 450])
        self.assertTrue(full_hint["lines"][0]["pv"])
        self.assertEqual(hint, {**full_hint, "lines": [{**line, "pv": []} for line in full_hint["lines"]]})
        self.assertEqual(hint["lines"][0]["move"], coach["grade"]["best_move"])
        review = review_game([initial, played], search=search)
        self.assertEqual(coach["grade"], {key: review["moves"][1][key] for key in coach["grade"]})
        self.assertEqual(coach["grade"]["class"], "great")
        self.assertTrue(coach["grade"]["engine_best"])
        self.assertEqual(coach["grade"]["win_loss"], 0)
        for legacy in ("verdict", "verdict_kind", "summary", "loss_cp", "best_move", "best_san"):
            self.assertNotIn(legacy, coach)

    def test_maia_great_keeps_engine_rank_even_when_the_runner_up_scores_higher(self):
        board = chess.Board()
        first, second = scored("e2e4", 20), scored("d2d4", 30)
        rows = [first, second]
        top_grade = grade_move(board, first["pv"][0], rows, first, human_probability=.1, human_level=1100)
        second_grade = grade_move(board, second["pv"][0], rows, second, human_probability=.1, human_level=1100)
        self.assertEqual(top_grade.classification, "great")
        self.assertTrue(top_grade.engine_best)
        self.assertEqual(second_grade.classification, "excellent")
        self.assertFalse(second_grade.engine_best)

    def test_coach_keeps_legacy_mate_kind_for_a_blunder(self):
        search = Mock()
        mate_reply = scored("e7e5", 0)
        mate_reply["score"] = chess.engine.PovScore(chess.engine.Mate(-3), chess.WHITE)
        search.lines.side_effect = [[scored("e2e4", 30), scored("d2d4", 0)], [mate_reply]]
        with (patch.object(analysis, "load_book", return_value=None),
              patch.object(analysis, "tablebase_verdict", return_value=None)):
            result = analysis.coach_check(chess.Board(), chess.Move.from_uci("d2d4"), search=search)
        self.assertEqual(result["grade"]["class"], "blunder")
        self.assertFalse(result["grade"]["engine_best"])
        self.assertTrue(result["grade"]["label"].startswith("Walks into mate"))

    def test_puzzle_alternative_uses_grader_threshold(self):
        board = chess.Board()
        data = {"fen": board.fen(), "move": "d2d4", "best": "e2e4"}
        search = Mock()
        for cp, classification, accepted in ((-35, "excellent", True), (-41, "good", False)):
            with self.subTest(cp=cp), patch.object(training, "grade_move", wraps=training.grade_move) as grade:
                search.score_move.side_effect = [scored("e2e4", 0), scored("d2d4", cp)]
                result = training.puzzle_check(data, search=search)
                grade.assert_called_once()
                self.assertEqual(result["grade"]["class"], classification)
                self.assertIs(result["ok"], accepted)
        self.assertLess(result["loss"], 4.0)

    def test_engine_restarts_once_after_engine_termination(self):
        first, second = Mock(), Mock()
        line = scored("e2e4", 10)
        first.analyse.side_effect = [{}, chess.engine.EngineTerminatedError("process stopped")]
        second.analyse.side_effect = [{}, [line]]
        factory = Mock(side_effect=[first, second])
        search = Leela(factory)

        factory.assert_not_called()
        self.assertEqual(search.lines(chess.Board(), "review"), [line])
        self.assertEqual(factory.call_count, 2)
        first.close.assert_called_once_with()
        second.close.assert_not_called()
        self.assertEqual(search.status()["status"], "ready")

    def test_bot_samples_maia_before_searching_leela(self):
        board = chess.Board()
        best, played = scored("e2e4", 10), scored("d2d4", 0)
        calls = Mock()
        calls.sample.return_value = (played["pv"][0], {})
        calls.search.lines.return_value = [best]
        calls.search.score_move.return_value = played
        with (patch.object(bot_engine.maia_engine, "available", return_value=True),
              patch.object(bot_engine.maia_engine.MAIA, "choose", calls.sample)):
            move, _, scored_move, _ = bot_engine.choose_bot_move(board, 1500, search=calls.search)
        self.assertEqual(move, played["pv"][0])
        self.assertIs(scored_move, played)
        self.assertEqual([call[0] for call in calls.mock_calls], ["sample", "search.lines", "search.score_move"])

    def test_engine_gives_up_after_second_crash(self):
        first, second = Mock(), Mock()
        for engine in (first, second):
            engine.analyse.side_effect = [{}, chess.engine.EngineTerminatedError("process stopped")]
        factory = Mock(side_effect=[first, second])
        search = Leela(factory)

        with self.assertRaisesRegex(RuntimeError, "Leela stopped"):
            search.lines(chess.Board(), "review")
        self.assertEqual(factory.call_count, 2)
        first.close.assert_called_once_with()
        second.close.assert_called_once_with()
        self.assertEqual(search.status()["status"], "error")

    def test_static_script_routes_accept_only_expected_paths(self):
        for path in ("/app.js", "/js/core.js"):
            with (
                self.subTest(path=path),
                patch("pathlib.Path.is_file", return_value=True),
                patch("pathlib.Path.read_bytes", autospec=True, return_value=b"script") as read,
            ):
                handler = Mock(path=path)
                web_app.Handler.do_GET(handler)
                read.assert_called_once_with(web_app.ROOT / "web" / path[1:])
                handler.body.assert_called_once_with(200, b"script", "text/javascript; charset=utf-8")
        for path in ("/js/missing.js", "/js/../app.js", "/js/UPPER.js", "/js/core2.js"):
            with self.subTest(path=path), patch("pathlib.Path.is_file", return_value=False):
                handler = Mock(path=path)
                web_app.Handler.do_GET(handler)
                handler.json.assert_called_once_with({"error": "Page not found."}, 404)

    def test_legacy_script_route_bundles_the_split_frontend(self):
        handler = Mock(path="/app.js")
        with (patch("pathlib.Path.is_file", return_value=False),
              patch("pathlib.Path.read_bytes", autospec=True, side_effect=lambda path: path.stem.encode())):
            web_app.Handler.do_GET(handler)
        handler.body.assert_called_once_with(
            200, b"core\n;\nboard\n;\nscanner\n;\nreview\n;\nplay\n;\npuzzles\n;\nlibrary\n;\napp",
            "text/javascript; charset=utf-8",
        )
