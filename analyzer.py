import chess
import chess.pgn
import chess.engine

STOCKFISH_PATH = r"C:\Users\ilkin\OneDrive\Desktop\chessai\stockfish-windows-x86-64-avx2.exe"


# -----------------------------
# Human explanation layer
# -----------------------------
def explain(diff, best_move, played_move):
    parts = []

    if diff <= -200:
        parts.append("❌ Blunder: severe tactical or material loss.")
    elif diff <= -100:
        parts.append("⚠️ Mistake: clear disadvantage created.")
    elif diff <= -40:
        parts.append("⚡ Inaccuracy: small but meaningful downgrade.")
    else:
        parts.append("✅ Solid move.")

    if best_move and best_move != played_move:
        parts.append(f"Engine preferred: {best_move}.")

    return " ".join(parts)


# -----------------------------
# Load PGN
# -----------------------------
pgn = open("game.pgn")
game = chess.pgn.read_game(pgn)

board = game.board()

# -----------------------------
# Start engine
# -----------------------------
engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)

print("\n=== CHESS ANALYSIS REPORT ===\n")

node = game
move_number = 1

while node.variations:
    next_node = node.variation(0)
    move = next_node.move

    # -----------------------------
    # ENGINE ANALYSIS (BEFORE MOVE)
    # -----------------------------
    info = engine.analyse(
        board,
        chess.engine.Limit(depth=15)
    )

    eval_before = info["score"].white().score(mate_score=10000)
    best_move = info.get("pv", [None])[0]

    # -----------------------------
    # PLAY MOVE
    # -----------------------------
    board.push(move)

    # -----------------------------
    # ENGINE ANALYSIS (AFTER MOVE)
    # -----------------------------
    info_after = engine.analyse(
        board,
        chess.engine.Limit(depth=15)
    )

    eval_after = info_after["score"].white().score(mate_score=10000)

    # -----------------------------
    # REAL DIFFERENCE (KEY FIX)
    # -----------------------------
    diff = eval_before - eval_after

    # -----------------------------
    # LABELING (REALISTIC THRESHOLDS)
    # -----------------------------
    if diff >= 200:
        label = "?? Blunder"
    elif diff >= 100:
        label = "?? Mistake"
    elif diff >= 40:
        label = "? Inaccuracy"
    else:
        label = "OK"

    # -----------------------------
    # OUTPUT
    # -----------------------------
    explanation = explain(diff, best_move, move)

    print(f"{move_number}. {move}")
    print(f"   Eval before : {eval_before}")
    print(f"   Eval after  : {eval_after}")
    print(f"   Loss        : {diff}")
    print(f"   Result      : {label}")
    print(f"   Best move   : {best_move}")
    print(f"   Explanation : {explanation}\n")

    node = next_node
    move_number += 1

engine.quit()

print("=== END OF REPORT ===")