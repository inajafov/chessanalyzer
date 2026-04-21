import chess
import chess.engine

engine = chess.engine.SimpleEngine.popen_uci(
    r"C:\Users\ilkin\OneDrive\Desktop\chessai\stockfish-windows-x86-64-avx2.exe"
)

board = chess.Board()

# evaluation BEFORE move
info_before = engine.analyse(board, chess.engine.Limit(time=0.1))
eval_before = info_before["score"].white().score(mate_score=10000)

# make a move
board.push_san("e4")

# evaluation AFTER move
info_after = engine.analyse(board, chess.engine.Limit(time=0.1))
eval_after = info_after["score"].white().score(mate_score=10000)

print("Before:", eval_before)
print("After:", eval_after)

# simple blunder logic
if eval_after - eval_before < -100:
    print("Blunder")
elif eval_after - eval_before < -50:
    print("Mistake")
else:
    print("Fine-ish move")

engine.quit()