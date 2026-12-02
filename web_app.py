"""Loopback HTTP interface for the local chess browser workspace."""
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
import base64
import binascii
import json
import mimetypes
import re
import socket
import sys
import webbrowser

import chess
from PIL import Image, UnidentifiedImageError

import training
from analysis import analyze, coach_check
from bot_engine import bot_turn
from chess_core import board_from_scan, build_board, game_outcome, position, detect_flipped
from engine import LEELA
from game_review import ArchivedGame, archive_page, replay_nodes
from maia_engine import available as maia_available
from rating import MAIA_RATINGS
from recognition import FENSHOT, THEMES, scan_for_review

ROOT = Path(__file__).resolve().parent
PORT = 8768
ORIGIN = f"http://127.0.0.1:{PORT}"
_JS_PATH = re.compile(r"/js/[a-z_]+\.js")
_SCRIPT_ORDER = ("core", "board", "scanner", "review", "play", "puzzles", "coach", "library", "app")


def read_board(data):
    theme = data.get("theme", FENSHOT)
    if theme not in THEMES:
        raise ValueError("Select a supported vision model.")
    try:
        with Image.open(BytesIO(base64.b64decode(data["image"], validate=True))) as captured:
            width, height = captured.size
            if min(width, height) < 96 or max(width, height) > 2048 or abs(width - height) > max(width, height) * .2:
                raise ValueError("Select the full square board, at least 96 pixels wide.")
            symbols, uncertain, aligned = scan_for_review(captured, theme)
    except (UnidentifiedImageError, Image.DecompressionBombError, binascii.Error) as exc:
        raise ValueError("The shared board frame could not be read.") from exc
    # Read orientation from the pieces themselves, so a board shown from Black's side scans correctly.
    flipped = detect_flipped(symbols, default=bool(data.get("flipped")))
    board = board_from_scan(symbols, flipped, data.get("turn") != "black")
    flagged = [chess.square_name(63 - sq if flipped else sq) for idx in uncertain
               for sq in [chess.square(idx % 8, 7 - idx // 8)]]
    preview = BytesIO()
    aligned.save(preview, "PNG")
    return {"position": position(board), "flagged": flagged, "flipped": flipped,
            "capture": "data:image/png;base64," + base64.b64encode(preview.getvalue()).decode("ascii")}


def bot_move(data):
    board = build_board(data)
    if not board.is_valid():
        raise ValueError("Invalid chess position.")
    if game_outcome(board)["over"] or not any(board.legal_moves):
        raise ValueError("The game is already over.")
    rating = data.get("rating", 1000)
    return bot_turn(board, rating if rating == "max" else int(rating))


def coach_request(data):
    board = build_board(data)
    if not board.is_valid():
        raise ValueError("Invalid chess position.")
    claim_reached = "start_fen" not in data
    if game_outcome(board, claim_reached=claim_reached)["over"] or not any(board.legal_moves):
        raise ValueError("The game is already over.")
    move = chess.Move.from_uci(data["move"])
    if move not in board.legal_moves:
        raise ValueError("That move is illegal in this position.")
    rating = data.get("player_rating")
    return coach_check(board, move, claim_reached=claim_reached,
                       previous_win_loss=float(data.get("previous_win_loss", 0)),
                       player_rating=int(rating) if rating is not None else None)


def board_command(route, data):
    board = build_board(data) if route in ("move", "analyze") else chess.Board(data["fen"])
    if route == "turn":
        board.turn = data["turn"] == "white"
        board.ep_square = None
    elif route == "move":
        move = chess.Move.from_uci(data["move"])
        if not board.is_valid() or move not in board.legal_moves:
            raise ValueError("That move is illegal in this position.")
        san = board.san(move)
        board.push(move)
        return {"position": position(board), "san": san}
    elif route == "edit":
        target = chess.parse_square(data["target"])
        if data.get("source"):
            piece = board.remove_piece_at(chess.parse_square(data["source"]))
        else:
            piece = chess.Piece.from_symbol(data["piece"]) if data.get("piece") else None
        board.set_piece_at(target, piece)
        board.castling_rights = board.clean_castling_rights()
        board.ep_square = None
    elif route == "analyze":
        if not board.is_valid():
            if board.status() & chess.STATUS_OPPOSITE_CHECK:
                raise ValueError("The other king is already in check. Check the side to move.")
            raise ValueError("Correct the position before analyzing.")
        played = chess.Move.from_uci(data["played"]) if data.get("played") else None
        if played is not None and played not in board.legal_moves:
            raise ValueError("The recorded move is invalid for this position.")
        return analyze(board, data.get("speed"), played, include_pv=data.get("include_pv") is not False)
    elif route != "position":
        raise ValueError("Unknown position operation.")
    return position(board)


def archive(data):
    months = data.get("months")
    if months is not None and (not isinstance(months, list) or any(
            not isinstance(m, str) or len(m) != 7 or not m[:4].isdigit() or m[4] != "/"
            or m[5:] not in {f"{i:02}" for i in range(1, 13)} for m in months)):
        raise ValueError("Invalid archive month.")
    player = data["username"]
    games, remaining = archive_page(player, months)
    return {"games": [{**asdict(game), "title": game.title, "label": game.label} for game in games],
            "remaining": remaining}


def replay(data):
    game = ArchivedGame(**{name: data[name] for name in ArchivedGame.__dataclass_fields__})
    nodes = replay_nodes(game)
    return {
        "title": game.title,
        "white": game.white,
        "black": game.black,
        "result": game.result,
        "flipped": game.black.lower() == game.player,
        "pgn": game.pgn,
        "nodes": [
            {
                "position": position(node.board()),
                "played": nodes[i + 1].move.uci() if i + 1 < len(nodes) else None,
                "san": node.san() if i else None,
            }
            for i, node in enumerate(nodes)
        ],
    }


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if sys.stderr is not None:
            super().log_message(format, *args)

    def trusted_host(self):
        return self.headers.get("Host") in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}

    def body(self, status, value, content_type):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(value)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; style-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(value)
        except ConnectionError:
            pass

    def json(self, value, status=200):
        self.body(status, json.dumps(value).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if not self.trusted_host():
            return self.json({"error": "Use the local app URL."}, 403)
        if self.path == "/api/status":
            return self.json(LEELA.status())
        if self.path == "/api/initial":
            return self.json({"position": position(chess.Board()), "themes": THEMES, "maia": maia_available(),
                              "maia_range": [MAIA_RATINGS[0], MAIA_RATINGS[-1]]})
        if self.path == "/api/puzzles/overview":
            try:
                return self.json(training.puzzles_overview())
            except Exception as exc:
                return self.json({"error": str(exc)}, 503)
        if self.path == "/api/games/bot":
            return self.json(training.bot_games())
        if self.path == "/api/puzzles/themes":
            return self.json({"themes": training.store().themes_list()})
        if self.path == "/api/openings/families":
            try:
                return self.json(training.opening_families())
            except Exception as exc:
                return self.json({"error": str(exc)}, 503)
        if self.path in {"/", "/app.js", "/style.css"}:
            file = ROOT / "web" / ("index.html" if self.path == "/" else self.path[1:])
            if self.path == "/app.js" and not file.is_file():
                try:
                    script = b"\n;\n".join((file.parent / "js" / f"{name}.js").read_bytes()
                                          for name in _SCRIPT_ORDER)
                except FileNotFoundError:
                    return self.json({"error": "Page not found."}, 404)
                return self.body(200, script, "text/javascript; charset=utf-8")
        elif _JS_PATH.fullmatch(self.path):
            file = ROOT / "web" / self.path[1:]
            if not file.is_file():
                return self.json({"error": "Page not found."}, 404)
        elif self.path == "/assets/app.ico":
            file = ROOT / self.path[1:]
        elif self.path.startswith("/assets/cburnett/"):
            name = self.path.rsplit("/", 1)[-1]
            if name not in {color + piece + ".png" for color in "wb" for piece in "KQRBNP"}:
                return self.json({"error": "Image not found."}, 404)
            file = ROOT / "assets" / "cburnett" / name
        else:
            return self.json({"error": "Page not found."}, 404)
        content_type = {".html":"text/html; charset=utf-8", ".js":"text/javascript; charset=utf-8",
                        ".css":"text/css; charset=utf-8"}.get(file.suffix) or mimetypes.guess_type(file)[0]
        self.body(200, file.read_bytes(), content_type or "application/octet-stream")

    def do_POST(self):
        if not self.trusted_host() or self.headers.get("Origin") not in {
                None, ORIGIN, f"http://localhost:{PORT}"} or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.json({"error": "Use the local app page."}, 403)
        if self.headers.get_content_type() != "application/json":
            return self.json({"error": "Expected JSON."}, 415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8_000_000:
                return self.json({"error": "The request is empty or too large."}, 413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            route = self.path.removeprefix("/api/")
            handlers = {
                "scan": read_board,
                "archive": archive,
                "replay": replay,
                "review-game": training.full_review,
                "bot-move": bot_move,
                "coach": coach_request,
                "coach/next": training.coach_next,
                "coach/answer": training.coach_answer,
                "games/save": training.save_game,
                "puzzles/next": training.next_puzzle,
                "puzzles/result": training.puzzle_result,
                "puzzles/check": training.puzzle_check,
                "puzzles/import-lichess": training.import_lichess,
                "puzzles/import-chesscom": training.import_chesscom,
                "openings/drill": training.opening_drill,
            }
            if route in handlers:
                result = handlers[route](data)
            elif route in ("position", "turn", "move", "edit", "analyze"):
                result = board_command(route, data)
            else:
                return self.json({"error": "Operation not found."}, 404)
            self.json(result)
        except (ValueError, KeyError, TypeError) as exc:
            self.json({"error": str(exc)}, 400)
        except Exception as exc:
            self.json({"error": str(exc)}, 503)


def _warm_engine():
    try:
        LEELA.warm()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)


def main():
    try:
        server = LocalServer(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        if getattr(exc, "winerror", None) in (10013, 10048):
            if "--open" in sys.argv:
                webbrowser.open(ORIGIN)
                return
        raise
    print(f"Chess Workspace is running at {ORIGIN}", flush=True)
    Thread(target=_warm_engine, daemon=True).start()
    Thread(target=training.review_worker, daemon=True).start()
    if "--open" in sys.argv:
        webbrowser.open(ORIGIN)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
