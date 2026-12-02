import csv
import io
import math
import socket
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import chess
import zstandard

import training
from coach_lessons import lesson_feedback
from puzzles import LICHESS_URL, PuzzleStore, download_lichess, tag_themes


HEADERS = (
    "PuzzleId", "FEN", "Moves", "Rating", "RatingDeviation", "Popularity",
    "NbPlays", "Themes", "GameUrl", "OpeningTags", "DailyDate",
)
PUZZLE_KEYS = {
    "id", "source", "fen", "setup_move", "solution", "rating",
    "themes", "title", "game_url", "meta", "due",
}


class PuzzleStoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.path = self.root / "nested" / "workspace.db"
        self.store = PuzzleStore(self.path)
        self.addCleanup(self.store._db.close)

    def write_archive(self, rows, name="puzzles.csv.zst"):
        csv_text = io.StringIO(newline="")
        writer = csv.DictWriter(csv_text, fieldnames=HEADERS)
        writer.writeheader()
        for puzzle_id, rating, themes, *overrides in rows:
            row = {
                "PuzzleId": puzzle_id, "FEN": chess.STARTING_FEN, "Moves": "e2e4 e7e5 g1f3 b8c6",
                "Rating": rating, "RatingDeviation": 100, "Popularity": 80, "NbPlays": 200,
                "Themes": themes, "GameUrl": "https://lichess.org/synthetic#1",
                "OpeningTags": "Kings_Pawn_Game", "DailyDate": "2026-01-01",
            }
            for override in overrides:
                row.update(override)
            writer.writerow(row)
        path = self.root / name
        path.write_bytes(zstandard.ZstdCompressor().compress(csv_text.getvalue().encode("utf-8")))
        return path

    def save_game(self, key="bot-1", moves=None, **overrides):
        return self.store.save_game(key, **{
            "source": "bot", "white": "Player", "black": "Engine", "result": "*", "player_color": "white",
            "moves": ["e2e4"] if moves is None else moves, **overrides,
        })

    def add_game_puzzle(self):
        board = chess.Board("4k3/2q5/5r2/8/8/4N3/8/4K3 w - - 0 18")
        start = board.fen()
        board.push_uci("e3c2")
        after_white = board.fen()
        board.push_uci("c7c2")
        game_id = self.save_game(moves=["e3c2", "c7c2"], start_fen=start)
        review = [
            {"ply": 0, "mover": None, "class": None},
            {
                "ply": 1, "mover": "white", "class": "blunder", "uci": "e3c2", "san": "Nc2",
                "best_move": "e3d5", "best_san": "Nd5", "explanation": "The knight can fork.",
                "pv": [{"move": "e3d5"}],
            },
            {"ply": 2, "mover": "black", "class": "mistake", "uci": "c7c2", "best_move": "e8f7"},
        ]
        fens = [start, after_white, board.fen()]
        self.assertEqual(self.store.add_game_puzzles(game_id, review, fens, "white", 1450), 1)
        self.assertEqual(self.store.add_game_puzzles(game_id, review, fens, "white", 1650), 0)
        return f"G{game_id}-1", start

    def test_schema_and_profile(self):
        with sqlite3.connect(self.path) as connection:
            self.addCleanup(connection.close)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            tables = set(connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
            self.assertTrue({(name,) for name in (
                "profile", "games", "puzzles", "puzzle_themes", "progress", "attempts",
            )} <= tables)
        self.assertEqual(self.store.get_profile("unknown", 5), 5)
        self.store.set_profile("rush_best", 9)
        self.store.set_profile("preferences", {"enabled": True, "themes": ["fork"]})
        self.assertEqual(self.store.get_profile("preferences"), {"enabled": True, "themes": ["fork"]})
        stats = self.store.stats()
        self.assertEqual(stats["rush_best"], 9)
        self.assertEqual((stats["rating"], stats["rd"], stats["history"]), (1200, 350, []))
        self.assertEqual((stats["total_attempts"], stats["due_count"], stats["lichess_count"]), (0, 0, 0))

    def test_review_cache_expires_after_a_day_and_reuses_background_work(self):
        nodes = training._nodes_from_uci_list(["e2e4"])
        report = {"moves": [], "summary": {}}
        with (patch.object(training, "store", return_value=self.store),
              patch.object(training, "persist_review"),
              patch.object(training, "_analyze_review", return_value=report) as analyze):
            with patch("puzzles.time.time", return_value=100_000):
                training._cached_review(nodes, background=True)
            with patch("puzzles.time.time", return_value=186_399):
                result = training.full_review({"moves": ["e2e4"], "title": "Reopened", "include_nodes": True})
                self.assertEqual(result["title"], "Reopened")
                self.assertEqual(len(result["nodes"]), 2)
                analyze.assert_called_once()
                training.full_review({"moves": ["e2e4"], "result": "1/2-1/2"})
                training.full_review({"moves": ["d2d4"]})
                self.assertEqual(analyze.call_count, 3)
            with patch("puzzles.time.time", return_value=186_400):
                training.full_review({"moves": ["e2e4"]})
                self.assertEqual(analyze.call_count, 4)

    def test_simultaneous_requests_share_an_inflight_review(self):
        nodes = training._nodes_from_uci_list(["e2e4"])
        first_started, second_checked_cache = Event(), Event()
        cached = self.store.get_cached_review

        def lookup(key):
            result = cached(key)
            if first_started.is_set():
                second_checked_cache.set()
            return result

        def analyze(*args, **kwargs):
            first_started.set()
            self.assertTrue(second_checked_cache.wait(3))
            return {"moves": [], "summary": {}}

        with (patch.object(self.store, "get_cached_review", side_effect=lookup),
              patch.object(training, "store", return_value=self.store),
              patch.object(training, "_analyze_review", side_effect=analyze) as engine,
              ThreadPoolExecutor(max_workers=2) as workers):
            first = workers.submit(training._cached_review, nodes, background=True)
            self.assertTrue(first_started.wait(3))
            second = workers.submit(training._cached_review, nodes)
            self.assertEqual(first.result(timeout=3), second.result(timeout=3))
            engine.assert_called_once()

    def test_save_game_upsert_and_review_reset(self):
        later = self.save_game(played_at="2026-01-02T00:00:00Z", meta={"bot": "Engine"})
        early = self.save_game("archive", source="chesscom", player_color=None, played_at=1767225600)
        self.assertIsNone(self.store.get_game(999))
        self.assertEqual([game["id"] for game in self.store.unreviewed_games()], [early, later])
        self.assertEqual([game["id"] for game in self.store.recent_games()], [later, early])
        self.store.mark_reviewed(later, {"rating": 1420})
        self.assertEqual(self.store.game_stats(), {"total": 2, "reviewed": 1, "pending": 1})
        self.assertEqual(self.save_game(meta={"updated": True}), later)
        game = self.store.get_game(later)
        self.assertIs(game["reviewed"], True)
        self.assertEqual(game["estimate"], {"rating": 1420})
        self.assertEqual(game["meta"], {"updated": True})

        self.assertEqual(self.save_game(moves=["d2d4"]), later)
        game = self.store.get_game(later)
        self.assertEqual(game["moves"], ["d2d4"])
        self.assertEqual(game["start_fen"], chess.STARTING_FEN)
        self.assertIs(game["reviewed"], False)
        self.assertIsNone(game["estimate"])

    def test_add_game_puzzles_and_return_metadata(self):
        puzzle_id, start = self.add_game_puzzle()
        puzzle = self.store.next_puzzle("mine")
        self.assertEqual(set(puzzle), PUZZLE_KEYS)
        self.assertEqual(puzzle["id"], puzzle_id)
        self.assertEqual(puzzle["source"], "game")
        self.assertEqual(puzzle["fen"], start)
        self.assertEqual(puzzle["rating"], 1450)
        self.assertEqual(puzzle["solution"], ["e3d5"])
        self.assertIsNone(puzzle["setup_move"])
        self.assertIsNone(puzzle["game_url"])
        self.assertFalse(puzzle["due"])
        self.assertEqual(puzzle["title"], "Player vs Engine · move 1")
        self.assertEqual(puzzle["themes"], ["endgame", "fork"])
        self.assertEqual(puzzle["meta"], {
            "played": "e3c2", "played_san": "Nc2", "best_san": "Nd5", "class": "blunder",
            "explanation": "The knight can fork.", "game_id": 1, "ply": 1, "line": ["e3d5"], "reply": None,
        })
        self.assertEqual(self.store.next_puzzle()["id"], puzzle_id)
        self.assertIsNone(self.store.next_puzzle("mine", exclude=[puzzle_id]))

    def test_coach_hides_solution_and_schedules_retry(self):
        game_id = self.save_game(moves=["a2a3"])
        self.store.add_game_puzzles(game_id, [{
            "ply": 1, "mover": "white", "class": "mistake", "uci": "a2a3", "san": "a3",
            "best_move": "g1f3", "best_san": "Nf3", "explanation": "Develop a knight.",
            "pv": [{"move": "g1f3"}, {"move": "d7d5"}],
        }], [chess.STARTING_FEN], "white")
        self.store.mark_reviewed(game_id)
        with patch.object(training, "store", return_value=self.store):
            with patch("puzzles.time.time", return_value=100_000):
                lesson = training.coach_next({})["lesson"]
                self.assertEqual(lesson["theme"], "development")
                self.assertNotIn("solution", lesson)
                self.assertNotIn("meta", lesson)
                revealed = training.coach_answer({"id": lesson["id"]})
                self.assertFalse(revealed["accepted"])
                self.assertIn("develops your knight", revealed["insight"])
                self.assertEqual([step["san"] for step in revealed["line"]], ["Nf3", "d5"])
                self.assertIsNone(training.coach_next({"game_key": "bot-1"})["lesson"])
                training.coach_answer({"id": lesson["id"]})

            with patch("puzzles.time.time", return_value=revealed["next_due"] + 1):
                due = training.coach_next({})["lesson"]
                self.assertTrue(due["due"])
                solved = training.coach_answer({"id": due["id"], "move": "g1f3"})
                self.assertTrue(solved["accepted"])
                self.assertEqual(solved["next_due"], revealed["next_due"] + 1 + 86400)
        attempts = self.store._db.execute("SELECT COUNT(*) FROM attempts WHERE mode = 'coach'").fetchone()[0]
        self.assertEqual(attempts, 2)
        self.assertEqual(self.store.stats()["total_attempts"], 0)
        self.assertEqual(self.store.stats()["rating"], 1200)

    def test_coach_finds_a_different_position_with_the_same_motif(self):
        puzzle_id, _ = self.add_game_puzzle()
        archive = self.write_archive([("same", 1200, "fork"), ("other", 1200, "skewer")])
        self.store.import_lichess(archive)
        self.store.record_result(puzzle_id, True, rated=False, mode="coach")
        for i in range(20):
            self.store.record_result(f"unrelated-{i}", False, rated=False, themes=[f"unrelated{i}", "short"])
        with patch.object(training, "store", return_value=self.store):
            result = training.coach_next({"theme": "fork"})
            related = result["lesson"]
            solved = training.coach_answer({"id": related["id"], "move": "e7e5", "game_test": True})
        self.assertEqual((related["source"], related["id"], related["theme"]), ("lichess", "Lsame", "fork"))
        self.assertEqual(result["progress"]["focus"][0]["theme"], "fork")
        with patch("puzzles.time.time", return_value=solved["next_due"] + 1):
            self.assertIsNone(self.store.next_puzzle("due"))
        self.assertEqual(self.store.stats()["streak"], 0)

    def test_coach_retries_then_tests_the_follow_up(self):
        game_id = self.save_game(moves=["a2a3"])
        self.store.add_game_puzzles(game_id, [{
            "ply": 1, "mover": "white", "class": "good", "uci": "a2a3", "san": "a3",
            "best_move": "g1f3", "best_san": "Nf3", "explanation": "Develop a knight.",
            "pv": [{"move": uci} for uci in ("g1f3", "d7d5", "d2d4")],
        }], [chess.STARTING_FEN], "white")
        with (patch.object(training, "store", return_value=self.store),
              patch.object(training, "puzzle_check", return_value={"ok": False, "reply": "d7d5"})):
            lesson = training.coach_next({})["lesson"]
            retry = training.coach_answer({"id": lesson["id"], "move": "a2a3"})
            self.assertEqual((retry["state"], retry["hint"]), ("retry", "g1"))
            self.assertNotIn("line", retry)
            saved = self.store._db.execute("SELECT attempts, last_result FROM coach_progress").fetchone()
            self.assertEqual(tuple(saved), (1, 0))

        with patch.object(training, "store", return_value=self.store):
            continued = training.coach_answer({"id": lesson["id"], "move": "g1f3", "retry": True})
            self.assertEqual(continued["state"], "continue")
            self.assertEqual(continued["reply"]["san"], "d5")
            solved = training.coach_answer({"id": lesson["id"], "step": 2, "move": "d2d4", "assisted": True})
            self.assertEqual(solved["state"], "done")
            self.assertTrue(solved["accepted"])
            self.assertFalse(solved["clean"])
            self.assertEqual(self.store._db.execute("SELECT attempts FROM coach_progress").fetchone()[0], 1)
            self.assertIn("leaves that piece on its starting rank", solved["insight"])
            transfer = training.coach_next({"theme": "development", "fresh": True})["lesson"]
            self.assertEqual(transfer["source"], "coach")
            answer = self.store.get_puzzle(transfer["id"])["solution"][0]
            result = training.coach_answer({"id": transfer["id"], "move": answer, "game_test": True})
            self.assertTrue(result["clean"])

    def test_coach_scopes_games_and_tracks_a_later_recognition(self):
        early = self.save_game(moves=["a2a3"], played_at=100)
        late = self.save_game("later", moves=["g1f3"], played_at=200)
        review = {"ply": 1, "mover": "white", "best_move": "g1f3", "best_san": "Nf3",
                  "explanation": "Development", "pv": [{"move": "g1f3"}]}
        self.store.add_game_puzzles(early, [{**review, "uci": "a2a3", "san": "a3", "class": "mistake"}],
                                    [chess.STARTING_FEN], "white")
        self.store.mark_reviewed(early)
        self.store.add_game_puzzles(late, [{**review, "uci": "g1f3", "san": "Nf3", "class": "best"}],
                                    [chess.STARTING_FEN], "white")
        with patch.object(training, "store", return_value=self.store):
            self.assertEqual(training.coach_next({"game_key": "later"})["progress"]["game_status"], "pending")
            self.store.mark_reviewed(late)
            later = training.coach_next({"game_key": "later"})
            self.assertIsNone(later["lesson"])
            self.assertEqual(later["progress"]["game_patterns"], [{"theme": "development", "found": 1, "missed": 0}])
            self.assertEqual(training.coach_next({"game_key": "bot-1"})["lesson"]["id"], f"G{early}-1")

    def test_coach_explains_a_fork_at_the_move_that_sets_it_up(self):
        board = chess.Board("4k3/3q1p2/8/8/2B5/5N2/8/6K1 w - - 0 1")
        line = ["c4f7", "e8f7", "f3e5", "f7e7", "e5d7"]
        result = lesson_feedback(board, {"solution": line, "meta": {}}, None, False)
        self.assertIn("Ne5+, a fork that takes the queen on d7", result["insight"])
        self.assertEqual(len(result["line"]), 5)

    def test_import_filters_and_reads_header(self):
        archive = self.write_archive([
            ("abc12", 1200, "fork opening"),
            ("def34", 1300, "fork hangingPiece"),
            ("unpopular", 1450, "skewer", {"Popularity": 79}),
            ("unplayed", 1450, "skewer", {"NbPlays": 199}),
            ("uncertain", 1450, "skewer", {"RatingDeviation": 101}),
        ])
        events = []
        self.assertEqual(self.store.import_lichess(archive, progress=lambda *event: events.append(event)), 2)
        self.assertEqual(events[-1], (archive.stat().st_size, archive.stat().st_size, 2))
        self.assertEqual(self.store.import_lichess(archive), 2)
        self.assertEqual(self.store.themes_list(), [
            {"theme": "fork", "count": 2},
            {"theme": "hangingPiece", "count": 1},
            {"theme": "opening", "count": 1},
        ])
        puzzle = self.store.next_puzzle("theme", theme="opening")
        self.assertEqual(puzzle, {
            "id": "Labc12", "source": "lichess", "fen": chess.STARTING_FEN,
            "setup_move": "e2e4", "solution": ["e7e5", "g1f3", "b8c6"], "rating": 1200,
            "themes": ["fork", "opening"], "title": "Lichess puzzle #abc12",
            "game_url": "https://lichess.org/synthetic#1", "meta": {}, "due": False,
        })

    def test_import_reservoir_cap_and_repeatability(self):
        archive = self.write_archive([(str(index), 1200 + index, "fork") for index in range(12)] + [
            ("nextBucket", 1300, "pin"),
        ])
        self.assertEqual(self.store.import_lichess(archive, per_bucket=2), 3)
        puzzles = []
        for _ in range(3):
            puzzle = self.store.next_puzzle(exclude=puzzles)
            puzzles.append(puzzle["id"])
        self.assertEqual(set(puzzles), {"L6", "L9", "LnextBucket"})
        self.assertEqual(self.store.import_lichess(archive, per_bucket=2), 3)
        self.assertIsNone(self.store.next_puzzle(exclude=puzzles))

    def test_selection_modes_exclude_and_cooldown(self):
        game_id, _ = self.add_game_puzzle()
        archive = self.write_archive([("easy", 500, "fork"), ("hard", 1250, "pin")])
        self.store.import_lichess(archive)
        self.assertIsNone(self.store.next_puzzle("due"))

        now = 1_800_000_000
        with patch("puzzles.time.time", return_value=now), patch("puzzles.random.gauss", return_value=1250):
            with patch("puzzles.random.random", return_value=1):
                adaptive = self.store.next_puzzle()
            self.assertEqual(adaptive["id"], "Lhard")
            self.assertEqual(self.store.next_puzzle("theme", theme="fork")["id"], "Leasy")
            self.assertIsNone(self.store.next_puzzle("theme", theme="fork", exclude=["Leasy"]))
            self.assertIsNone(self.store.next_puzzle("theme", theme="skewer"))
            rush = self.store.next_puzzle("rush")
            self.assertEqual(rush["id"], "Leasy")
            self.assertEqual(self.store.next_puzzle("rush", exclude=["Leasy"])["id"], "Lhard")
            self.assertEqual(self.store.next_puzzle("mine")["id"], game_id)

            self.store.record_result(game_id, True)
            self.store.record_result("Leasy", False)
            self.store.record_result("Lhard", True)
            self.assertIsNone(self.store.next_puzzle("mine"))
            self.assertIsNone(self.store.next_puzzle("rush"))
            self.assertIsNone(self.store.next_puzzle())

        with patch("puzzles.time.time", return_value=now + 601):
            due = self.store.next_puzzle("due")
            self.assertEqual(due["id"], "Leasy")
            self.assertTrue(due["due"])
            self.assertEqual(self.store.next_puzzle("due", exclude=["Leasy"]), due)
            with patch("puzzles.random.random", return_value=0):
                self.assertIsNone(self.store.next_puzzle(exclude=["Leasy"]))
            self.assertEqual(self.store.stats()["due_count"], 1)
        with patch("puzzles.time.time", return_value=now + 1201):
            self.assertEqual(self.store.next_puzzle("mine")["id"], game_id)
            self.assertFalse(self.store.next_puzzle("mine")["due"])
        with patch("puzzles.time.time", return_value=now + 86401):
            self.assertTrue(self.store.next_puzzle("mine")["due"])
            self.assertEqual(self.store.next_puzzle("due")["id"], "Leasy")
            self.assertEqual(self.store.stats()["due_count"], 2)
            with patch("puzzles.random.random", return_value=0):
                self.assertEqual(self.store.next_puzzle(exclude=["Leasy"])["id"], game_id)
        for puzzle in (adaptive, rush, due):
            self.assertEqual(set(puzzle), PUZZLE_KEYS)

    def test_mine_returns_due_puzzle_after_recent_miss_even_if_excluded(self):
        puzzle_id, _ = self.add_game_puzzle()
        now = 1_800_000_000
        with patch("puzzles.time.time", return_value=now):
            self.store.record_result(puzzle_id, False)
            with self.store._db:
                self.store._db.execute(
                    "UPDATE progress SET due_at = ? WHERE puzzle_id = ?", (now - 1, puzzle_id)
                )
            puzzle = self.store.next_puzzle("mine", exclude=[puzzle_id])
        self.assertEqual(puzzle["id"], puzzle_id)
        self.assertTrue(puzzle["due"])

    def test_scheduling_and_rating(self):
        game_id, _ = self.add_game_puzzle()
        self.store.import_lichess(self.write_archive([("test", 1200, "fork")]))
        now = time.time()
        with patch("puzzles.time.time", return_value=now):
            first = self.store.record_result("Ltest", True, mode="adaptive", time_ms=1500)
            self.assertGreater(first["rating"], 1200)
            self.assertGreater(first["delta"], 0)
            self.assertLess(first["rd"], 350)
            self.assertIsNone(first["next_due"])
            failed = self.store.record_result("Ltest", False)
            self.assertLess(failed["rating"], first["rating"])
            self.assertLess(failed["delta"], 0)
            self.assertEqual(failed["next_due"], now + 600)
            self.assertEqual(failed["streak"], 0)
            lapse = self.store.record_result("Ltest", False, rated=False)
            self.assertEqual(lapse["rating"], failed["rating"])
            self.assertEqual(lapse["next_due"], now + 86400)
            second = self.store.record_result("Ltest", True, rated=False)
            self.assertEqual(second["next_due"], now + 3 * 86400)
            third = self.store.record_result("Ltest", True, rated=False)
            self.assertAlmostEqual(third["next_due"] - now, 3 * 2.2 * 86400, places=4)

            game = self.store.record_result(game_id, True)
            self.assertEqual(game["next_due"], now + 86400)
            self.assertEqual(game["streak"], 3)
            self.assertEqual(game["best_streak"], 3)
            self.assertEqual((game["rating"], game["rd"], game["delta"]), (failed["rating"], failed["rd"], 0))
            stats = self.store.stats()
        self.assertEqual(stats["history"], [first["rating"], failed["rating"]])
        self.assertEqual((stats["attempts_today"], stats["solved_today"], stats["total_attempts"]), (6, 4, 6))
        self.assertAlmostEqual(stats["success_rate"], 4 / 6)
        self.assertEqual((stats["game_puzzles"], stats["lichess_count"]), (1, 1))
        attempt = self.store._db.execute("SELECT * FROM attempts WHERE id = 1").fetchone()
        self.assertEqual((attempt["themes"], attempt["mode"], attempt["time_ms"]), ("fork", "adaptive", 1500))

    def test_rating_deviation_inactivity_and_history_limit(self):
        now = 1_800_000_000
        with patch("puzzles.time.time", return_value=now):
            for attempt in range(80):
                result = self.store.record_result("Ltest", attempt % 2 == 0)
            self.assertEqual(result["rd"], 60)
            self.assertEqual(len(self.store.stats()["history"]), 60)
        with patch("puzzles.time.time", return_value=now + 90 * 86400):
            result = self.store.record_result("Ltest", True)
        self.assertGreater(result["rd"], 60)
        self.assertLessEqual(result["rd"], 350)
        self.assertEqual(len(self.store.stats()["history"]), 60)

    def test_weak_themes_ordering_and_game_weight(self):
        self.add_game_puzzle()
        self.store.import_lichess(self.write_archive([("test", 1200, "pin fork opening")]))
        for _ in range(4):
            self.store.record_result("O:drill", True, themes=["pin", "opening"])
            self.store.record_result("O:drill", False, themes=["fork", "fork", "skewer", "endgame"])
        weak = self.store.weak_themes()
        self.assertEqual([theme["theme"] for theme in weak], ["fork", "pin"])
        self.assertEqual(weak[0]["attempts"], 4)
        self.assertEqual(weak[0]["from_games"], 1)
        self.assertEqual(weak[0]["success_rate"], 2 / 7)
        self.assertAlmostEqual(weak[0]["weight"], 1 - 2 / 7 + 0.15 * math.log(2) + 0.05)
        self.assertEqual(weak[1]["success_rate"], 6 / 7)
        self.assertEqual(self.store.weak_themes(1), weak[:1])
        self.assertEqual(self.store.stats()["total_attempts"], 8)
        self.assertIsNone(self.store.next_puzzle("due"))

    def test_results_are_atomic_across_threads(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.store.record_result("O:drill", True), range(20)))
        self.assertEqual(sorted(result["streak"] for result in results), list(range(1, 21)))
        self.assertEqual(self.store.stats()["total_attempts"], 20)


