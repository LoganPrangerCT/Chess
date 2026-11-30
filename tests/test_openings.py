"""Unit tests for openings.py."""
from __future__ import annotations

import time
import unittest

import chess

from openings import BOOK, OpeningBook


class TestOpeningBook(unittest.TestCase):
    def test_lazy_load_and_speed(self) -> None:
        book = OpeningBook()
        self.assertFalse(book._loaded)
        t0 = time.perf_counter()
        self.assertTrue(book.is_book(chess.Board()))
        elapsed = time.perf_counter() - t0
        self.assertTrue(book._loaded)
        self.assertLess(elapsed, 2.0)

    def test_is_book(self) -> None:
        self.assertTrue(BOOK.is_book(chess.Board()))

        board = chess.Board()
        board.push_san("e4")
        self.assertTrue(BOOK.is_book(board))

        board = chess.Board()
        for san in ("e4", "c6", "d4", "d5"):
            board.push_san(san)
        self.assertTrue(BOOK.is_book(board))

        absurd = chess.Board()
        for san in ("h4", "h5", "Rh3", "Rh6", "Rg3", "Rg6"):
            absurd.push_san(san)
        self.assertFalse(BOOK.is_book(absurd))

    def test_classify_exact_and_transposition(self) -> None:
        res = BOOK.classify("e2e4 c7c6 d2d4 d7d5 e4e5".split())
        self.assertIsNotNone(res)
        self.assertIn("Caro-Kann Defense: Advance Variation", res["name"])
        self.assertEqual(res["family"], "Caro-Kann Defense")
        self.assertEqual(res["eco"], "B12")
        self.assertEqual(res["ply"], 5)

        transposed = BOOK.classify(["g1f3", "d7d5", "d2d4"])
        self.assertIsNotNone(transposed)
        self.assertEqual(transposed["eco"], "D02")
        self.assertEqual(transposed["family"], "Queen's Pawn Game")
        self.assertEqual(transposed["ply"], 3)

        self.assertIsNone(BOOK.classify([]))

    def test_suggest_color_and_families(self) -> None:
        self.assertEqual(BOOK.suggest_color("Caro-Kann Defense"), "black")
        self.assertEqual(BOOK.suggest_color("Italian Game"), "white")
        self.assertEqual(BOOK.suggest_color("Ruy Lopez"), "white")
        self.assertEqual(BOOK.suggest_color("Sicilian Defense"), "black")

        fams = BOOK.families()
        self.assertGreater(len(fams), 50)
        names = [f["family"] for f in fams]
        self.assertEqual(names, sorted(names))
        caro = next(f for f in fams if f["family"] == "Caro-Kann Defense")
        self.assertEqual(caro["eco"], "B10")
        self.assertEqual(caro["color"], "black")
        self.assertEqual(caro["moves"], "1. e4 c6")
        self.assertGreater(caro["lines"], 10)

        with self.assertRaises(ValueError):
            BOOK.suggest_color("Nonexistent Opening Family")

    def test_drill(self) -> None:
        start = BOOK.drill("Caro-Kann Defense", [], "white")
        self.assertEqual(start["to_move"], "white")
        self.assertTrue(start["user_turn"])
        self.assertTrue(start["in_book"])
        self.assertFalse(start["complete"])
        self.assertIsNone(start["line"])
        move_ucis = {m["uci"] for m in start["moves"]}
        self.assertIn("e2e4", move_ucis)
        e4_entry = next(m for m in start["moves"] if m["uci"] == "e2e4")
        self.assertEqual(e4_entry["san"], "e4")
        self.assertGreater(e4_entry["weight"], 10)
        self.assertLessEqual(len(e4_entry["names"]), 3)

        after_e4 = BOOK.drill("Caro-Kann Defense", ["e2e4"], "black")
        self.assertEqual(after_e4["to_move"], "black")
        self.assertTrue(after_e4["user_turn"])
        self.assertTrue(after_e4["in_book"])
        self.assertIn("c7c6", {m["uci"] for m in after_e4["moves"]})

        after_c6 = BOOK.drill("Caro-Kann Defense", ["e2e4", "c7c6"], "white")
        self.assertEqual(after_c6["line"], {"eco": "B10", "name": "Caro-Kann Defense"})
        self.assertFalse(after_c6["complete"])

        deviated = BOOK.drill("Caro-Kann Defense", ["d2d4"], "white")
        self.assertFalse(deviated["in_book"])
        self.assertEqual(deviated["moves"], [])
        self.assertTrue(deviated["complete"])

        # Deep leaf line ends cleanly with complete=True and in_book=True
        leaf = BOOK.drill("Caro-Kann Defense", ["e2e4", "c7c6", "d2d4", "d7d5", "e4e5", "c8f5"], "white")
        self.assertTrue(leaf["in_book"])
        self.assertIsNotNone(leaf["line"])

        # Find an actual terminal line of Caro-Kann to verify complete=True while in_book=True
        terminal = min(
            (ln for ln in BOOK._families["Caro-Kann Defense"] if ln.name == "Caro-Kann Defense: Hillbilly Attack, Schaeffer Gambit"),
            key=lambda ln: len(ln.ucis),
        )
        end_state = BOOK.drill("Caro-Kann Defense", list(terminal.ucis), "black")
        self.assertTrue(end_state["in_book"])
        self.assertTrue(end_state["complete"])
        self.assertEqual(end_state["line"], {"eco": terminal.eco, "name": terminal.name})

        with self.assertRaises(ValueError):
            BOOK.drill("Not A Real Family", [], "white")


if __name__ == "__main__":
    unittest.main()
