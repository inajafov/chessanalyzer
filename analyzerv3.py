import argparse
import html
import io
import re
import sys
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from urllib import error, parse, request

import chess
import chess.engine
import chess.pgn
import chess.svg
from chess.svg import Arrow


DEFAULT_ENGINE_PATH = Path(r"C:\Users\ilkin\OneDrive\Desktop\stockfish")
DEFAULT_PGN_PATH = Path("game.pgn")
DEFAULT_DEPTH = 15
DEPTH_OPTIONS = [str(depth) for depth in range(10, 36)]
MULTIPV_COUNT = 5
LICHESS_GAME_URL = "https://lichess.org/game/export/{game_id}"
LICHESS_USER_GAMES_URL = "https://lichess.org/api/games/user/{username}"
DEFAULT_LICHESS_FETCH_LIMIT = 20
PERF_TYPES = [
    "any",
    "ultrabullet",
    "bullet",
    "blitz",
    "rapid",
    "classical",
    "correspondence",
]

MATE_SCORE = 10000
BEST_MOVE_DELTA = 0.05
EXCELLENT_DELTA = 0.20
GOOD_DELTA = 0.50
INACCURACY_DELTA = 1.00
MISTAKE_DELTA = 3.00
MISS_BEST_EVAL = 2.0
MISS_PLAYED_EVAL = 0.5
GREAT_KEEP_ADVANTAGE_GAP = 0.75
BRILLIANT_UNIQUENESS_GAP = 0.50
ACCURACY_BY_LABEL = {
    "Brilliant (!!)": 100.0,
    "Best Move": 100.0,
    "Great (!)": 98.0,
    "Excellent": 92.0,
    "Good": 84.0,
    "?! Inaccuracy": 70.0,
    "? Mistake": 45.0,
    "Miss (X)": 25.0,
    "?? Blunder": 0.0,
}
PIECE_NAMES = {
    chess.PAWN: "pawn",
    chess.KNIGHT: "knight",
    chess.BISHOP: "bishop",
    chess.ROOK: "rook",
    chess.QUEEN: "queen",
    chess.KING: "king",
}
PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 99,
}


@dataclass
class EvalView:
    cp: int | None
    mate: int | None


@dataclass
class MoveAnalysis:
    move_number: int
    mover: chess.Color
    played_move: chess.Move
    played_san: str
    best_move: chess.Move | None
    best_san: str | None
    played_eval: EvalView
    best_eval: EvalView
    loss: int
    delta: float
    label: str
    board_svg: str


def resolve_engine_path(engine_path):
    if engine_path.is_file():
        return engine_path

    if engine_path.is_dir():
        matches = sorted(engine_path.glob("stockfish*.exe"))
        if matches:
            return matches[0]
        raise FileNotFoundError(
            f"No Stockfish executable found in folder: {engine_path}"
        )

    raise FileNotFoundError(f"Stockfish path not found: {engine_path}")


def parse_args():
    parser = argparse.ArgumentParser(description="Analyze PGN moves with Stockfish.")
    parser.add_argument(
        "--pgn",
        type=Path,
        default=DEFAULT_PGN_PATH,
        help=f"Path to the PGN file (default: {DEFAULT_PGN_PATH})",
    )
    parser.add_argument(
        "--engine",
        type=Path,
        default=DEFAULT_ENGINE_PATH,
        help=f"Path to the Stockfish engine or folder (default: {DEFAULT_ENGINE_PATH})",
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help=f"Search depth (default: {DEFAULT_DEPTH})",
    )
    parser.add_argument(
        "--html",
        type=Path,
        default=None,
        help="Path to the HTML report (default: generated from player names and date)",
    )
    parser.add_argument(
        "--lichess-game",
        type=str,
        default=None,
        help="Lichess game ID or URL to download and analyze",
    )
    parser.add_argument(
        "--lichess-token",
        type=str,
        default=None,
        help="Optional Lichess API token for authenticated game export requests",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Open the Lichess game picker UI",
    )
    return parser.parse_args()


def eval_to_pawns(view):
    if view.cp is not None:
        return view.cp / 100.0
    if view.mate is not None:
        if view.mate > 0:
            return MATE_SCORE / 100.0
        if view.mate < 0:
            return -MATE_SCORE / 100.0
    return 0.0


