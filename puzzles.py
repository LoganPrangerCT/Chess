"""SQLite storage and training logic for the chess workspace."""

import csv
import io
import json
import math
import random
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime
from itertools import islice
from pathlib import Path
from urllib.request import Request, urlopen

from grading import phase
from rating import update_puzzle_rating

import chess
import zstandard


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "workspace.db"
LICHESS_URL = "https://database.lichess.org/lichess_db_puzzle.csv.zst"

_DAY = 86400
_SHORT_INTERVAL = 10 / (24 * 60)
_COOLDOWN = 20 * 60
_PHASES = {"opening", "middlegame", "endgame"}
_INITIAL_RATING = {"rating": 1200, "rd": 350, "history": []}
_GAME_DATE = """CASE WHEN typeof(played_at) = 'text'
                    THEN unixepoch(played_at, 'subsec') ELSE played_at END"""
_INSERT_PUZZLE = """
    INSERT OR IGNORE INTO puzzles
        (id, source, fen, setup_move, solution, rating, themes, title, game_url, meta)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL CHECK(source IN ('bot', 'chesscom')),
    white TEXT NOT NULL, black TEXT NOT NULL, result TEXT NOT NULL,
    player_color TEXT CHECK(player_color IN ('white', 'black')),
    moves TEXT NOT NULL, start_fen TEXT NOT NULL, played_at NUMERIC NOT NULL,
    meta TEXT NOT NULL, estimate TEXT, reviewed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS puzzles (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, fen TEXT NOT NULL,
    setup_move TEXT, solution TEXT NOT NULL, rating INTEGER NOT NULL,
    themes TEXT NOT NULL, title TEXT NOT NULL, game_url TEXT, meta TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS puzzles_source_rating ON puzzles(source, rating);
CREATE TABLE IF NOT EXISTS puzzle_themes (
    puzzle_id TEXT NOT NULL, theme TEXT NOT NULL, PRIMARY KEY (puzzle_id, theme)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS puzzle_themes_theme ON puzzle_themes(theme);
CREATE TRIGGER IF NOT EXISTS index_puzzle_themes AFTER INSERT ON puzzles
BEGIN
    INSERT OR IGNORE INTO puzzle_themes(puzzle_id, theme)
    SELECT NEW.id, value FROM json_each(NEW.themes);
END;
CREATE TABLE IF NOT EXISTS progress (
    puzzle_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL, solved INTEGER NOT NULL,
    ease REAL NOT NULL, interval_days REAL NOT NULL, due_at REAL,
    last_at REAL NOT NULL, last_result INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS progress_due ON progress(due_at) WHERE due_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, puzzle_id TEXT NOT NULL, at REAL NOT NULL,
    success INTEGER NOT NULL, mode TEXT, time_ms INTEGER, rating_before REAL,
    rating_after REAL, themes TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_rated ON attempts(id) WHERE rating_before IS NOT NULL;
"""


