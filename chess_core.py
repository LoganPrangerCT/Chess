"""Local chess position helpers."""
from pathlib import Path
import sys

import chess

APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


def detect_flipped(pieces, default=False):
    """Guess whether a scanned board shows Black at the bottom.

    ``pieces`` is 64 symbols in screenshot order (top-left first). White pawns and the
    white king normally sit in the lower half, black ones in the upper half; kings count
    double. Positions with no clear signal (bare or symmetric) keep ``default``.
    """
    score = 0.0
    for index, symbol in enumerate(pieces):
        weight = {"p": 1, "k": 2}.get(symbol.lower())
        if weight:
            toward_bottom = index // 8 - 3.5
            score += weight * toward_bottom if symbol.isupper() else -weight * toward_bottom
    if abs(score) < 1:
        return default
    return score < 0


def board_from_scan(pieces, flipped, color):
    board = chess.Board.empty()
    for index, symbol in enumerate(reversed(pieces) if flipped else pieces):
        if symbol != ".":
            board.set_piece_at(chess.square(index % 8, 7 - index // 8), chess.Piece.from_symbol(symbol))
    board.turn = color
    # A midgame image cannot show whether either king or rook moved earlier.
    if board.turn == chess.WHITE and board.board_fen() == chess.STARTING_BOARD_FEN:
        board.set_castling_fen("KQkq")
    return board


def board_outcome(board, *, claim_reached=False):
    outcome = board.outcome()
    if outcome is not None or not claim_reached:
        return outcome
    if board.is_fifty_moves():
        return chess.Outcome(chess.Termination.FIFTY_MOVES, None)
    if board.is_repetition(3):
        return chess.Outcome(chess.Termination.THREEFOLD_REPETITION, None)
    return None


def game_outcome(board, *, claim_reached=True):
    """Return structured game-over metadata including threefold repetition and 50-move rule."""
    if not board.is_valid():
        return {"over": False, "result": None, "winner": None, "reason": None}
    # In bot play, auto-claim only after the qualifying position has been reached.
    outcome = board_outcome(board, claim_reached=claim_reached)
    if outcome is None:
        return {"over": False, "result": None, "winner": None, "reason": None}
    labels = {
        chess.Termination.CHECKMATE: "Checkmate",
        chess.Termination.STALEMATE: "Stalemate",
        chess.Termination.INSUFFICIENT_MATERIAL: "Insufficient material",
        chess.Termination.SEVENTYFIVE_MOVES: "75-move rule",
        chess.Termination.FIVEFOLD_REPETITION: "Fivefold repetition",
        chess.Termination.FIFTY_MOVES: "50-move rule",
        chess.Termination.THREEFOLD_REPETITION: "Threefold repetition",
    }
    winner = "white" if outcome.winner is True else "black" if outcome.winner is False else "draw"
    return {
        "over": True,
        "result": outcome.result(),
        "winner": winner,
        "reason": labels.get(outcome.termination, "Game over"),
    }


def position(board):
    valid = board.is_valid()
    in_check = valid and board.is_check()
    king_sq = board.king(board.turn) if in_check else None
    return {
        "fen": board.fen(),
        "pieces": {chess.square_name(sq): piece.symbol() for sq, piece in board.piece_map().items()},
        "turn": "white" if board.turn else "black",
        "in_check": in_check,
        "check_square": chess.square_name(king_sq) if king_sq is not None else None,
        "outcome": game_outcome(board),
        "insufficient": {"white": board.has_insufficient_material(chess.WHITE),
                         "black": board.has_insufficient_material(chess.BLACK)},
        "legal": [{"uci": m.uci(), "san": board.san(m)} for m in board.legal_moves] if valid else [],
    }


def build_board(data):
    moves = data.get("moves")
    if isinstance(moves, list):
        board = chess.Board(data.get("start_fen", chess.STARTING_FEN))
        for uci in moves:
            move = chess.Move.from_uci(uci)
            if move not in board.legal_moves:
                raise ValueError("Invalid move sequence.")
            board.push(move)
        return board
    return chess.Board(data["fen"])