def label_for_delta(delta):
    if delta <= BEST_MOVE_DELTA:
        return "Best Move"
    if delta <= EXCELLENT_DELTA:
        return "Excellent"
    if delta <= GOOD_DELTA:
        return "Good"
    if delta <= INACCURACY_DELTA:
        return "?! Inaccuracy"
    if delta <= MISTAKE_DELTA:
        return "? Mistake"
    return "?? Blunder"


def score_for_side(score, side_to_move):
    pov_score = score.pov(side_to_move)
    return EvalView(
        cp=pov_score.score(mate_score=MATE_SCORE),
        mate=pov_score.mate(),
    )


def format_eval(view):
    if view.mate is not None:
        if view.mate == 0:
            return "Mate"
        sign = "+" if view.mate > 0 else "-"
        return f"{sign}M{abs(view.mate)}"
    if view.cp is None:
        return "N/A"
    return f"{view.cp} cp"




def format_move_prefix(move_number, mover):
    return f"{move_number}." if mover == chess.WHITE else f"{move_number}..."


def side_name(color):
    return "White" if color == chess.WHITE else "Black"


def square_name(square):
    return chess.square_name(square)


def piece_name(piece_type):
    return PIECE_NAMES.get(piece_type, "piece")


def attacked_targets(board, attacker_square, attacker_color):
    targets = []
    for square in board.attacks(attacker_square):
        piece = board.piece_at(square)
        if piece and piece.color != attacker_color:
            targets.append((square, piece))
    return targets


def detect_square_targets(board, move, attacker_color):
    moved_piece = board.piece_at(move.to_square)
    if moved_piece is None or moved_piece.color != attacker_color:
        return []

    targets = []
    for square, piece in sorted(
        attacked_targets(board, move.to_square, attacker_color),
        key=lambda item: PIECE_VALUES[item[1].piece_type],
        reverse=True,
    ):
        if piece.piece_type >= chess.PAWN:
            targets.append(square)
    return targets[:2]


def slugify(value):
    cleaned = []
    for char in value.strip():
        if char.isalnum():
            cleaned.append(char.lower())
        else:
            cleaned.append("_")
    slug = "".join(cleaned).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "unknown"


def default_html_path(game):
    white = slugify(game.headers.get("White", "white"))
    black = slugify(game.headers.get("Black", "black"))
    raw_date = game.headers.get("Date", "unknown_date")
    date_part = slugify(raw_date.replace("?", "unknown").replace(".", "-"))
    return Path(f"{white}_vs_{black}_{date_part}.html")

def move_accuracy(label):
    return ACCURACY_BY_LABEL.get(label, 0.0)


def player_accuracies(analyses):
    grouped = {
        chess.WHITE: [],
        chess.BLACK: [],
    }
    for analysis in analyses:
        grouped[analysis.mover].append(move_accuracy(analysis.label))

    accuracies = {}
    for color, scores in grouped.items():
        accuracies[color] = round(sum(scores) / len(scores), 1) if scores else None
    return accuracies


def format_accuracy(value):
    if value is None:
        return "N/A"
    return f"{value:.1f}"


def extract_lichess_game_id(reference):
    value = reference.strip()
    match = re.search(r"(?<![A-Za-z0-9])([A-Za-z0-9]{8})(?![A-Za-z0-9])", value)
    if match:
        return match.group(1)
    raise ValueError(
        "Could not find a valid Lichess game ID. Use an 8-character game ID or a full Lichess game URL."
    )


