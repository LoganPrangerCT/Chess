"""Import public Chess.com archives and parse finished games for local replay."""
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
import json
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import chess.pgn

_API = "https://api.chess.com/pub/player"


@dataclass(frozen=True)
class ArchivedGame:
    pgn: str
    white: str
    black: str
    result: str
    time_class: str
    ended: int
    player: str

    @property
    def title(self):
        return f"{self.white} vs {self.black}"

    @property
    def label(self):
        day = datetime.fromtimestamp(self.ended, timezone.utc).strftime("%Y-%m-%d")
        return f"{day}   {self.title}   {self.result}   {self.time_class.title()}"


def _get(path):
    request = Request(path, headers={"User-Agent": "ChessWorkspace/1.0 public game review"})
    try:
        with urlopen(request, timeout=8) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError("Chess.com could not find that player or archive.") from exc
        if exc.code == 429:
            raise ValueError("Chess.com is rate limiting requests. Try again shortly.") from exc
        raise


def archive_page(username, months=None):
    """Fetch up to three archive months serially, newest first."""
    player = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{3,32}", player):
        raise ValueError("Enter a Chess.com username.")
    base = f"{_API}/{player}/games"
    if months is None:
        archives = _get(f"{base}/archives").get("archives", [])
        months = tuple(sorted({
            url[len(base)+1:] for url in archives
            if isinstance(url, str) and url.startswith(base + "/")
            and re.fullmatch(r"\d{4}/(?:0[1-9]|1[0-2])", url[len(base)+1:])
        }, reverse=True))
    games = []
    for month in months[:3]:
        for row in _get(f"{base}/{month}").get("games", []):
            if row.get("rules") != "chess" or not row.get("pgn"):
                continue
            white, black = row.get("white", {}), row.get("black", {})
            result = "1-0" if white.get("result") == "win" else "0-1" if black.get("result") == "win" else "1/2-1/2"
            games.append(ArchivedGame(row["pgn"], white.get("username", "?"), black.get("username", "?"),
                                      result, row.get("time_class", ""), row.get("end_time", 0), player))
    return sorted(games, key=lambda game: game.ended, reverse=True), months[3:]


def replay_nodes(game):
    parsed = chess.pgn.read_game(StringIO(game.pgn))
    if parsed is None or parsed.errors:
        raise ValueError("This PGN could not be parsed.")
    board = parsed.board()
    if board.uci_variant != "chess" or board.chess960 or not board.is_valid():
        raise ValueError("Game review requires a valid standard chess position.")
    return (parsed, *parsed.mainline())
