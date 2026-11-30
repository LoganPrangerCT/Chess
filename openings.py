"""ECO opening book loaded lazily from lichess-org/chess-openings TSV files."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Iterable

import chess

ASSET_DIR = Path(__file__).resolve().parent / "assets" / "openings"
_RESULT_TOKENS = frozenset({"*", "1-0", "0-1", "1/2-1/2"})


@dataclass(frozen=True, slots=True)
class _OpeningLine:
    eco: str
    name: str
    family: str
    pgn: str
    sans: tuple[str, ...]
    ucis: tuple[str, ...]
    final_epd: str


def _parse_san_tokens(pgn: str) -> tuple[str, ...]:
    """Extract SAN move tokens from a movetext string, skipping move numbers."""
    tokens: list[str] = []
    for raw in pgn.split():
        if raw.endswith("."):
            continue
        if "." in raw:
            raw = raw.rsplit(".", 1)[-1]
        if not raw or raw in _RESULT_TOKENS:
            continue
        tokens.append(raw)
    return tuple(tokens)


class OpeningBook:
    """Lazy-loading ECO opening book built from TSV opening definitions."""

    def __init__(self, directory: str | Path = ASSET_DIR) -> None:
        self._directory = Path(directory)
        self._lock = threading.Lock()
        self._loaded = False
        self._book_epds: set[str] = set()
        self._final_epds: dict[str, _OpeningLine] = {}
        self._families: dict[str, list[_OpeningLine]] = {}
        self._family_colors: dict[str, str] = {}
        self._family_summaries: list[dict] = []

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if not self._loaded:
                self._load()
                self._loaded = True

    def _load(self) -> None:
        if not self._directory.is_dir():
            raise FileNotFoundError(f"Opening directory not found: {self._directory}")

        raw_rows: list[tuple[str, str, str, str, tuple[str, ...]]] = []
        trie: dict[str, dict] = {}

        for path in sorted(self._directory.glob("*.tsv")):
            with path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh, delimiter="\t")
                for row in reader:
                    eco = row["eco"].strip()
                    name = row["name"].strip()
                    pgn = row["pgn"].strip()
                    family = name.split(":", 1)[0].strip()
                    sans = _parse_san_tokens(pgn)
                    raw_rows.append((eco, name, family, pgn, sans))

                    node = trie
                    for san in sans:
                        nxt = node.get(san)
                        if nxt is None:
                            nxt = {}
                            node[san] = nxt
                        node = nxt

        board = chess.Board()
        book_epds: set[str] = {board.epd()}
        resolved: dict[tuple[str, ...], tuple[tuple[str, ...], str]] = {}

        # Walk the SAN prefix trie once so shared prefixes are pushed/checked only once.
        def walk(node: dict[str, dict], san_prefix: tuple[str, ...], uci_prefix: tuple[str, ...]) -> None:
            for san, children in node.items():
                move = board.push_san(san)
                epd = board.epd()
                book_epds.add(epd)
                next_sans = san_prefix + (san,)
                next_ucis = uci_prefix + (move.uci(),)
                resolved[next_sans] = (next_ucis, epd)
                if children:
                    walk(children, next_sans, next_ucis)
                board.pop()

        walk(trie, (), ())

        final_epds: dict[str, _OpeningLine] = {}
        families: dict[str, list[_OpeningLine]] = {}
        start_epd = chess.Board().epd()

        for eco, name, family, pgn, sans in raw_rows:
            if sans:
                ucis, final_epd = resolved[sans]
            else:
                ucis, final_epd = (), start_epd
            line = _OpeningLine(
                eco=eco,
                name=name,
                family=family,
                pgn=pgn,
                sans=sans,
                ucis=ucis,
                final_epd=final_epd,
            )
            final_epds.setdefault(final_epd, line)
            families.setdefault(family, []).append(line)

        family_colors: dict[str, str] = {}
        family_summaries: list[dict] = []
        for family in sorted(families):
            lines = families[family]
            shortest = min(lines, key=lambda ln: (len(ln.ucis), ":" in ln.name))
            color = "white" if len(shortest.ucis) % 2 == 1 else "black"
            family_colors[family] = color
            family_summaries.append({
                "family": family,
                "eco": shortest.eco,
                "lines": len(lines),
                "color": color,
                "moves": shortest.pgn,
            })

        self._book_epds = book_epds
        self._final_epds = final_epds
        self._families = families
        self._family_colors = family_colors
        self._family_summaries = family_summaries

    def is_book(self, board: chess.Board) -> bool:
        """Return True if board's EPD appears anywhere along any ECO opening line."""
        self._ensure_loaded()
        return board.epd() in self._book_epds

    def classify(self, moves: Iterable[str], start_fen: str = chess.STARTING_FEN) -> dict | None:
        """Return the deepest ECO line whose final position is reached by moves."""
        self._ensure_loaded()
        board = chess.Board(start_fen)
        best: tuple[int, _OpeningLine] | None = None

        epd = board.epd()
        if epd in self._final_epds:
            best = (0, self._final_epds[epd])

        for ply, uci in enumerate(moves, start=1):
            board.push_uci(uci)
            epd = board.epd()
            line = self._final_epds.get(epd)
            if line is not None:
                best = (ply, line)

        if best is None:
            return None
        ply, line = best
        return {
            "eco": line.eco,
            "name": line.name,
            "family": line.family,
            "ply": ply,
        }

    def families(self) -> list[dict]:
        """Return summary metadata for every opening family, sorted by family name."""
        self._ensure_loaded()
        return [dict(item) for item in self._family_summaries]

    def suggest_color(self, family: str) -> str:
        """Return 'white' or 'black' for the side that plays the family's defining move."""
        self._ensure_loaded()
        color = self._family_colors.get(family)
        if color is None:
            raise ValueError(f"Unknown opening family: {family!r}")
        return color

    def drill(self, family: str, path: Iterable[str], color: str) -> dict:
        """Return drill state for a family along the given UCI move prefix."""
        self._ensure_loaded()
        family_lines = self._families.get(family)
        if family_lines is None:
            raise ValueError(f"Unknown opening family: {family!r}")

        path_tuple = tuple(path)
        n = len(path_tuple)
        to_move = "white" if n % 2 == 0 else "black"

        matching = [
            ln for ln in family_lines
            if len(ln.ucis) >= n and ln.ucis[:n] == path_tuple
        ]
        in_book = bool(matching)

        deepest: _OpeningLine | None = None
        for ln in family_lines:
            if len(ln.ucis) <= n and path_tuple[: len(ln.ucis)] == ln.ucis:
                if deepest is None or len(ln.ucis) > len(deepest.ucis):
                    deepest = ln

        next_moves: dict[str, dict] = {}
        for ln in matching:
            if len(ln.ucis) <= n:
                continue
            uci = ln.ucis[n]
            entry = next_moves.get(uci)
            if entry is None:
                entry = {
                    "uci": uci,
                    "san": ln.sans[n],
                    "weight": 0,
                    "names": [],
                }
                next_moves[uci] = entry
            entry["weight"] += 1
            if len(entry["names"]) < 3 and ln.name not in entry["names"]:
                entry["names"].append(ln.name)

        moves = sorted(next_moves.values(), key=lambda m: (-m["weight"], m["uci"]))
        return {
            "to_move": to_move,
            "user_turn": to_move == color,
            "moves": moves,
            "line": {"eco": deepest.eco, "name": deepest.name} if deepest is not None else None,
            "complete": len(moves) == 0,
            "in_book": in_book,
        }


BOOK = OpeningBook()
