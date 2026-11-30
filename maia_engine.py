"""Human-like move prediction with the Maia networks (CSSLab, University of Toronto).

Maia networks are Leela-format weights trained on Lichess games of players at a given
rating. Run with a single node, the policy head is a probability distribution over the
moves a player of that rating would actually choose. We use it to

* play human-like bot moves (sample from the policy), and
* estimate the playing strength shown in a game (likelihood of the moves under each net).
"""
from threading import Lock
import re

import chess
import chess.engine

from engine import ENGINE_DIR, backend_options, popen_lc0
from rating import MAIA_RATINGS, nearest_rating

MAIA_DIR = ENGINE_DIR / "maia"
_STAT_RE = re.compile(r"^(\S+)\s+\(\s*\d+\s*\).*?\(P:\s*([\d.]+)%\)")


def available():
    return all((MAIA_DIR / f"maia-{r}.pb.gz").exists() for r in MAIA_RATINGS)


def _normalize_uci(board, text):
    """lc0 may print castling as king-takes-rook; map it to standard UCI."""
    try:
        # parse_uci maps king-takes-rook castling (e1h1) to standard notation (e1g1).
        return board.parse_uci(text).uci()
    except ValueError:
        return None


class Maia:
    """One lc0 process that hot-swaps between the nine Maia rating networks."""

    def __init__(self):
        self.lock = Lock()
        self.engine = None
        self.loaded = None

    def _ready(self):
        if self.engine is None:
            engine = popen_lc0(15)
            try:
                engine.configure({**backend_options(engine), "VerboseMoveStats": True, "PolicyTemperature": 1.0})
            except Exception:
                engine.close()
                raise
            self.engine = engine
            self.loaded = None
        return self.engine

    def _load(self, rating):
        engine = self._ready()
        if self.loaded != rating:
            engine.configure({"WeightsFile": str(MAIA_DIR / f"maia-{rating}.pb.gz")})
            self.loaded = rating
        return engine

    def close(self):
        with self.lock:
            if self.engine is not None:
                try:
                    self.engine.quit()
                except Exception:
                    pass
            self.engine = None
            self.loaded = None

    def _policy_unlocked(self, board, rating):
        engine = self._load(rating)
        probs = {}
        with engine.analysis(board, chess.engine.Limit(nodes=1), game=board) as analysis:
            for info in analysis:
                text = info.get("string")
                if not text:
                    continue
                match = _STAT_RE.match(text.strip())
                if match and match.group(1) != "node":
                    uci = _normalize_uci(board, match.group(1))
                    if uci:
                        probs[uci] = float(match.group(2)) / 100.0
        total = sum(probs.values())
        if total <= 0:
            return {}
        return {uci: p / total for uci, p in probs.items()}

    def policy(self, board, rating):
        """Probability that a player of ``rating`` plays each legal move."""
        if board.is_game_over() or not any(board.legal_moves):
            return {}
        with self.lock:
            for attempt in range(2):
                try:
                    return self._policy_unlocked(board, nearest_rating(rating))
                except (chess.engine.EngineTerminatedError, TimeoutError):
                    if self.engine is not None:
                        try:
                            self.engine.close()
                        except Exception:
                            pass
                    self.engine = None
                    self.loaded = None
                    if attempt:
                        raise

    def policies_for_game(self, boards, ratings=MAIA_RATINGS):
        """Policies for every board under every rating net (grouped by net to avoid reloads)."""
        result = {r: [] for r in ratings}
        with self.lock:
            for rating in ratings:
                for board in boards:
                    if board.is_game_over() or not any(board.legal_moves):
                        result[rating].append({})
                    else:
                        result[rating].append(self._policy_unlocked(board, rating))
        return result

    def choose(self, board, rating, rng, *, temperature=1.0, floor=0.015):
        """Sample a human-like move; very unlikely moves are pruned to avoid pure noise."""
        policy = self.policy(board, rating)
        if not policy:
            return None, {}
        items = [(uci, p) for uci, p in policy.items() if p >= floor] or [max(policy.items(), key=lambda kv: kv[1])]
        weights = [p ** (1.0 / max(0.05, temperature)) for _, p in items]
        uci = rng.choices([u for u, _ in items], weights=weights, k=1)[0]
        return chess.Move.from_uci(uci), policy


MAIA = Maia()
