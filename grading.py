"""Move grades and accuracy from already-scored engine lines."""
from dataclasses import dataclass
import math

import chess
import chess.engine

_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
           chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}


CLASSIFICATIONS = (
    "brilliant", "great", "best", "excellent", "good", "book", "inaccuracy", "mistake", "miss", "blunder",
)
_BAD = {"inaccuracy", "mistake", "miss", "blunder"}
_TB_RANK = {"loss": 0, "draw": 1, "win": 2}
PHASES = ("opening", "middlegame", "endgame")


def move_accuracy(win_loss):
    acc = 103.1668 * math.exp(-0.04354 * max(0.0, win_loss)) - 3.1669
    return max(0.0, min(100.0, acc))


def game_accuracy(items):
    if not items:
        return None
    accuracies = [item["accuracy"] for item in items]
    weights = [_accuracy_weight(item) for item in items]
    total = sum(weights)
    if total <= 0:
        weights, total = [1.0] * len(items), float(len(items))
    arith = sum(a * w for a, w in zip(accuracies, weights)) / total
    # Blend with harmonic mean so big blunders meaningfully impact overall accuracy.
    harm = total / sum(w / max(5.0, a) for a, w in zip(accuracies, weights))
    return round((arith + harm) / 2.0, 1)


def _accuracy_weight(item):
    """Moves that cannot change the result count for less: forced moves, book, decided positions."""
    if item["_forced"]:
        return 0.0
    if item["class"] == "book":
        return 0.5
    before, after = item["_best_wp"], item["_played_wp"]
    if (before >= 97 and after >= 97) or (before <= 3 and after <= 3):
        return 0.3
    return 1.0


def is_sacrifice(board, move, pv, *, require_recapture=False):
    if len(pv) < 2 or pv[0] != move:
        return False
    after = board.copy(stack=False)
    before_mat = _material_balance(after, board.turn)
    after.push(move)
    reply = pv[1]
    if require_recapture and (len(pv) < 3 or reply.to_square != move.to_square):
        return False
    if reply in after.legal_moves and after.is_capture(reply):
        after.push(reply)
        if len(pv) >= 3 and pv[2] in after.legal_moves:
            after.push(pv[2])
        return before_mat - _material_balance(after, board.turn) >= 2
    return False


def phase(board, opened_from_start=True, *, opening_plies=14):
    piece_count = (board.occupied & ~(board.kings | board.pawns)).bit_count()
    if piece_count <= 6:
        return "endgame"
    if opened_from_start and board.ply() < opening_plies:
        return "opening"
    return "middlegame"


def win_percent(row, color):
    """Expected score percentage in the requested color's perspective."""
    score = row.get("score")
    if score is not None and score.pov(color).is_mate():
        return 100.0 if score.pov(color) > chess.engine.Cp(0) else 0.0
    if (wdl := row.get("wdl")) is not None:
        return 100.0 * wdl.pov(color).expectation()
    cp = score.pov(color).score() if score is not None else 0
    cp = max(-2500, min(2500, cp))
    return 100.0 / (1.0 + math.exp(-0.00368208 * cp))


def _centipawn_loss(best, played):
    if best.is_mate() or played.is_mate():
        return None
    return max(0, best.score() - played.score())


def _loss_class(loss):
    for upper, label in ((3.5, "excellent"), (7, "good"), (13, "inaccuracy"), (22, "mistake")):
        if loss <= upper:
            return label
    return "blunder"


def _material_balance(board, color):
    return sum(_VALUES[piece.piece_type] * (1 if piece.color == color else -1)
               for piece in board.piece_map().values())


def phase_rating(move_items, phase):
    bucket = [m for m in move_items if m["phase"] == phase]
    if not bucket:
        return None
    avg_acc = sum(m["accuracy"] for m in bucket) / len(bucket)
    if any(m["class"] == "brilliant" for m in bucket) and avg_acc >= 85:
        return "brilliant"
    if avg_acc >= 93:
        return "best"
    if avg_acc >= 86:
        return "great"
    if avg_acc >= 78:
        return "excellent"
    if avg_acc >= 68:
        return "good"
    if avg_acc >= 56:
        return "inaccuracy"
    if avg_acc >= 42:
        return "mistake"
    return "blunder"


def _explain_move(cls, san, best_san, best, played):
    if cls == "brilliant":
        return f"{san} is a strong sacrifice that keeps the position playable."
    if cls == "great":
        return f"{san} ranks clearly ahead of the alternatives."
    if cls == "best":
        if played == chess.engine.MateGiven:
            return f"{san} ends the game in checkmate."
        if best.is_mate() and best > chess.engine.Cp(0):
            return f"{san} is the best move, forcing checkmate."
        return f"{san} is the engine's top move."
    if cls == "excellent":
        return f"{san} is close in evaluation to {best_san}."
    if cls == "miss":
        return f"{san} missed a chance to gain a clear advantage. {best_san} was stronger."
    if cls == "blunder" and played.is_mate() and played < chess.engine.Cp(0):
        return f"{san} allows forced checkmate in {abs(played.mate())}. {best_san} was stronger."
    return f"{san} is rated {cls}. {best_san} was stronger."