def lichess_headers(token=None, accept="application/x-chess-pgn, text/plain;q=0.9, */*;q=0.1"):
    headers = {
        "Accept": accept,
        "User-Agent": "chessai-analyzerv3/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def lichess_request_text(url, token=None, accept="application/x-chess-pgn, text/plain;q=0.9, */*;q=0.1"):
    headers = lichess_headers(token=token, accept=accept)

    try:
        response = request.urlopen(request.Request(url, headers=headers), timeout=20)
        with response:
            return response.read().decode("utf-8")
    except error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace").strip()
        message = f"Lichess API request failed with HTTP {exc.code}."
        if details:
            message += f" Response: {details[:200]}"
        raise RuntimeError(message) from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach Lichess API: {exc.reason}") from exc


def fetch_lichess_game_pgn(reference, token=None):
    game_id = extract_lichess_game_id(reference)
    url = LICHESS_GAME_URL.format(game_id=game_id)
    pgn_text = lichess_request_text(url, token=token)

    if not pgn_text.strip():
        raise ValueError("Lichess returned an empty PGN.")

    return game_id, pgn_text


def render_html_report(analyses, output_path, source_pgn, game):
    accuracies = player_accuracies(analyses)
    white_name = game.headers.get("White", "White")
    black_name = game.headers.get("Black", "Black")
    cards = []
    for index, analysis in enumerate(analyses):
        move_prefix = format_move_prefix(analysis.move_number, analysis.mover)
        cards.append(
            f"""
            <section class="card" style="--card-index: {index};">
              <div class="board">{analysis.board_svg}</div>
              <div class="info">
                <h2>{html.escape(move_prefix)} {html.escape(analysis.played_san)}</h2>
                <p><strong>Result:</strong> {html.escape(analysis.label)}</p>
                <p><strong>Best move:</strong> {html.escape(str(analysis.best_san or analysis.best_move))}</p>
                <p><strong>Played move:</strong> {html.escape(analysis.played_san)}</p>
              </div>
            </section>
            """
        )

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Chess Analysis Report</title>
  <style>
    :root {{
      --bg: #f5efe2;
      --paper: #fffdf8;
      --ink: #1f1a17;
      --muted: #6f6256;
      --accent: #9b5b2e;
      --line: #dbcdbb;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      background:
        radial-gradient(circle at top left, #fff8e8 0, transparent 28%),
        linear-gradient(180deg, #f6f0e4 0%, #efe4d0 100%);
      color: var(--ink);
    }}
    .page {{
      max-width: 1200px;
      margin: 0 auto;
      padding: 32px 20px 56px;
    }}
    .hero {{
      background: rgba(255, 253, 248, 0.88);
      border: 1px solid var(--line);
      border-radius: 24px;
      padding: 28px;
      box-shadow: 0 18px 40px rgba(76, 53, 32, 0.08);
      margin-bottom: 24px;
      animation: fade-up 500ms ease-out both;
    }}
    h1, h2, h3 {{
      margin-top: 0;
      font-weight: 700;
      letter-spacing: 0.02em;
    }}
    h1 {{
      font-size: clamp(2rem, 4vw, 3.6rem);
      margin-bottom: 10px;
    }}
    .hero p {{
      margin: 6px 0;
      color: var(--muted);
      font-size: 1.02rem;
    }}
    .card {{
      display: grid;
      grid-template-columns: minmax(280px, 420px) 1fr;
      gap: 24px;
      align-items: start;
      background: rgba(255, 253, 248, 0.95);
      border: 1px solid var(--line);
      border-radius: 24px;
      padding: 22px;
      margin-bottom: 22px;
      box-shadow: 0 16px 34px rgba(76, 53, 32, 0.08);
      animation: fade-up 650ms ease-out both;
      animation-delay: calc(var(--card-index, 0) * 70ms);
      transition: transform 180ms ease, box-shadow 180ms ease, border-color 180ms ease;
    }}
    .card:hover {{
      transform: translateY(-4px);
      box-shadow: 0 22px 40px rgba(76, 53, 32, 0.12);
      border-color: #ccb392;
    }}
    .board {{
      background: #f3eadc;
      border-radius: 18px;
      padding: 14px;
      border: 1px solid #dfd0bc;
      overflow: auto;
      transition: transform 220ms ease, box-shadow 220ms ease;
    }}
    .card:hover .board {{
      transform: scale(1.01);
      box-shadow: 0 10px 24px rgba(76, 53, 32, 0.1);
    }}
    .board svg {{
      width: 100%;
      height: auto;
      display: block;
    }}
    .info p {{
      margin: 0 0 10px;
      line-height: 1.45;
    }}
    @keyframes fade-up {{
      from {{
        opacity: 0;
        transform: translateY(18px);
      }}
      to {{
        opacity: 1;
        transform: translateY(0);
      }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      .hero,
      .card,
      .board {{
        animation: none;
        transition: none;
      }}
    }}
    @media (max-width: 900px) {{
      .card {{
        grid-template-columns: 1fr;
      }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <section class="hero">
      <h1>Chess Analysis Report</h1>
      <p><strong>Source:</strong> {html.escape(str(source_pgn))}</p>
      <p><strong>Moves analyzed:</strong> {len(analyses)}</p>
      <p><strong>Accuracy:</strong> {html.escape(white_name)} {format_accuracy(accuracies[chess.WHITE])} | {html.escape(black_name)} {format_accuracy(accuracies[chess.BLACK])}</p>
      <p>Each card shows the board after the move was played, together with the move label and engine comparison.</p>
    </section>
    {''.join(cards)}
  </main>
</body>
</html>
"""
    output_path.write_text(document, encoding="utf-8")


def safe_san(board, move):
    if move is None:
        return None
    try:
        return board.san(move)
    except ValueError:
        return str(move)


def engine_lines(board, engine, depth, multipv=MULTIPV_COUNT):
    infos = engine.analyse(board, chess.engine.Limit(depth=depth), multipv=multipv)
    if isinstance(infos, dict):
        return [infos]
    return infos


def unique_candidate_moves(candidates):
    seen = set()
    unique = []
    for candidate in candidates:
        move = candidate["move"]
        if move is None or move in seen:
            continue
        unique.append(candidate)
        seen.add(move)
    return unique


def obvious_move(board, move):
    return (
        board.is_capture(move)
        or board.gives_check(move)
        or board.is_castling(move)
        or move.promotion is not None
    )


def sacrifice_like(board, move, mover):
    moved_piece = board.piece_at(move.to_square)
    if moved_piece is None or moved_piece.color != mover or moved_piece.piece_type == chess.KING:
        return False

    enemy_attackers = board.attackers(not mover, move.to_square)
    if not enemy_attackers:
        return False

    friendly_defenders = board.attackers(mover, move.to_square)
    moved_value = PIECE_VALUES[moved_piece.piece_type]
    cheapest_enemy = min(
        PIECE_VALUES[board.piece_at(square).piece_type]
        for square in enemy_attackers
        if board.piece_at(square) is not None
    )
    cheapest_friendly = min(
        (
            PIECE_VALUES[board.piece_at(square).piece_type]
            for square in friendly_defenders
            if board.piece_at(square) is not None
        ),
        default=999,
    )
    return cheapest_enemy <= moved_value and cheapest_enemy < cheapest_friendly


def classify_move(
    board_before,
    board_after,
    move,
    mover,
    best_eval,
    played_eval,
    candidate_moves,
):
    best_pawns = eval_to_pawns(best_eval)
    played_pawns = eval_to_pawns(played_eval)
    delta = max(0.0, best_pawns - played_pawns)
    base_label = label_for_delta(delta)

    played_rank = next(
        (
            index
            for index, candidate in enumerate(candidate_moves)
            if candidate["move"] == move
        ),
        None,
    )
    second_best_eval = (
        eval_to_pawns(candidate_moves[1]["eval"])
        if len(candidate_moves) > 1
        else best_pawns - GREAT_KEEP_ADVANTAGE_GAP
    )
    uniqueness_gap = best_pawns - second_best_eval
    played_piece = board_before.piece_at(move.from_square)
    hard_to_find = (
        not obvious_move(board_before, move)
        and played_piece is not None
        and played_piece.piece_type != chess.PAWN
    )

    is_brilliant = (
        played_rank == 0
        and delta <= BEST_MOVE_DELTA
        and hard_to_find
        and sacrifice_like(board_after, move, mover)
        and played_pawns >= best_pawns - BEST_MOVE_DELTA
        and uniqueness_gap >= BRILLIANT_UNIQUENESS_GAP
    )
    if is_brilliant:
        return "Brilliant (!!)", delta

    is_great = (
        played_rank is not None
        and played_rank < min(3, len(candidate_moves))
        and delta <= EXCELLENT_DELTA
        and best_pawns >= 1.0
        and uniqueness_gap >= GREAT_KEEP_ADVANTAGE_GAP
        and hard_to_find
    )
    if is_great:
        return "Great (!)", delta

    is_miss = best_pawns >= MISS_BEST_EVAL and played_pawns <= MISS_PLAYED_EVAL
    if is_miss:
        return "Miss (X)", delta

    return base_label, delta


def analyze_move(board, move, engine, depth):
    mover = board.turn
    move_number = board.fullmove_number
    played_san = board.san(move)
    board_before = board.copy(stack=False)
    candidate_infos = engine_lines(board, engine, depth)
    candidates = []
    for info in candidate_infos:
        candidate_move = info.get("pv", [None])[0]
        candidates.append(
            {
                "move": candidate_move,
                "san": safe_san(board, candidate_move),
                "eval": score_for_side(info["score"], mover),
            }
        )
    candidates = unique_candidate_moves(candidates)
    if not candidates:
        candidates = [
            {
                "move": None,
                "san": None,
                "eval": score_for_side(candidate_infos[0]["score"], mover),
            }
        ]
    best_candidate = candidates[0]
    best_move = best_candidate["move"]
    best_san = best_candidate["san"]
    best_eval = best_candidate["eval"]

    board.push(move)
    info_after = engine.analyse(board, chess.engine.Limit(depth=depth))
    played_eval = score_for_side(info_after["score"], mover)
    best_cp = best_eval.cp if best_eval.cp is not None else 0
    played_cp = played_eval.cp if played_eval.cp is not None else 0
    loss = best_cp - played_cp
    label, delta = classify_move(
        board_before=board_before,
        board_after=board,
        move=move,
        mover=mover,
        best_eval=best_eval,
        played_eval=played_eval,
        candidate_moves=candidates,
    )
    arrow_targets = detect_square_targets(board, move, mover)
    arrows = [Arrow(move.from_square, move.to_square, color="#2f6fedcc")]
    arrows.extend(
        Arrow(move.to_square, target, color="#c46a2dcc")
        for target in arrow_targets
    )
    board_svg = chess.svg.board(
        board=board,
        size=420,
        lastmove=move,
        check=board.king(board.turn) if board.is_check() else None,
        arrows=arrows,
    )
    board.pop()

    return MoveAnalysis(
        move_number=move_number,
        mover=mover,
        played_move=move,
        played_san=played_san,
        best_move=best_move,
        best_san=best_san,
        played_eval=played_eval,
        best_eval=best_eval,
        loss=loss,
        delta=delta,
        label=label,
        board_svg=board_svg,
    )


def analyze_game(game, engine, depth):
    board = game.board()
    analyses = []
    node = game

    while node.variations:
        next_node = node.variation(0)
        analysis = analyze_move(board, next_node.move, engine, depth)
        analyses.append(analysis)
        board.push(next_node.move)
        node = next_node

    return analyses


def format_analysis(analysis):
    move_prefix = format_move_prefix(analysis.move_number, analysis.mover)
    lines = [
        f"{move_prefix} {analysis.played_san}",
        f"   Result      : {analysis.label}",
        f"   Best move   : {analysis.best_san or analysis.best_move}",
        f"   Played move : {analysis.played_san}",
    ]
    return "\n".join(lines)


def load_first_game(pgn_path):
    if not pgn_path.exists():
        raise FileNotFoundError(f"PGN file not found: {pgn_path.resolve()}")

    with pgn_path.open(encoding="utf-8") as pgn_file:
        game = chess.pgn.read_game(pgn_file)

    if game is None:
        raise ValueError(f"No game found in {pgn_path.resolve()}")

    return game


def load_game_from_pgn_text(pgn_text, source_name):
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        raise ValueError(f"No game found in {source_name}")
    return game


def export_pgn(game):
    exporter = chess.pgn.StringExporter(headers=True, variations=False, comments=True)
    return game.accept(exporter)


def fetch_lichess_user_games(
    username,
    opponent=None,
    perf_type="any",
    max_games=DEFAULT_LICHESS_FETCH_LIMIT,
    token=None,
):
    username = username.strip()
    if not username:
        raise ValueError("Lichess username is required.")

    params = {"max": str(max_games)}
    if opponent:
        params["vs"] = opponent.strip()
    if perf_type and perf_type != "any":
        params["perfType"] = perf_type

    encoded_username = parse.quote(username, safe="")
    query = parse.urlencode(params)
    url = f"{LICHESS_USER_GAMES_URL.format(username=encoded_username)}?{query}"
    pgn_blob = lichess_request_text(url, token=token)
    if not pgn_blob.strip():
        return []

    games = []
    stream = io.StringIO(pgn_blob)
    while True:
        game = chess.pgn.read_game(stream)
        if game is None:
            break
        games.append(
            {
                "game": game,
                "pgn_text": export_pgn(game),
                "source_label": game.headers.get("Site", "Lichess game"),
            }
        )
    return games


def lichess_game_row(game, username):
    headers = game.headers
    white = headers.get("White", "White")
    black = headers.get("Black", "Black")
    username_lower = username.strip().lower()
    if white.lower() == username_lower:
        opponent = black
    elif black.lower() == username_lower:
        opponent = white
    else:
        opponent = f"{white} vs {black}"

    return (
        headers.get("UTCDate") or headers.get("Date") or "?",
        opponent,
        headers.get("Event", headers.get("Variant", "?")),
        headers.get("Result", "*"),
    )


class LichessGamePicker:
    def __init__(self, initial_token=None, initial_depth=DEFAULT_DEPTH):
        self.result = None
        self.games = []
        self.root = tk.Tk()
        self.root.title("Lichess Game Picker")
        self.root.geometry("980x640")
        self.root.minsize(900, 560)

        self.username_var = tk.StringVar()
        self.opponent_var = tk.StringVar()
        self.perf_var = tk.StringVar(value="any")
        self.max_games_var = tk.StringVar(value=str(DEFAULT_LICHESS_FETCH_LIMIT))
        self.token_var = tk.StringVar(value=initial_token or "")
        normalized_depth = str(initial_depth)
        if normalized_depth not in DEPTH_OPTIONS:
            normalized_depth = str(DEFAULT_DEPTH)
        self.depth_var = tk.StringVar(value=normalized_depth)
        self.status_var = tk.StringVar(
            value="Enter your Lichess filters, fetch games, then choose one to analyze."
        )

        container = ttk.Frame(self.root, padding=16)
        container.pack(fill="both", expand=True)
        container.columnconfigure(1, weight=1)
        container.rowconfigure(5, weight=1)

        ttk.Label(container, text="Lichess Username").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        username_entry = ttk.Entry(container, textvariable=self.username_var)
        username_entry.grid(row=0, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Opponent (Optional)").grid(row=0, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.opponent_var).grid(row=0, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Time Control").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.perf_var,
            values=PERF_TYPES,
            state="readonly",
        ).grid(row=1, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Games To Show").grid(row=1, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.max_games_var).grid(row=1, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Access Token (Optional)").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.token_var, show="*").grid(row=2, column=1, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Button(container, text="Fetch Games", command=self.fetch_games).grid(row=2, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Stockfish Depth").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.depth_var,
            values=DEPTH_OPTIONS,
            state="readonly",
        ).grid(row=3, column=1, sticky="ew", pady=(0, 8))

        note = (
            "Public games usually do not need a token. If Lichess replies with 401 or 403, "
            "paste a personal API token here and fetch again. Set Stockfish depth before analyzing."
        )
        ttk.Label(container, text=note, foreground="#6f6256", wraplength=900).grid(
            row=4, column=0, columnspan=4, sticky="ew", pady=(0, 10)
        )

        table_frame = ttk.Frame(container)
        table_frame.grid(row=5, column=0, columnspan=4, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            table_frame,
            columns=("date", "opponent", "event", "result"),
            show="headings",
            selectmode="browse",
        )
        self.tree.heading("date", text="Date")
        self.tree.heading("opponent", text="Opponent")
        self.tree.heading("event", text="Event")
        self.tree.heading("result", text="Result")
        self.tree.column("date", width=110, anchor="w")
        self.tree.column("opponent", width=180, anchor="w")
        self.tree.column("event", width=470, anchor="w")
        self.tree.column("result", width=80, anchor="center")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda _event: self.analyze_selected())

        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)

        footer = ttk.Frame(container)
        footer.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(12, 0))
        footer.columnconfigure(0, weight=1)

        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        ttk.Button(footer, text="Cancel", command=self.cancel).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(footer, text="Analyze Selected Game", command=self.analyze_selected).grid(row=0, column=2, padx=(8, 0))

        username_entry.focus_set()
        self.root.bind("<Return>", self.handle_return)

    def handle_return(self, _event):
        if self.tree.selection():
            self.analyze_selected()
        else:
            self.fetch_games()

    def fetch_games(self):
        username = self.username_var.get().strip()
        if not username:
            messagebox.showerror("Missing Username", "Enter a Lichess username first.")
            return

        try:
            max_games = int(self.max_games_var.get())
        except ValueError:
            messagebox.showerror("Invalid Number", "Games to show must be a whole number.")
            return

        if max_games < 1 or max_games > 100:
            messagebox.showerror("Invalid Number", "Games to show must be between 1 and 100.")
            return

        self.status_var.set("Fetching games from Lichess...")
        self.root.update_idletasks()

        try:
            self.games = fetch_lichess_user_games(
                username=username,
                opponent=self.opponent_var.get().strip() or None,
                perf_type=self.perf_var.get(),
                max_games=max_games,
                token=self.token_var.get().strip() or None,
            )
        except Exception as exc:
            message = str(exc)
            if "HTTP 401" in message or "HTTP 403" in message:
                message += (
                    "\n\nThis request may need a Lichess API token. Paste it into the "
                    "'Access Token' field and try again."
                )
            messagebox.showerror("Lichess Request Failed", message)
            self.status_var.set("Fetch failed.")
            return

        for item_id in self.tree.get_children():
            self.tree.delete(item_id)

        if not self.games:
            messagebox.showinfo("No Games Found", "No matching games were returned by Lichess.")
            self.status_var.set("No games matched the current filters.")
            return

        for index, game_info in enumerate(self.games):
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=lichess_game_row(game_info["game"], username),
            )

        first_item = self.tree.get_children()
        if first_item:
            self.tree.selection_set(first_item[0])
            self.tree.focus(first_item[0])

        self.status_var.set(f"Loaded {len(self.games)} games. Select one to analyze.")

    def analyze_selected(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showwarning("No Game Selected", "Choose a game from the list first.")
            return

        try:
            depth = int(self.depth_var.get())
        except ValueError:
            messagebox.showerror("Invalid Depth", "Stockfish depth must be a whole number.")
            return

        if depth < 10 or depth > 35:
            messagebox.showerror("Invalid Depth", "Stockfish depth must be between 10 and 35.")
            return

        game_info = self.games[int(selection[0])]
        self.result = {
            "depth": depth,
            "source_label": game_info["source_label"],
            "game": load_game_from_pgn_text(game_info["pgn_text"], game_info["source_label"]),
        }
        self.root.destroy()

    def cancel(self):
        self.result = None
        self.root.destroy()

    def run(self):
        self.root.mainloop()
        return self.result


def choose_lichess_game_ui(initial_token=None, initial_depth=DEFAULT_DEPTH):
    try:
        return LichessGamePicker(
            initial_token=initial_token,
            initial_depth=initial_depth,
        ).run()
    except tk.TclError as exc:
        raise RuntimeError(f"Could not start the UI: {exc}") from exc


def main():
    args = parse_args()
    engine_path = resolve_engine_path(args.engine)
    use_ui = args.ui or (len(sys.argv) == 1 and args.lichess_game is None)
    analysis_depth = args.depth

    if use_ui:
        selection = choose_lichess_game_ui(
            initial_token=args.lichess_token,
            initial_depth=args.depth,
        )
        if selection is None:
            print("No game selected.")
            return
        analysis_depth = selection["depth"]
        source_label = selection["source_label"]
        game = selection["game"]
    elif args.lichess_game:
        game_id, pgn_text = fetch_lichess_game_pgn(args.lichess_game, args.lichess_token)
        source_label = f"Lichess game {game_id}"
        game = load_game_from_pgn_text(pgn_text, source_label)
    else:
        source_label = str(args.pgn)
        game = load_first_game(args.pgn)
    html_path = args.html or default_html_path(game)
    white_name = game.headers.get("White", "White")
    black_name = game.headers.get("Black", "Black")

    print("\n=== CHESS ANALYSIS REPORT ===\n")
    print(f"Source      : {source_label}")
    print(f"Depth       : {analysis_depth}")

    with chess.engine.SimpleEngine.popen_uci(str(engine_path)) as engine:
        analyses = analyze_game(game, engine, analysis_depth)
        accuracies = player_accuracies(analyses)
        print(
            "Accuracy    : "
            f"{white_name} {format_accuracy(accuracies[chess.WHITE])} | "
            f"{black_name} {format_accuracy(accuracies[chess.BLACK])}"
        )
        print()
        for analysis in analyses:
            print(format_analysis(analysis))
            print()

    render_html_report(analyses, html_path, source_label, game)
    print(f"HTML report saved to: {html_path.resolve()}")

    print("=== END OF REPORT ===")


if __name__ == "__main__":
    main()