class ThemeTests(unittest.TestCase):
    def test_mate_in_one_with_legal_prefix(self):
        board = chess.Board("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 30")
        before = board.fen()
        self.assertEqual(tag_themes(board, "a1a8", ["a1a8", "garbage"]), ["endgame", "mate", "mateIn1"])
        self.assertEqual(tag_themes(board, "a1a8", ["a1b2", "a1a8"]), ["endgame"])
        self.assertEqual(board.fen(), before)

    def test_knight_fork(self):
        board = chess.Board("4k3/2q5/5r2/8/8/4N3/8/4K3 w - - 0 18")
        self.assertEqual(tag_themes(board, "e3d5", ["e3d5"]), ["endgame", "fork"])

    def test_hanging_piece_and_defended_piece(self):
        hanging = chess.Board("4k3/q7/8/8/8/8/8/R3K3 w - - 0 25")
        defended = chess.Board("q3k3/r7/8/8/8/8/8/R3K3 w - - 0 25")
        self.assertEqual(tag_themes(hanging, "a1a7", ["a1a7"]), ["endgame", "hangingPiece"])
        self.assertEqual(tag_themes(defended, "a1a7", ["a1a7"]), ["endgame"])

    def test_promotion_and_phase(self):
        board = chess.Board("7k/P7/8/8/8/8/8/7K w - - 0 40")
        self.assertEqual(tag_themes(board, "a7a8q", ["a7a8q"]), ["endgame", "promotion"])
        board = chess.Board()
        self.assertEqual(tag_themes(board, "e2e4", ["e2e4"]), ["opening"])
        board.fullmove_number = 11
        self.assertEqual(tag_themes(board, "e2e4", ["e2e4"]), ["middlegame"])


class DownloadTests(unittest.TestCase):
    def test_download_publishes_complete_file(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "4"}

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dest = folder / "nested" / "puzzles.csv.zst"
        events = []
        with patch("puzzles.urlopen", return_value=Response(b"test")) as open_url:
            download_lichess(dest, lambda *event: events.append(event))
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, LICHESS_URL)
        self.assertEqual(request.get_header("User-agent"), "ChessWorkspace/1.0")
        self.assertEqual(dest.read_bytes(), b"test")
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        self.assertEqual(events, [(4, 4)])

        with patch("puzzles.urlopen", return_value=Response(b"bad")):
            with self.assertRaises(OSError):
                download_lichess(dest)
        self.assertEqual(dest.read_bytes(), b"test")

    def test_download_read_timeout_leaves_no_final_file(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "8"}

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dest = folder / "puzzles.csv.zst"
        response = Response()
        with patch.object(response, "read", side_effect=[b"part", socket.timeout("stalled")]):
            with patch("puzzles.urlopen", return_value=response) as open_url:
                with self.assertRaisesRegex(socket.timeout, "stalled"):
                    download_lichess(dest)
        self.assertEqual(open_url.call_args.kwargs, {"timeout": 30})
        self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