@dataclass(frozen=True)
class MoveGrade:
    classification: str
    label: str
    explanation: str
    win_loss: float
    cp_loss: int | None
    accuracy: float
    best_move: str
    best_san: str
    engine_best: bool
    tablebase: dict | None
    walks_into_mate: bool

    def as_dict(self):
        return {
            "class": self.classification, "label": self.label, "explanation": self.explanation,
            "win_loss": round(self.win_loss, 1), "cp_loss": self.cp_loss, "accuracy": self.accuracy,
            "best_move": self.best_move, "best_san": self.best_san,
            "engine_best": self.engine_best,
        }


def grade_move(board, move, rows, played_row, *, prev_win_loss=0.0, is_book=None, tablebase=None,
               human_probability=None, human_level=None):
    """Grade a legal move using ranked lines and optional game context."""
    color = board.turn
    best_row = rows[0]
    best_move = best_row["pv"][0]
    played_san, best_san = board.san(move), board.san(best_move)
    best, played = best_row["score"].pov(color), played_row["score"].pov(color)
    best_wp, played_wp = win_percent(best_row, color), win_percent(played_row, color)
    is_best = move == best_move
    delivers_mate = played == chess.engine.MateGiven
    win_loss = 0.0 if is_best or delivers_mate else max(0.0, best_wp - played_wp)
    cp_loss = _centipawn_loss(best, played)
    if is_best and cp_loss is not None:
        cp_loss = 0
    walks_into_mate = not is_best and played.is_mate() and played < chess.engine.Cp(0) and (
        not best.is_mate() or best > chess.engine.Cp(0)
    )
    misses_mate = not is_best and best.is_mate() and best > chess.engine.Cp(0) and played <= chess.engine.Cp(0)

    if delivers_mate:
        cls = "best"
    elif is_best and played_wp >= 45 and is_sacrifice(board, move, played_row.get("pv", ())):
        cls = "brilliant"
    elif is_best and len(rows) > 1 and best_wp - win_percent(rows[1], color) >= 8:
        cls = "great"
    elif is_best:
        cls = "best"
    elif walks_into_mate or misses_mate:
        cls = "blunder"
    elif win_loss > 13 and prev_win_loss >= 10 and best_wp >= 62 and played_wp >= 40:
        cls = "miss"
    else:
        cls = _loss_class(win_loss)

    explanation = _explain_move(cls, played_san, best_san, best, played)
    if misses_mate and not walks_into_mate:
        explanation = f"{played_san} misses a forced checkmate. {best_san} forces mate."
    accuracy_loss = win_loss
    if (is_book is not None and cls not in ("brilliant", "great")
            and not delivers_mate and board.ply() < 30 and win_loss <= 7):
        after = board.copy(stack=False)
        after.push(move)
        if is_book(after):
            cls = "book"
            explanation = f"{played_san} is a book move."

    tb_info = None
    if tablebase and tablebase.get("before") in _TB_RANK and tablebase.get("after") in _TB_RANK:
        before, after = tablebase["before"], tablebase["after"]
        optimal = bool(tablebase.get("optimal"))
        tb_info = {"before": before, "after": after, "optimal": optimal}
        tb_best = [chess.Move.from_uci(uci) for uci in tablebase.get("best") or ()]
        tb_best = [candidate for candidate in tb_best if candidate in board.legal_moves]
        if tb_best and best_move not in tb_best:
            best_move = move if move in tb_best else tb_best[0]
            best_san = board.san(best_move)
        if _TB_RANK[after] < _TB_RANK[before]:
            cls = "blunder"
            accuracy_loss = max(win_loss, 40.0)
            lost = "a won" if before == "win" else "a drawn"
            explanation = f"{played_san} throws away {lost} position (tablebase). {best_san} holds it."
        else:
            accuracy_loss = 0.0
            if optimal:
                cls = cls if cls in ("brilliant", "great") else "best"
                explanation = f"{played_san} is perfect play according to the tablebase."
            elif cls in _BAD:
                cls = "excellent"
                explanation = f"{played_san} keeps the tablebase result, though {best_san} is faster."

    if human_probability is not None:
        if cls == "brilliant" and human_probability >= 0.35:
            cls = "best"
            explanation = f"{played_san} is the top move, and an easy find at this level."
        elif (cls == "best" and not delivers_mate and human_probability < 0.12 and not tb_info
              and 20 <= best_wp <= 97 and board.legal_moves.count() > 2):
            cls = "great"
            explanation = (f"{played_san} is the best move, and only {round(human_probability * 100)}% "
                           f"of ~{human_level} players find it.")

    walks_into_mate = walks_into_mate and cls == "blunder"
    label = "Best move" if cls == "best" else cls.title()
    if walks_into_mate:
        label = f"Walks into mate in {abs(played.mate())}"
    return MoveGrade(cls, label, explanation, win_loss, cp_loss, round(move_accuracy(accuracy_loss), 1),
                     best_move.uci(), best_san, is_best, tb_info, walks_into_mate)
