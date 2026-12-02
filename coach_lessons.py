"""Chess facts and feedback for positions used by the Coach."""
import chess

from chess_core import position
from grading import material_balance


_CENTER = chess.SquareSet([chess.D4, chess.E4, chess.D5, chess.E5])


def arrows_from(square, targets):
    return [chess.square_name(square) + chess.square_name(target) for target in targets]


def check_arrows(after):
    king = after.king(after.turn)
    return [chess.square_name(checker) + chess.square_name(king) for checker in after.checkers()]


def move_motif(board, move, after):
    if after.is_checkmate():
        return "mate", "it delivers checkmate", check_arrows(after)
    if board.is_castling(move):
        rook_file = "hf" if board.is_kingside_castling(move) else "ad"
        rank = chess.square_name(move.from_square)[1]
        return "castling", "it tucks the king away and brings the rook toward the center", [rook_file[0] + rank + rook_file[1] + rank]
    if move.promotion:
        return "promotion", f"it promotes the pawn to a {chess.piece_name(move.promotion)}", check_arrows(after)
    if board.is_en_passant(move):
        return "capture", "it takes the pawn en passant", check_arrows(after)
    captured = board.piece_type_at(move.to_square)
    if captured:
        reason = f"it takes the {chess.piece_name(captured)} on {chess.square_name(move.to_square)}"
        return "capture", reason + (" with check" if after.is_check() else ""), check_arrows(after)

    if after.is_check():
        return "check", "it gives check and forces a reply to the threat against the king", check_arrows(after)
    enemy = not board.turn
    for square in after.attacks(move.to_square) & after.occupied_co[enemy] & ~after.kings:
        if after.is_pinned(enemy, square) and not board.is_pinned(enemy, square):
            piece = chess.piece_name(after.piece_type_at(square))
            return "pin", f"it pins the {piece} on {chess.square_name(square)} to the king", arrows_from(move.to_square, [square])

    piece = board.piece_type_at(move.from_square)
    start_rank = 0 if board.turn else 7
    if (board.fullmove_number <= 12 and piece in (chess.KNIGHT, chess.BISHOP)
            and chess.square_rank(move.from_square) == start_rank
            and chess.square_rank(move.to_square) != start_rank):
        reason = f"it develops your {chess.piece_name(piece)} off the back rank"
        center = after.attacks(move.to_square) & _CENTER
        if center:
            reason += " and controls " + " and ".join(map(chess.square_name, center))
        return "development", reason, arrows_from(move.to_square, center)
    if piece == chess.PAWN and move.to_square in _CENTER:
        return "center", f"it places a pawn in the center on {chess.square_name(move.to_square)}", []
    threats = after.attacks(move.to_square) & after.occupied_co[enemy] & ~(after.kings | after.pawns)
    for square in threats - board.attacks(move.from_square):
        if not after.is_attacked_by(enemy, square):
            target = chess.piece_name(after.piece_type_at(square))
            return "threat", f"it attacks the undefended {target} on {chess.square_name(square)}", arrows_from(move.to_square, [square])
    return None, None, []


def lesson_line(board, puzzle):
    meta = puzzle["meta"]
    moves = meta.get("line") or puzzle["solution"]
    cursor = board.copy(stack=False)
    line = []
    for uci in moves:
        if cursor.is_game_over():
            break
        try:
            move = cursor.parse_uci(uci)
        except ValueError:
            break
        if not move:
            break
        san = cursor.san(move)
        cursor.push(move)
        line.append({"move": uci, "san": san, "position": position(cursor)})
    return line


def fork_explanation(board, moves):
    cursor = board.copy(stack=False)
    for index, uci in enumerate(moves[:-2]):
        move = chess.Move.from_uci(uci)
        if move not in cursor.legal_moves:
            return None
        san = cursor.san(move)
        cursor.push(move)
        if index % 2:
            continue
        targets = cursor.attacks(move.to_square) & cursor.occupied_co[cursor.turn] & ~cursor.pawns
        if len(targets) < 2:
            continue
        follow_up = cursor.copy(stack=False)
        reply = chess.Move.from_uci(moves[index + 1])
        if reply not in follow_up.legal_moves:
            return None
        follow_up.push(reply)
        capture = chess.Move.from_uci(moves[index + 2])
        if (capture in follow_up.legal_moves and capture.from_square == move.to_square
                and capture.to_square in targets and follow_up.is_capture(capture)):
            piece = chess.piece_name(follow_up.piece_type_at(capture.to_square))
            return index, f"the line sets up {san}, a fork that takes the {piece} on {chess.square_name(capture.to_square)}", arrows_from(move.to_square, targets)
    return None


def reply_feedback(board, move, reply=None, mate_in=None):
    if not reply and not mate_in:
        return ""
    after = board.copy(stack=False)
    after.push(move)
    san = board.san(move)
    if mate_in:
        return f"{san} allows mate in {mate_in}."
    try:
        response = after.parse_uci(reply)
    except ValueError:
        return ""
    reply_san = after.san(response)
    captured = after.piece_type_at(response.to_square)
    if captured:
        piece = chess.piece_name(captured)
        return f"After {san}, {reply_san} takes your {piece} on {chess.square_name(response.to_square)}."
    side = "White" if after.turn else "Black"
    return f"After {san}, look at {side}’s reply {reply_san}."


def lesson_feedback(board, puzzle, attempted, accepted, line=None):
    meta = puzzle["meta"]
    line = lesson_line(board, puzzle) if line is None else line

    best = board.parse_uci(puzzle["solution"][0])
    after = board.copy(stack=False)
    after.push(best)
    _, reason, _ = move_motif(board, best, after)
    fork = fork_explanation(board, [step["move"] for step in line])
    key_step = 0
    if len(line) > 1 and len(line) % 2 and line[-1]["san"].endswith("#"):
        reason = f"the line reaches checkmate in {(len(line) + 1) // 2} moves"
        key_step = len(line)
    elif fork:
        key_step, reason, _ = fork
        key_step += 1
    else:
        if line:
            end = chess.Board(line[-1]["position"]["fen"])
            gain = material_balance(end, board.turn) - material_balance(board, board.turn)
            if len(line) > 1 and gain >= 2:
                reason = f"the line gains material ({gain} points by {line[-1]['san']})"
    best_san = board.san(best)
    if reason:
        insight = f"I’d play {best_san} here because {reason}."
    else:
        insight = f"I’d start with {best_san} and calculate the line shown below."
        if len(line) == 1:
            insight = f"I’d try {best_san}. Compare it with the move you considered."

    played = meta.get("played")
    if played:
        played_move = board.parse_uci(played)
        consequence = reply_feedback(board, played_move, meta.get("reply"), meta.get("mate_in"))
        if board.piece_type_at(played_move.from_square) == chess.PAWN and reason and reason.startswith("it develops"):
            insight += f" {board.san(played_move)} spends the turn on a pawn move and leaves that piece on its starting rank."
        if consequence:
            insight += " In your game: " + consequence
    if accepted and attempted != best:
        insight = f"{board.san(attempted)} also works. " + insight
    cursor = board.copy(stack=False)
    explained = []
    for index, entry in enumerate(line):
        move = cursor.parse_uci(entry["move"])
        played = cursor.copy(stack=False)
        played.push(move)
        _, why, arrows = move_motif(cursor, move, played)
        if fork and index == fork[0]:
            _, why, arrows = fork
        explanation = f"{entry['san']} is useful because {why}." if why else f"{entry['san']} continues the recommended line."
        explained.append({**entry, "explanation": explanation, "arrows": arrows})
        cursor = played
    return {"insight": insight, "line": explained, "key_step": key_step}
