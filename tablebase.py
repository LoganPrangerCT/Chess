"""Lichess 7-piece Syzygy tablebase HTTP client and move evaluator."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import chess

ENDPOINT = "https://tablebase.lichess.ovh/standard?fen="
USER_AGENT = "ChessWorkspace/1.0"
REQUEST_TIMEOUT = 4
CACHE_MAX_ENTRIES = 5000
BACKOFF_SECONDS = 60.0

_CATEGORY_TO_RESULT = {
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
}

_INVERT_MAP = {
    "win": "loss",
    "loss": "win",
    "draw": "draw",
    None: None,
}

_RESULT_RANK = {
    "win": 3,
    "draw": 2,
    "loss": 1,
}

_LOCK = threading.Lock()
_CACHE: dict[str, dict] = {}
_BACKOFF_UNTIL: float = 0.0


def eligible(board: chess.Board) -> bool:
    """Return True if board is a valid, non-finished position eligible for 7-piece Syzygy probing."""
    return (
        chess.popcount(board.occupied) <= 7
        and not board.castling_rights
        and board.is_valid()
        and not board.is_game_over()
    )


def normalize(category: str | None) -> str | None:
    """Map a Lichess tablebase category to 'win', 'draw', 'loss', or None."""
    if category is None:
        return None
    return _CATEGORY_TO_RESULT.get(category)


def invert(result: str | None) -> str | None:
    """Flip a normalized result to the opponent's perspective."""
    return _INVERT_MAP.get(result)


def probe(fen: str) -> dict | None:
    """Query the Lichess Syzygy tablebase for fen, with in-memory LRU-like FIFO caching and 429 backoff."""
    global _BACKOFF_UNTIL

    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(fen)
        if cached is not None:
            return cached
        if now < _BACKOFF_UNTIL:
            return None

    url = f"{ENDPOINT}{urllib.parse.quote(fen)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            payload = resp.read().decode("utf-8")
        data = json.loads(payload)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            with _LOCK:
                _BACKOFF_UNTIL = time.monotonic() + BACKOFF_SECONDS
        return None
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    with _LOCK:
        if fen not in _CACHE:
            if len(_CACHE) >= CACHE_MAX_ENTRIES:
                del _CACHE[next(iter(_CACHE))]
            _CACHE[fen] = data
    return data


def judge_move(board: chess.Board, move_uci: str) -> dict | None:
    """Judge move_uci in an eligible position using a single tablebase probe."""
    if not eligible(board):
        return None

    data = probe(board.fen())
    if data is None:
        return None

    moves = data.get("moves")
    if not isinstance(moves, list):
        return None

    played: dict | None = None
    scored: list[tuple[str, int]] = []
    for entry in moves:
        if not isinstance(entry, dict):
            continue
        uci = entry.get("uci")
        if not isinstance(uci, str):
            continue
        after_result = invert(normalize(entry.get("category")))
        scored.append((uci, _RESULT_RANK.get(after_result, 0)))
        if uci == move_uci:
            played = entry

    if played is None:
        return None

    best_rank = max((rank for _, rank in scored), default=0)
    best = [uci for uci, rank in scored if rank == best_rank] if best_rank > 0 else []
    after = invert(normalize(played.get("category")))

    return {
        "before": normalize(data.get("category")),
        "after": after,
        "best": best,
        "optimal": move_uci in best,
        "dtz": played.get("dtz"),
        "dtm": played.get("dtm"),
    }
