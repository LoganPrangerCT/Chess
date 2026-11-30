"""Unit tests for tablebase.py (no network)."""
from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
import urllib.error

import chess

import tablebase


def _fake_response(payload: dict):
    raw = json.dumps(payload).encode("utf-8")

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    return _Resp(raw)


class TestTablebase(unittest.TestCase):
    def setUp(self) -> None:
        with tablebase._LOCK:
            tablebase._CACHE.clear()
            tablebase._BACKOFF_UNTIL = 0.0

    def test_normalize_and_invert(self) -> None:
        expected_norm = {
            "win": "win",
            "syzygy-win": "win",
            "maybe-win": "win",
            "cursed-win": "draw",
            "blessed-loss": "draw",
            "draw": "draw",
            "loss": "loss",
            "syzygy-loss": "loss",
            "maybe-loss": "loss",
            "unknown": None,
            None: None,
            "bogus": None,
        }
        for cat, out in expected_norm.items():
            self.assertEqual(tablebase.normalize(cat), out, msg=cat)

        self.assertEqual(tablebase.invert("win"), "loss")
        self.assertEqual(tablebase.invert("loss"), "win")
        self.assertEqual(tablebase.invert("draw"), "draw")
        self.assertIsNone(tablebase.invert(None))

    def test_eligible(self) -> None:
        # Valid 3-piece KQ vs K without castling rights
        kq_k = chess.Board("4k3/8/8/8/8/8/3Q4/4K3 w - - 0 1")
        self.assertTrue(tablebase.eligible(kq_k))

        # Castling rights disqualify even with <=7 pieces
        castling = chess.Board("4k2r/8/8/8/8/8/8/4K2R w Kk - 0 1")
        self.assertFalse(tablebase.eligible(castling))

        # 8 pieces disqualifies
        eight_pieces = chess.Board("4k3/pppp4/8/8/8/8/P7/4K2Q w - - 0 1")
        self.assertEqual(chess.popcount(eight_pieces.occupied), 8)
        self.assertFalse(tablebase.eligible(eight_pieces))

        # Game over (checkmate) disqualifies
        mate = chess.Board("4k3/4Q3/4K3/8/8/8/8/8 b - - 0 1")
        self.assertFalse(tablebase.eligible(mate))

        # Invalid board disqualifies
        invalid = chess.Board.empty()
        invalid.set_piece_at(chess.E1, chess.Piece(chess.KING, chess.WHITE))
        self.assertFalse(tablebase.eligible(invalid))

    def test_probe_caches_and_requests_correctly(self) -> None:
        fen = "4k3/8/8/8/8/8/4Q3/4K3 w - - 0 1"
        payload = {"category": "win", "dtz": 11, "dtm": 11, "moves": []}

        with patch("urllib.request.urlopen", return_value=_fake_response(payload)) as mock_open:
            first = tablebase.probe(fen)
            second = tablebase.probe(fen)

        self.assertEqual(first, payload)
        self.assertEqual(second, payload)
        self.assertEqual(mock_open.call_count, 1)
        req, kwargs = mock_open.call_args[0][0], mock_open.call_args[1]
        self.assertIn("%20", req.full_url)
        self.assertNotIn(" ", req.full_url)
        self.assertEqual(req.get_header("User-agent"), "ChessWorkspace/1.0")
        self.assertEqual(kwargs.get("timeout"), 4)

    def test_probe_cache_eviction_at_cap(self) -> None:
        with tablebase._LOCK:
            for i in range(tablebase.CACHE_MAX_ENTRIES):
                tablebase._CACHE[f"fen-{i}"] = {"idx": i}

        payload = {"category": "draw", "moves": []}
        with patch("urllib.request.urlopen", return_value=_fake_response(payload)):
            res = tablebase.probe("fen-new")

        self.assertEqual(res, payload)
        with tablebase._LOCK:
            self.assertEqual(len(tablebase._CACHE), tablebase.CACHE_MAX_ENTRIES)
            self.assertNotIn("fen-0", tablebase._CACHE)
            self.assertIn("fen-1", tablebase._CACHE)
            self.assertIn("fen-new", tablebase._CACHE)

    def test_probe_429_triggers_backoff(self) -> None:
        fen1 = "4k3/8/8/8/8/8/4Q3/4K3 w - - 0 1"
        fen2 = "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1"
        err_429 = urllib.error.HTTPError(
            url="https://tablebase.lichess.ovh/standard",
            code=429,
            msg="Too Many Requests",
            hdrs=None,
            fp=None,
        )

        with patch("tablebase.time.monotonic", return_value=1000.0):
            with patch("urllib.request.urlopen", side_effect=err_429) as mock_open:
                self.assertIsNone(tablebase.probe(fen1))
                self.assertEqual(mock_open.call_count, 1)

        # Within 60s backoff: network must not be called
        with patch("tablebase.time.monotonic", return_value=1030.0):
            with patch("urllib.request.urlopen") as mock_open:
                self.assertIsNone(tablebase.probe(fen2))
                mock_open.assert_not_called()

        # After 60s backoff expires: network is called again
        payload = {"category": "win", "dtz": 15, "dtm": 15, "moves": []}
        with patch("tablebase.time.monotonic", return_value=1061.0):
            with patch("urllib.request.urlopen", return_value=_fake_response(payload)) as mock_open:
                self.assertEqual(tablebase.probe(fen2), payload)
                self.assertEqual(mock_open.call_count, 1)

    def test_judge_move_kq_vs_k(self) -> None:
        board = chess.Board("7k/8/5K2/8/8/8/6Q1/8 w - - 0 1")
        mocked = {
            "category": "win",
            "dtz": 5,
            "dtm": 5,
            "moves": [
                {"uci": "g2g7", "san": "Qg7#", "category": "loss", "dtz": 0, "dtm": 0},
                {"uci": "g2a8", "san": "Qa8+", "category": "loss", "dtz": -3, "dtm": -3},
                {"uci": "g2g6", "san": "Qg6", "category": "draw", "dtz": 0, "dtm": 0},
            ],
        }

        with patch("urllib.request.urlopen", return_value=_fake_response(mocked)):
            draw_judgment = tablebase.judge_move(board, "g2g6")
            win_judgment = tablebase.judge_move(board, "g2g7")

        self.assertIsNotNone(draw_judgment)
        self.assertEqual(draw_judgment["before"], "win")
        self.assertEqual(draw_judgment["after"], "draw")
        self.assertEqual(draw_judgment["best"], ["g2g7", "g2a8"])
        self.assertFalse(draw_judgment["optimal"])
        self.assertEqual(draw_judgment["dtz"], 0)
        self.assertEqual(draw_judgment["dtm"], 0)

        self.assertIsNotNone(win_judgment)
        self.assertEqual(win_judgment["after"], "win")
        self.assertTrue(win_judgment["optimal"])

        self.assertIsNone(tablebase.judge_move(board, "e1e2"))
        self.assertIsNone(tablebase.judge_move(chess.Board(), "e2e4"))


if __name__ == "__main__":
    unittest.main()
