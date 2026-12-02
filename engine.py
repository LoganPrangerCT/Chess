"""Leela process ownership and search budgets."""
from collections import OrderedDict
import os
import re
import subprocess
from threading import Lock

import chess
import chess.engine

from chess_core import APP_DIR

ANALYSIS_TIMES = {"quick": 0.5, "standard": 1.4, "deep": 4.0}
_NODE_BUDGETS = {
    "insight": 900, "insight_reply": 450, "review": 400, "background": 250,
    "bot": 850, "bot_cand": 250,
}
_MULTIPV = {"insight": 3, "insight_reply": 2, "review": 2, "background": 2, "bot": 3, "bot_max": 1}
_CACHE_SIZE = 4096
_POLICY_STAT_RE = re.compile(r"^(\S+)\s+\(\s*\d+\s*\).*?\(P:\s*([\d.]+)%\)")


def review_budget(total_plies, *, background=False):
    return "background" if background or total_plies > 90 else "review"


def _limit(board, budget, *, root_move=False):
    if budget in ANALYSIS_TIMES:
        seconds = ANALYSIS_TIMES[budget]
        return chess.engine.Limit(time=min(seconds, 0.6) if root_move else seconds)
    if budget == "bot_max":
        return chess.engine.Limit(time=0.8)
    if budget in ("bot", "bot_cand") and board.legal_moves.count() == 1:
        return chess.engine.Limit(nodes=10)
    return chess.engine.Limit(nodes=_NODE_BUDGETS[budget])


def _search_options(limit):
    # One search thread reduces contention for short node-budget searches. Longer
    # time-budget searches use Leela's automatic thread count for higher throughput.
    return {"Threads": 1} if limit.nodes is not None else {}


ENGINE_DIR = APP_DIR / "engine"
LC0_PATH = ENGINE_DIR / ("lc0.exe" if os.name == "nt" else "lc0")
_PREFERRED_BACKENDS = ("cuda-fp16", "cuda-auto", "cuda")