class PuzzleStore:
    def __init__(self, path=DEFAULT_DB):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_SCHEMA)

    def get_profile(self, key, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM profile WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def _set_profile(self, key, value):
        self._db.execute(
            """INSERT INTO profile(key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, json.dumps(value)),
        )

    def set_profile(self, key, value):
        with self._lock, self._db:
            self._set_profile(key, value)

    def save_game(
        self, key, *, source, white, black, result, player_color, moves,
        start_fen=chess.STARTING_FEN, played_at=None, meta=None,
    ) -> int:
        with self._lock, self._db:
            row = self._db.execute(
                """
                INSERT INTO games
                    (key, source, white, black, result, player_color, moves, start_fen, played_at, meta)
                VALUES (:key, :source, :white, :black, :result, :color, :moves, :fen,
                        COALESCE(:played_at, :now), :meta)
                ON CONFLICT(key) DO UPDATE SET
                    source = excluded.source, white = excluded.white, black = excluded.black,
                    result = excluded.result, player_color = excluded.player_color,
                    start_fen = excluded.start_fen, played_at = COALESCE(:played_at, games.played_at),
                    meta = excluded.meta,
                    reviewed = CASE WHEN games.moves = excluded.moves THEN games.reviewed ELSE 0 END,
                    estimate = CASE WHEN games.moves = excluded.moves THEN games.estimate END,
                    moves = excluded.moves
                RETURNING id
                """,
                {
                    "key": key, "source": source, "white": white, "black": black, "result": result,
                    "color": player_color, "moves": json.dumps(moves), "fen": start_fen,
                    "played_at": played_at, "now": time.time(), "meta": json.dumps(meta or {}),
                },
            ).fetchone()
            return row["id"]

    @staticmethod
    def _game_dict(row):
        game = dict(row)
        game["moves"] = json.loads(game["moves"])
        game["meta"] = json.loads(game["meta"])
        game["estimate"] = json.loads(game["estimate"]) if game["estimate"] is not None else None
        game["reviewed"] = bool(game["reviewed"])
        return game

    def get_game(self, game_id) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            return self._game_dict(row) if row else None

    def unreviewed_games(self, limit=5) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM games WHERE reviewed = 0 ORDER BY {_GAME_DATE}, id LIMIT ?", (limit,)
            )
            return [self._game_dict(row) for row in rows]

    def mark_reviewed(self, game_id, estimate=None):
        with self._lock, self._db:
            self._db.execute(
                "UPDATE games SET reviewed = 1, estimate = ? WHERE id = ?",
                (json.dumps(estimate) if estimate is not None else None, game_id),
            )

    def game_stats(self) -> dict:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(reviewed), 0) AS reviewed FROM games"
            ).fetchone()
            return {**dict(row), "pending": row["total"] - row["reviewed"]}

    def recent_games(self, limit=20, source=None) -> list[dict]:
        with self._lock:
            where, params = ("WHERE source = ?", (source, limit)) if source else ("", (limit,))
            rows = self._db.execute(
                f"SELECT * FROM games {where} ORDER BY {_GAME_DATE} DESC, id DESC LIMIT ?", params
            )
            return [self._game_dict(row) for row in rows]

    def add_game_puzzles(self, game_id, review_moves, fens, player_color, rating_hint=None) -> int:
        with self._lock, self._db:
            game = self.get_game(game_id)
            if game is None or player_color is None:
                return 0
            puzzles = []
            for item in review_moves:
                ply = item["ply"]
                best = item.get("best_move")
                if (
                    not ply or item["mover"] != player_color
                    or item["class"] not in {"mistake", "miss", "blunder"}
                    or not best or best == item["uci"]
                ):
                    continue
                fen = fens[ply - 1]
                themes = tag_themes(chess.Board(fen), best, [step["move"] for step in item["pv"]])
                meta = {
                    "played": item["uci"], "played_san": item["san"], "best_san": item["best_san"],
                    "class": item["class"], "explanation": item["explanation"],
                    "game_id": game_id, "ply": ply,
                }
                puzzles.append((
                    f"G{game_id}-{ply}", "game", fen, None, json.dumps([best]),
                    rating_hint or 1200, json.dumps(themes),
                    f"{game['white']} vs {game['black']} · move {(ply + 1) // 2}", None, json.dumps(meta),
                ))
            return self._db.executemany(_INSERT_PUZZLE, puzzles).rowcount

    def import_lichess(self, zst_path, *, per_bucket=6000, progress=None) -> int:
        if per_bucket < 0:
            raise ValueError("per_bucket must be nonnegative")
        path = Path(zst_path)
        total_bytes = path.stat().st_size
        buckets = {}
        seen = Counter()
        rng = random.Random(7)
        kept = 0
        with path.open("rb") as compressed:
            reader = zstandard.ZstdDecompressor().stream_reader(compressed)
            with io.TextIOWrapper(reader, encoding="utf-8-sig", newline="") as stream:
                for index, row in enumerate(csv.DictReader(stream), 1):
                    if progress and index % 20000 == 0:
                        progress(compressed.tell(), total_bytes, kept)
                    try:
                        if (
                            int(row["Popularity"]) < 80 or int(row["NbPlays"]) < 200
                            or int(row["RatingDeviation"]) > 100
                        ):
                            continue
                        rating = int(row["Rating"])
                    except (TypeError, ValueError):
                        continue
                    moves = (row["Moves"] or "").split()
                    if len(moves) < 2 or not row["PuzzleId"] or not row["FEN"]:
                        continue
                    bucket = rating // 100
                    reservoir = buckets.setdefault(bucket, [])
                    seen[bucket] += 1
                    position = len(reservoir)
                    if position >= per_bucket:
                        position = rng.randrange(seen[bucket])
                        if position >= per_bucket:
                            continue
                    puzzle = (
                        row["PuzzleId"], row["FEN"], moves, rating,
                        row["Themes"], row["GameUrl"],
                    )
                    if position == len(reservoir):
                        reservoir.append(puzzle)
                        kept += 1
                    else:
                        reservoir[position] = puzzle
                if progress:
                    progress(compressed.tell(), total_bytes, kept)

        with self._lock, self._db:
            self._db.executemany(
                _INSERT_PUZZLE,
                (
                    (
                        "L" + lichess_id, "lichess", fen, moves[0], json.dumps(moves[1:]),
                        rating, json.dumps((themes or "").split()), f"Lichess puzzle #{lichess_id}",
                        url or None, "{}",
                    )
                    for reservoir in buckets.values()
                    for lichess_id, fen, moves, rating, themes, url in reservoir
                ),
            )
            return self.lichess_count()

    def lichess_count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM puzzles WHERE source = 'lichess'").fetchone()[0]

    def themes_list(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """
                SELECT t.theme, COUNT(*) AS count
                FROM puzzle_themes AS t JOIN puzzles AS p ON p.id = t.puzzle_id
                WHERE p.source = 'lichess'
                GROUP BY t.theme ORDER BY count DESC, t.theme
                """
            )
            return [dict(row) for row in rows]

    @staticmethod
    def _puzzle_dict(row, due=False):
        if row is None:
            return None
        puzzle = dict(row)
        for key in ("solution", "themes", "meta"):
            puzzle[key] = json.loads(puzzle[key])
        puzzle["due"] = due
        return puzzle

    def _due_puzzle(self, now, source=None):
        source_sql = "AND p.source = ?" if source else ""
        return self._db.execute(
            f"""
            SELECT p.* FROM progress AS pr JOIN puzzles AS p ON p.id = pr.puzzle_id
            WHERE pr.due_at <= ? {source_sql}
            ORDER BY pr.due_at, p.id LIMIT 1
            """,
            (now, source) if source else (now,),
        ).fetchone()

    def _rated_candidate(self, source, available_sql, available_params, theme, target, widths):
        theme_sql = ""
        params = (source, *available_params)
        if theme is not None:
            theme_sql = """AND EXISTS (SELECT 1 FROM puzzle_themes AS t
                                       WHERE t.puzzle_id = p.id AND t.theme = ?)"""
            params += (theme,)
        for width in (*widths, None):
            if width is None:
                pivot = target
                windows = (("p.rating >= ?", "ASC", (pivot,)), ("p.rating < ?", "DESC", (pivot,)))
            else:
                pivot = random.randint(target - width, target + width)
                windows = (
                    ("p.rating BETWEEN ? AND ?", "ASC", (pivot, target + width)),
                    ("p.rating BETWEEN ? AND ?", "DESC", (target - width, pivot - 1)),
                )
            for rating_sql, order, bounds in windows:
                rows = self._db.execute(
                    f"""
                    SELECT p.* FROM puzzles AS p LEFT JOIN progress AS pr ON pr.puzzle_id = p.id
                    WHERE p.source = ? {available_sql} {theme_sql} AND {rating_sql}
                    ORDER BY p.rating {order} LIMIT 200
                    """,
                    (*params, *bounds),
                ).fetchall()
                if rows:
                    return random.choice(rows)
        return None

    def next_puzzle(self, mode="adaptive", *, theme=None, exclude=(), rush_index=0) -> dict | None:
        if mode not in {"adaptive", "mine", "theme", "rush", "due"}:
            raise ValueError(f"Unknown puzzle mode: {mode}")
        excluded = tuple(dict.fromkeys(exclude))
        excluded_sql = f"AND p.id NOT IN ({','.join('?' for _ in excluded)})" if excluded else ""
        now = time.time()
        available_sql = f"AND (pr.last_at IS NULL OR pr.last_at <= ? OR pr.due_at <= ?) {excluded_sql}"
        available_params = (now - _COOLDOWN, now, *excluded)
        with self._lock:
            if mode in {"due", "mine"} or (mode == "adaptive" and random.random() < 0.45):
                source = "game" if mode == "mine" else None
                due = self._due_puzzle(now, source)
                if due is not None or mode == "due":
                    return self._puzzle_dict(due, due=True)

            if mode == "mine":
                row = self._db.execute(
                    f"""
                    SELECT p.* FROM puzzles AS p LEFT JOIN progress AS pr ON pr.puzzle_id = p.id
                    WHERE p.source = 'game' {available_sql}
                    ORDER BY pr.last_at, p.id LIMIT 1
                    """,
                    available_params,
                ).fetchone()
                return self._puzzle_dict(row)
            if mode == "theme" and theme is None:
                return None

            source = "lichess" if self._has_lichess() else "game"
            if mode == "rush":
                target, widths = 500 + 75 * rush_index, (60, 120, 240)
            else:
                rating = self.get_profile("puzzle_rating", _INITIAL_RATING)["rating"]
                target = round(min(3000, max(400, random.gauss(rating + 30, 80))))
                widths = (75, 150, 300)

            chosen_theme = theme if mode == "theme" else None
            if mode == "adaptive" and random.random() < 0.7:
                weaknesses = self.weak_themes()
                if weaknesses:
                    chosen = random.choices(weaknesses, weights=[item["weight"] for item in weaknesses])[0]
                    chosen_theme = chosen["theme"]
            row = self._rated_candidate(source, available_sql, available_params, chosen_theme, target, widths)
            if row is None and mode == "adaptive" and chosen_theme is not None:
                row = self._rated_candidate(source, available_sql, available_params, None, target, widths)
            return self._puzzle_dict(row)

    def _has_lichess(self):
        return self._db.execute("SELECT 1 FROM puzzles WHERE source = 'lichess' LIMIT 1").fetchone() is not None

    def record_result(self, puzzle_id, success, *, rated=True, time_ms=None, mode=None, themes=None) -> dict:
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = time.time()
            puzzle = self._db.execute(
                "SELECT source, rating, themes FROM puzzles WHERE id = ?", (puzzle_id,)
            ).fetchone()
            progress = self._db.execute("SELECT * FROM progress WHERE puzzle_id = ?", (puzzle_id,)).fetchone()
            attempts, solved, ease, interval = 0, 0, 2.5, 0
            if progress:
                attempts, solved, ease, interval = (
                    progress["attempts"], progress["solved"], progress["ease"], progress["interval_days"],
                )
            attempts += 1
            if success:
                solved += 1
                if solved <= 2:
                    interval = 1 if solved == 1 else 3
                else:
                    interval *= ease
                ease = min(3.0, ease + 0.05)
            else:
                interval = 1 if 0 < interval < 1 else _SHORT_INTERVAL
                ease = max(1.3, ease - 0.2)
            scheduled = attempts > solved or (puzzle is not None and puzzle["source"] == "game")
            due_at = now + interval * _DAY if scheduled else None
            self._db.execute(
                """
                INSERT INTO progress (puzzle_id, attempts, solved, ease, interval_days, due_at, last_at, last_result)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(puzzle_id) DO UPDATE SET
                    attempts = excluded.attempts, solved = excluded.solved, ease = excluded.ease,
                    interval_days = excluded.interval_days, due_at = excluded.due_at,
                    last_at = excluded.last_at, last_result = excluded.last_result
                """,
                (puzzle_id, attempts, solved, ease, interval, due_at, now, int(bool(success))),
            )

            profile = self.get_profile("puzzle_rating", _INITIAL_RATING)
            rating, rd = profile["rating"], profile["rd"]
            before = after = None
            delta = 0
            if rated and puzzle_id.startswith("L"):
                last = self._db.execute(
                    "SELECT at FROM attempts WHERE rating_before IS NOT NULL ORDER BY id DESC LIMIT 1"
                ).fetchone()
                days = max(0, (now - last["at"]) / _DAY) if last else 0
                before = rating
                rating, rd = update_puzzle_rating(rating, rd, days, puzzle["rating"] if puzzle else 1200, success)
                after = rating
                delta = after - before
                self._set_profile("puzzle_rating", {
                    "rating": rating, "rd": rd, "history": [*profile["history"][-59:], rating],
                })

            streak = self.get_profile("streak", 0) + 1 if success else 0
            best_streak = max(streak, self.get_profile("best_streak", 0))
            self._set_profile("streak", streak)
            self._set_profile("best_streak", best_streak)
            if themes is None:
                themes = json.loads(puzzle["themes"]) if puzzle else []
            self._db.execute(
                """
                INSERT INTO attempts (puzzle_id, at, success, mode, time_ms, rating_before, rating_after, themes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (puzzle_id, now, int(bool(success)), mode, time_ms, before, after, " ".join(themes)),
            )
            return {
                "rating": rating, "rd": rd, "delta": delta, "streak": streak,
                "best_streak": best_streak, "next_due": due_at,
            }

    def weak_themes(self, limit=6) -> list[dict]:
        with self._lock:
            counts = Counter()
            successes = Counter()
            for row in self._db.execute("SELECT success, themes FROM attempts ORDER BY id DESC LIMIT 300"):
                for theme in set(row["themes"].split()) - _PHASES:
                    counts[theme] += 1
                    successes[theme] += row["success"]
            game_counts = dict(self._db.execute(
                """
                SELECT t.theme, COUNT(*) FROM puzzle_themes AS t JOIN puzzles AS p ON p.id = t.puzzle_id
                WHERE p.source = 'game' GROUP BY t.theme
                """
            ))
            imported = self._has_lichess()
            weaknesses = []
            for theme in (counts.keys() | game_counts.keys()) - _PHASES:
                if imported and self._db.execute(
                    """
                    SELECT 1 FROM puzzle_themes AS t CROSS JOIN puzzles AS p
                    WHERE t.theme = ? AND p.id = t.puzzle_id AND p.source = 'lichess' LIMIT 1
                    """,
                    (theme,),
                ).fetchone() is None:
                    continue
                rate = (successes[theme] + 2) / (counts[theme] + 3)
                from_games = game_counts.get(theme, 0)
                weaknesses.append({
                    "theme": theme, "attempts": counts[theme], "success_rate": rate,
                    "weight": (1 - rate) + 0.15 * math.log1p(from_games) + 0.05, "from_games": from_games,
                })
            return sorted(weaknesses, key=lambda item: (-item["weight"], item["theme"]))[:limit]

    def stats(self) -> dict:
        with self._lock:
            now = time.time()
            today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            attempts = self._db.execute(
                """
                SELECT COUNT(*) AS total_attempts, COALESCE(SUM(success), 0) AS solved,
                       COUNT(*) FILTER (WHERE at >= ?) AS attempts_today,
                       COALESCE(SUM(success) FILTER (WHERE at >= ?), 0) AS solved_today
                FROM attempts
                """,
                (today, today),
            ).fetchone()
            due = self._db.execute(
                "SELECT COUNT(*) FROM progress AS pr JOIN puzzles AS p ON p.id = pr.puzzle_id WHERE pr.due_at <= ?",
                (now,),
            ).fetchone()[0]
            game_puzzles = self._db.execute("SELECT COUNT(*) FROM puzzles WHERE source = 'game'").fetchone()[0]
            total = attempts["total_attempts"]
            profile = self.get_profile("puzzle_rating", _INITIAL_RATING)
            return {
                "rating": profile["rating"], "rd": profile["rd"], "history": list(profile["history"]),
                "streak": self.get_profile("streak", 0), "best_streak": self.get_profile("best_streak", 0),
                "attempts_today": attempts["attempts_today"], "solved_today": attempts["solved_today"],
                "total_attempts": total, "success_rate": attempts["solved"] / total if total else 0.0,
                "due_count": due, "game_puzzles": game_puzzles, "lichess_count": self.lichess_count(),
                "rush_best": self.get_profile("rush_best", 0), "games": self.game_stats(),
            }


def download_lichess(dest, progress=None):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    request = Request(LICHESS_URL, headers={"User-Agent": "ChessWorkspace/1.0"})
    with urlopen(request, timeout=30) as response, partial.open("wb") as output:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
        if total and done != total:
            raise OSError(f"Incomplete Lichess download ({done} of {total} bytes)")
    partial.replace(dest)


def tag_themes(board, best_move_uci, pv_ucis) -> list[str]:
    themes = [phase(board, opening_plies=20)]

    color = board.turn
    cursor = board.copy(stack=False)
    for ply, uci in enumerate(islice(pv_ucis, 5), 1):
        try:
            move = cursor.parse_uci(uci)
        except ValueError:
            break
        if not move:
            break
        cursor.push(move)
        if ply % 2 == 1 and cursor.is_checkmate():
            themes.extend(("mate", f"mateIn{(ply + 1) // 2}"))
            break

    try:
        best = board.parse_uci(best_move_uci)
    except ValueError:
        return themes
    if not best:
        return themes
    if best.promotion:
        themes.append("promotion")
    if board.is_capture(best):
        captured_square = best.to_square
        if board.is_en_passant(best):
            captured_square += -8 if color else 8
        if not board.attackers(not color, captured_square):
            themes.append("hangingPiece")

    cursor = board.copy(stack=False)
    cursor.push(best)
    moved_square = cursor.king(color) if board.is_castling(best) else best.to_square
    targets = cursor.attacks(moved_square) & cursor.occupied_co[not color] & ~cursor.pawns
    if len(targets) >= 2:
        themes.append("fork")
    return themes