def popen_lc0(timeout):
    if not LC0_PATH.is_file():
        raise FileNotFoundError(f"Leela engine not found at {LC0_PATH}. Run: python setup_engines.py")
    return chess.engine.SimpleEngine.popen_uci(
        str(LC0_PATH), cwd=ENGINE_DIR, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def backend_options(engine):
    """Pick the fastest backend this lc0 build offers; CPU builds keep their default."""
    option = engine.options.get("Backend")
    choices = set(option.var or ()) if option else set()
    override = os.environ.get("LC0_BACKEND")
    if override:
        return {"Backend": override}
    for name in _PREFERRED_BACKENDS:
        if name in choices:
            return {"Backend": name}
    return {}


def open_engine():
    engine = popen_lc0(10)
    try:
        engine.configure({
            **backend_options(engine), "CPuct": 1.745, "PolicyTemperature": 1.359,
            "UCI_ShowWDL": True, "VerboseMoveStats": True,
        })
    except Exception:
        engine.close()
        raise
    return engine


def parse_policy_stats(board, infos):
    """Parse lc0 VerboseMoveStats lines into a normalized {uci: prob} map."""
    probs = {}
    for info in infos:
        text = info.get("string")
        if not text:
            continue
        match = _POLICY_STAT_RE.match(text.strip())
        if not match or match.group(1) == "node":
            continue
        try:
            # parse_uci maps king-takes-rook castling (e1h1) to standard notation (e1g1).
            uci = board.parse_uci(match.group(1)).uci()
        except ValueError:
            continue
        probs[uci] = float(match.group(2)) / 100.0
    total = sum(probs.values())
    if total <= 0:
        return {}
    return {uci: p / total for uci, p in probs.items()}


def ranked_rows(board, rows):
    """Keep legal scored lines in UCI MultiPV order, including one-move lines."""
    result = []
    seen = set()
    for row in rows:
        pv = row.get("pv")
        if not pv or not row.get("score") or pv[0] in seen or pv[0] not in board.legal_moves:
            continue
        seen.add(pv[0])
        result.append(row)
    return result


def _search_position(board):
    # Leela reads the move history for its network input and repetition detection.
    return board.root().fen(), tuple(board.move_stack), board.fen()


def terminal_row(winner):
    return {"score": chess.engine.PovScore(
        chess.engine.Cp(0) if winner is None else chess.engine.MateGiven,
        chess.WHITE if winner is None else winner,
    )}


def score_text(score):
    if score is None:
        return "Unavailable"
    if score.is_mate():
        return str(score)
    cp = score.score()
    return "0.00" if cp == 0 else f"{cp / 100:+.2f}"


class Leela:
    """Serialize individual UCI calls so play and background reviews can interleave."""

    def __init__(self, factory=open_engine):
        self._factory = factory
        self._engine = None
        self._lock = Lock()
        self._cache_lock = Lock()
        self._state = {"status": "starting", "label": "Starting Leela"}
        self._cache = OrderedDict()

    def status(self):
        return self._state.copy()

    def _close(self):
        engine, self._engine = self._engine, None
        if engine is not None:
            engine.close()

    def _ready(self):
        if self._engine is None:
            self._state = {"status": "starting", "label": "Starting Leela"}
            try:
                self._engine = self._factory()
                self._engine.analyse(chess.Board(), chess.engine.Limit(time=0.15))
            except (chess.engine.EngineTerminatedError, TimeoutError):
                raise
            except Exception as exc:
                self._close()
                self._state = {"status": "error", "label": "Engine unavailable"}
                raise RuntimeError(f"Leela could not start. {exc}") from exc
            try:
                backend = str(self._engine.protocol.config.get("Backend") or "")
            except Exception:
                backend = ""
            self._state = {"status": "ready", "label": "Leela · GPU" if backend.startswith("cuda") else "Leela · CPU"}
        return self._engine

    def _run(self, search):
        with self._lock:
            for attempt in range(2):
                try:
                    return search()
                except (chess.engine.EngineTerminatedError, TimeoutError) as exc:
                    self._close()
                    self._state = {"status": "error", "label": "Engine stopped"}
                    if attempt:
                        raise RuntimeError("Leela stopped during analysis. Try another search.") from exc

    def warm(self):
        self._run(self._ready)

    def _cached(self, key, nodes, width):
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry and entry[0] >= nodes and entry[1] >= width:
                self._cache.move_to_end(key)
                return entry[2]
        return None

    def _store(self, key, nodes, width, value):
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry and entry[0] >= nodes and entry[1] >= width:
                return
            self._cache[key] = (nodes, width, value)
            self._cache.move_to_end(key)
            if len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)

    def lines(self, board, budget, multipv=None, *, game=None):
        legal_count = board.legal_moves.count()
        if not legal_count:
            return []
        count = min(legal_count, _MULTIPV.get(budget, 3) if multipv is None else multipv)
        limit = _limit(board, budget)
        nodes = limit.nodes
        key = ("lines", budget == "bot", _search_position(board)) if nodes is not None else None
        if key is not None and (hit := self._cached(key, nodes, count)) is not None:
            return hit[:count]

        def search():
            if key is not None and (hit := self._cached(key, nodes, count)) is not None:
                return hit[:count]
            rows = self._ready().analyse(
                board, limit, multipv=count, game=game if game is not None else object(),
                options=_search_options(limit),
            )
            ranked = ranked_rows(board, rows)
            if key is not None and ranked:
                self._store(key, nodes, count, ranked)
            return ranked

        return self._run(search)

    def score_move(self, board, move, budget, *, game=None):
        limit = _limit(board, budget, root_move=True)
        nodes = limit.nodes
        key = ("move", budget == "bot", _search_position(board), move) if nodes is not None else None
        if key is not None and (hit := self._cached(key, nodes, 1)) is not None:
            return hit

        def search():
            if key is not None and (hit := self._cached(key, nodes, 1)) is not None:
                return hit
            row = self._ready().analyse(
                board, limit, root_moves=[move], game=game if game is not None else object(),
                options=_search_options(limit),
            )
            if key is not None and row.get("score"):
                self._store(key, nodes, 1, row)
            return row

        return self._run(search)

    def play(self, board, budget):
        limit = _limit(board, budget)
        return self._run(lambda: self._ready().play(board, limit, game=object(), options=_search_options(limit)).move)

    def policy(self, board, *, game=None):
        """Return Leela's 1-node root policy distribution {uci: prob}."""
        if board.is_game_over() or not any(board.legal_moves):
            return {}
        key = ("policy", _search_position(board))
        if (hit := self._cached(key, 1, 1)) is not None:
            return hit

        def search():
            if (hit := self._cached(key, 1, 1)) is not None:
                return hit
            with self._ready().analysis(
                board, chess.engine.Limit(nodes=1),
                game=game if game is not None else object(),
                options={"Threads": 1},
            ) as analysis:
                probs = parse_policy_stats(board, analysis)
            if probs:
                self._store(key, 1, 1, probs)
            return probs

        return self._run(search)


LEELA = Leela()
