import argparse
import html
import io
import json
import os
import re
import sys
import tkinter as tk
from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
DEFAULT_ANALYSIS_DIR = Path(r"C:\Users\ilkin\OneDrive\Desktop\chessai\analysis")
MIN_DEPTH = 10
MAX_DEPTH = 30
DEFAULT_DEPTH = 15
DEPTH_OPTIONS = [str(depth) for depth in range(MIN_DEPTH, MAX_DEPTH + 1)]
MULTIPV_COUNT = 5
PLATFORM_OPTIONS = ["lichess", "chess.com"]
LICHESS_GAME_URL = "https://lichess.org/game/export/{game_id}"
LICHESS_USER_GAMES_URL = "https://lichess.org/api/games/user/{username}"
DEFAULT_LICHESS_FETCH_LIMIT = 20
DEFAULT_CHESS_COM_FETCH_LIMIT = 20
CHESS_COM_ARCHIVES_URL = "https://api.chess.com/pub/player/{username}/games/archives"
GITHUB_MODELS_URL = "https://models.github.ai/inference/chat/completions"
DEFAULT_GITHUB_MODEL = "openai/gpt-4.1-mini"
GITHUB_MODEL_OPTIONS = ["openai/gpt-4.1-mini"]
COACHABLE_LABELS = {"? Mistake", "?? Blunder"}
CHESS_COM_TIME_CLASSES = [
    "any",
    "bullet",
    "blitz",
    "rapid",
    "daily",
]
HOUR_OPTIONS = ["Any"] + [f"{hour:02d}:00" for hour in range(24)]
PERF_TYPES = [
    "any",
    "ultrabullet",
    "bullet",
    "blitz",
    "rapid",
    "classical",
    "correspondence",
]
PGN_CLOCK_PATTERN = re.compile(r"\[%clk\s+([^\]]+)\]")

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
    move_clock: str | None
    board_before_fen: str
    coach_explanation: str | None
    opponent_best_reply: str | None
    played_branch_follow_up: str | None
    best_move_follow_up: str | None
    best_branch_follow_up: str | None
    coach_board_svg: str | None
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
        "--platform",
        type=str,
        choices=PLATFORM_OPTIONS,
        default="lichess",
        help="Initial platform for the game picker UI",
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
        "--github-token",
        type=str,
        default=os.getenv("GITHUB_MODELS_TOKEN") or os.getenv("GITHUB_TOKEN"),
        help="Optional GitHub token with models:read permission for AI coaching",
    )
    parser.add_argument(
        "--github-model",
        type=str,
        default=DEFAULT_GITHUB_MODEL,
        help=f"GitHub Models model for AI coaching (default: {DEFAULT_GITHUB_MODEL})",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="Open the platform game picker UI",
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
    return DEFAULT_ANALYSIS_DIR / f"{white}_vs_{black}_{date_part}.html"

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


def validate_depth(depth):
    if depth < MIN_DEPTH or depth > MAX_DEPTH:
        raise ValueError(
            f"Stockfish depth must be between {MIN_DEPTH} and {MAX_DEPTH}."
        )
    return depth


def platform_label(platform):
    return "Chess.com" if platform == "chess.com" else "Lichess"


def extract_pgn_tag_value(comment_text, pattern):
    if not comment_text:
        return None
    match = pattern.search(comment_text)
    if not match:
        return None
    return match.group(1).strip()


def game_winner_details(game):
    result = game.headers.get("Result", "*")
    white = game.headers.get("White", "White")
    black = game.headers.get("Black", "Black")
    if result == "1-0":
        return white, "White"
    if result == "0-1":
        return black, "Black"
    if result == "1/2-1/2":
        return "Draw", "Draw"
    return "Unknown", "Unknown"


def final_board(game):
    board = game.board()
    node = game
    while node.variations:
        node = node.variation(0)
        board.push(node.move)
    return board


def game_finish_reason(game):
    board = final_board(game)
    termination = (game.headers.get("Termination") or "").strip()
    if termination:
        lowered = termination.lower()
        if "mate" in lowered:
            return "Checkmate"
        if "stalemate" in lowered:
            return "Stalemate"
        if "resign" in lowered:
            return "Resignation"
        if "timeout" in lowered or "time forfeit" in lowered:
            return "Time forfeit"
        if "abandon" in lowered:
            return "Abandonment"
        if "draw" in lowered:
            return "Draw"
        if lowered == "normal":
            if board.is_checkmate():
                return "Checkmate"
            if board.is_stalemate():
                return "Stalemate"
            if board.is_insufficient_material():
                return "Draw by insufficient material"
            if board.is_seventyfive_moves():
                return "Draw by 75-move rule"
            if board.is_fivefold_repetition():
                return "Draw by repetition"
            result = game.headers.get("Result", "*")
            if result in {"1-0", "0-1"}:
                return "Win by resignation or timeout"
            if result == "1/2-1/2":
                return "Draw"
            return "Normal end"
        return termination

    result = game.headers.get("Result", "*")
    if board.is_checkmate():
        return "Checkmate"
    if board.is_stalemate():
        return "Stalemate"
    if board.is_insufficient_material():
        return "Draw by insufficient material"
    if result == "1/2-1/2":
        return "Draw"
    if result in {"1-0", "0-1"}:
        return "Decisive result"
    return "Unknown"


def format_seconds_hms(total_seconds):
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def format_time_control_display(time_control):
    value = (time_control or "").strip()
    if not value or value == "-":
        return "Unlimited"
    if value == "?":
        return "Unknown"
    if "/" in value:
        return value
    if "+" in value:
        base_part, increment_part = value.split("+", 1)
        try:
            base_seconds = int(base_part)
            increment_seconds = int(increment_part)
        except ValueError:
            return value
        return (
            f"{format_seconds_hms(base_seconds)} + {increment_seconds}s increment"
        )
    try:
        return format_seconds_hms(int(value))
    except ValueError:
        return value


def format_selected_date(value):
    return value or "Select date"


def build_datetime_from_picker(date_value, hour_value, field_name, is_end=False):
    selected_date = date_value.strip()
    selected_hour = hour_value.strip()
    if not selected_date:
        if selected_hour and selected_hour != "Any":
            raise ValueError(f"Choose a {field_name} date before choosing an hour.")
        return None

    parsed = datetime.strptime(selected_date, "%Y-%m-%d")
    if not selected_hour or selected_hour == "Any":
        if is_end:
            parsed = parsed.replace(hour=23, minute=59, second=59)
        else:
            parsed = parsed.replace(hour=0, minute=0, second=0)
        return parsed.replace(tzinfo=timezone.utc)

    hour = int(selected_hour.split(":")[0])
    if is_end:
        parsed = parsed.replace(hour=hour, minute=59, second=59)
    else:
        parsed = parsed.replace(hour=hour, minute=0, second=0)
    return parsed.replace(tzinfo=timezone.utc)


def parse_pgn_game_datetime(game):
    headers = game.headers
    utc_date = headers.get("UTCDate")
    utc_time = headers.get("UTCTime")
    if utc_date and utc_time and "?" not in utc_date and "?" not in utc_time:
        for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M"):
            try:
                return datetime.strptime(
                    f"{utc_date} {utc_time}",
                    fmt,
                ).replace(tzinfo=timezone.utc)
            except ValueError:
                continue

    game_date = headers.get("Date")
    if game_date and "?" not in game_date:
        try:
            return datetime.strptime(game_date, "%Y.%m.%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return None
    return None


def game_in_datetime_range(game, start_dt=None, end_dt=None):
    game_dt = parse_pgn_game_datetime(game)
    if game_dt is None:
        return start_dt is None and end_dt is None
    if start_dt is not None and game_dt < start_dt:
        return False
    if end_dt is not None and game_dt > end_dt:
        return False
    return True


def archive_overlaps_datetime_range(archive_url, start_dt=None, end_dt=None):
    if start_dt is None and end_dt is None:
        return True

    match = re.search(r"/games/(\d{4})/(\d{2})$", archive_url)
    if not match:
        return True

    year = int(match.group(1))
    month = int(match.group(2))
    archive_start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        archive_end = datetime(year + 1, 1, 1, tzinfo=timezone.utc) - timedelta(seconds=1)
    else:
        archive_end = datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(seconds=1)

    if start_dt is not None and archive_end < start_dt:
        return False
    if end_dt is not None and archive_start > end_dt:
        return False
    return True


def extract_lichess_game_id(reference):
    value = reference.strip()
    match = re.search(r"(?<![A-Za-z0-9])([A-Za-z0-9]{8})(?![A-Za-z0-9])", value)
    if match:
        return match.group(1)
    raise ValueError(
        "Could not find a valid Lichess game ID. Use an 8-character game ID or a full Lichess game URL."
    )


def http_request_text(url, headers, service_name):
    try:
        response = request.urlopen(request.Request(url, headers=headers), timeout=20)
        with response:
            return response.read().decode("utf-8")
    except error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace").strip()
        message = f"{service_name} request failed with HTTP {exc.code}."
        if details:
            message += f" Response: {details[:200]}"
        raise RuntimeError(message) from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach {service_name}: {exc.reason}") from exc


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
    return http_request_text(url, headers=headers, service_name="Lichess API")


def chess_com_headers():
    return {
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.1",
        "User-Agent": "chessai-analyzerv3/1.0 (desktop app; contact: local-user)",
    }


def chess_com_request_json(url):
    response_text = http_request_text(
        url,
        headers=chess_com_headers(),
        service_name="Chess.com API",
    )
    try:
        return json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Chess.com API returned invalid JSON.") from exc


def github_models_headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
    }


def github_models_request_json(token, payload):
    data = json.dumps(payload).encode("utf-8")
    try:
        response = request.urlopen(
            request.Request(
                GITHUB_MODELS_URL,
                data=data,
                headers=github_models_headers(token),
                method="POST",
            ),
            timeout=60,
        )
        with response:
            return json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace").strip()
        message = f"GitHub Models request failed with HTTP {exc.code}."
        if details:
            message += f" Response: {details[:400]}"
        raise RuntimeError(message) from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach GitHub Models API: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("GitHub Models API returned invalid JSON.") from exc


def extract_github_models_output_text(payload):
    choices = payload.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    return ""


def coachable_analyses(analyses):
    return [
        analysis
        for analysis in analyses
        if analysis.label in COACHABLE_LABELS
    ]


def fallback_coach_explanation(analysis):
    better_move = analysis.best_san or str(analysis.best_move)
    return (
        f"This move made your position worse and gave your opponent stronger chances. "
        f"Stockfish liked {better_move} more because it kept things safer and more controlled. "
        f"Compare the red and green arrows to see the difference."
    )


def request_ai_coach_explanation(analysis, game, github_token, model):
    white_name = game.headers.get("White", "White")
    black_name = game.headers.get("Black", "Black")
    prompt = (
        "Explain this chess move to a 900 Elo player like a supportive coach. "
        "Use 2-4 short sentences, plain text only, no markdown. "
        "Prefer full piece names like pawn, knight, bishop, rook, queen, and king. "
        "If you mention a move, explain it in simple human words instead of sounding like an engine. "
        "Focus on why the played move was bad, what tactical or positional idea was missed, "
        "and what the better move or plan tried to do.\n\n"
        f"White: {white_name}\n"
        f"Black: {black_name}\n"
        f"Side to move: {side_name(analysis.mover)}\n"
        f"Position FEN before move: {analysis.board_before_fen}\n"
        f"Played move: {analysis.played_san}\n"
        f"Best move: {analysis.best_san or analysis.best_move}\n"
        f"Best move after your played move: {analysis.opponent_best_reply or 'N/A'}\n"
        f"Following move after that line: {analysis.played_branch_follow_up or 'N/A'}\n"
        f"Best move after best move: {analysis.best_move_follow_up or 'N/A'}\n"
        f"Following move after best-move line: {analysis.best_branch_follow_up or 'N/A'}\n"
        f"Label: {analysis.label}\n"
        f"Eval loss in centipawns: {analysis.loss}\n"
    )
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a kind chess coach for a 900 Elo player. "
                    "Use simple words, full piece names, and clear practical ideas. "
                    "Do not sound like an engine or advanced chess book."
                ),
            },
            {
                "role": "user",
                "content": prompt,
            },
        ],
        "max_tokens": 180,
        "temperature": 0.3,
    }
    response_payload = github_models_request_json(github_token, payload)
    explanation = extract_github_models_output_text(response_payload)
    if not explanation:
        raise RuntimeError("GitHub Models returned an empty coaching explanation.")
    return " ".join(explanation.split())


def add_ai_coach_explanations(analyses, game, github_token, model):
    targets = coachable_analyses(analyses)
    if not github_token or not targets:
        return 0, None

    added = 0
    errors = []
    for analysis in targets:
        try:
            explanation = request_ai_coach_explanation(
                analysis,
                game,
                github_token,
                model,
            )
            analysis.coach_explanation = explanation
            added += 1
        except Exception as exc:
            analysis.coach_explanation = fallback_coach_explanation(analysis)
            added += 1
            errors.append(str(exc))
    if errors:
        return added, f"Some moves used fallback coach text because GitHub Models failed: {errors[0]}"
    return added, None


def fetch_lichess_game_pgn(reference, token=None):
    game_id = extract_lichess_game_id(reference)
    url = f"{LICHESS_GAME_URL.format(game_id=game_id)}?clocks=true"
    pgn_text = lichess_request_text(url, token=token)

    if not pgn_text.strip():
        raise ValueError("Lichess returned an empty PGN.")

    return game_id, pgn_text


def render_html_report(
    analyses,
    output_path,
    source_pgn,
    game,
    analysis_depth=None,
    coach_status_message=None,
):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    accuracies = player_accuracies(analyses)
    white_name = game.headers.get("White", "White")
    black_name = game.headers.get("Black", "Black")
    winner_name, winner_color = game_winner_details(game)
    finish_reason = game_finish_reason(game)
    event_name = game.headers.get("Event", "Unknown event")
    game_date = game.headers.get("UTCDate") or game.headers.get("Date") or "Unknown date"
    start_time = game.headers.get("UTCTime") or "Unknown time"
    time_control = format_time_control_display(game.headers.get("TimeControl"))
    result_text = game.headers.get("Result", "*")
    depth_line = ""
    if analysis_depth is not None:
        depth_line = f"<p><strong>Engine depth:</strong> {analysis_depth}</p>"
    coach_count = sum(1 for analysis in analyses if analysis.coach_explanation)
    coach_line = ""
    if coach_count:
        coach_line = f"<p><strong>AI coach notes:</strong> {coach_count} mistake/blunder explanation(s) added.</p>"
    elif coach_status_message:
        coach_line = f"<p><strong>AI coach status:</strong> {html.escape(coach_status_message)}</p>"
    cards = []
    for index, analysis in enumerate(analyses):
        move_prefix = format_move_prefix(analysis.move_number, analysis.mover)
        move_clock = analysis.move_clock or "N/A"
        coach_block = ""
        if analysis.coach_explanation:
            best_move_html = html.escape(str(analysis.best_san or analysis.best_move))
            played_branch_line = analysis.opponent_best_reply or "N/A"
            if analysis.played_branch_follow_up:
                played_branch_line = (
                    f"{played_branch_line} -> {analysis.played_branch_follow_up}"
                )
            best_branch_line = analysis.best_move_follow_up or "N/A"
            if analysis.best_branch_follow_up:
                best_branch_line = (
                    f"{best_branch_line} -> {analysis.best_branch_follow_up}"
                )
            played_branch_html = html.escape(played_branch_line)
            best_branch_html = html.escape(best_branch_line)
            coach_block = (
                f'<div class="coach">'
                f'<p><strong>AI coach:</strong> {html.escape(analysis.coach_explanation)}</p>'
                f'<div class="coach-visual">'
                f'<div class="coach-board">{analysis.coach_board_svg or ""}</div>'
                f'<p class="coach-legend">'
                f'<span class="legend-played">Red arrow = your move</span> '
                f'<span class="legend-best">Green arrow = better move</span>'
                f"</p>"
                f"</div>"
                f'<div class="coach-replies">'
                f'<p><strong>Best move in this position:</strong> {best_move_html}</p>'
                f'<p><strong>Best move after your played move:</strong> {played_branch_html}</p>'
                f'<p><strong>Best move after best move:</strong> {best_branch_html}</p>'
                f"</div>"
                f"</div>"
            )
        cards.append(
            f"""
            <section class="card" style="--card-index: {index};">
              <div class="board">{analysis.board_svg}</div>
              <div class="info">
                <h2>{html.escape(move_prefix)} {html.escape(analysis.played_san)}</h2>
                <p><strong>Result:</strong> {html.escape(analysis.label)}</p>
                <p><strong>Best move:</strong> {html.escape(str(analysis.best_san or analysis.best_move))}</p>
                <p><strong>Played move:</strong> {html.escape(analysis.played_san)}</p>
                <p><strong>Clock after move:</strong> {html.escape(move_clock)}</p>
                {coach_block}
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
    .coach {{
      background: #f6efe1;
      border: 1px solid #dbcdbb;
      border-radius: 14px;
      padding: 12px 14px;
    }}
    .coach-visual {{
      margin-top: 12px;
    }}
    .coach-board {{
      background: #efe5d4;
      border: 1px solid #d7c5ab;
      border-radius: 14px;
      padding: 10px;
    }}
    .coach-board svg {{
      width: 100%;
      height: auto;
      display: block;
    }}
    .coach-legend {{
      margin: 10px 0 0;
      font-size: 0.95rem;
      color: var(--muted);
    }}
    .coach-replies {{
      margin-top: 12px;
      background: #fbf6ed;
      border: 1px solid #e2d3bc;
      border-radius: 12px;
      padding: 10px 12px;
    }}
    .coach-replies p {{
      margin: 0 0 8px;
      line-height: 1.4;
    }}
    .legend-played {{
      color: #b93b2f;
      font-weight: 700;
      margin-right: 12px;
    }}
    .legend-best {{
      color: #2f8f4e;
      font-weight: 700;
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
      <p><strong>Event:</strong> {html.escape(event_name)}</p>
      <p><strong>White:</strong> {html.escape(white_name)} | <strong>Black:</strong> {html.escape(black_name)}</p>
      <p><strong>Winner:</strong> {html.escape(winner_name)} ({html.escape(winner_color)})</p>
      <p><strong>Finish:</strong> {html.escape(finish_reason)} | <strong>Result:</strong> {html.escape(result_text)}</p>
      <p><strong>Game date/time:</strong> {html.escape(game_date)} {html.escape(start_time)} UTC</p>
      <p><strong>Time control:</strong> {html.escape(time_control)}</p>
      {depth_line}
      {coach_line}
      <p><strong>Moves analyzed:</strong> {len(analyses)}</p>
      <p><strong>Accuracy:</strong> {html.escape(white_name)} {format_accuracy(accuracies[chess.WHITE])} | {html.escape(black_name)} {format_accuracy(accuracies[chess.BLACK])}</p>
      <p>Each card shows the board after the move was played, together with the move label, engine comparison, recorded move clock, and optional AI coaching notes. For coached moves, red shows what you played and green shows the better move.</p>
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


def best_engine_move_summary(board, engine, depth):
    infos = engine_lines(board, engine, depth, multipv=1)
    if not infos:
        return None, None, None

    best_move = infos[0].get("pv", [None])[0]
    best_san = safe_san(board, best_move)
    if not best_san:
        return best_move, None, None

    best_eval = format_eval(score_for_side(infos[0]["score"], board.turn))
    return best_move, best_san, f"{best_san} ({best_eval})"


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


def analyze_move(board, move, engine, depth, node=None):
    mover = board.turn
    move_number = board.fullmove_number
    played_san = board.san(move)
    move_clock = extract_pgn_tag_value(getattr(node, "comment", ""), PGN_CLOCK_PATTERN)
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
    best_move_follow_up = None
    best_branch_follow_up = None
    if best_move is not None:
        best_move_board = board_before.copy(stack=False)
        best_move_board.push(best_move)
        follow_up_move, _follow_up_san, best_move_follow_up = best_engine_move_summary(
            best_move_board,
            engine,
            depth,
        )
        if follow_up_move is not None:
            best_move_board.push(follow_up_move)
            _next_move, _next_san, best_branch_follow_up = best_engine_move_summary(
                best_move_board,
                engine,
                depth,
            )

    board.push(move)
    info_after = engine.analyse(board, chess.engine.Limit(depth=depth))
    played_eval = score_for_side(info_after["score"], mover)
    played_branch_follow_up = None
    best_reply_move, _best_reply_san, opponent_best_reply = best_engine_move_summary(
        board,
        engine,
        depth,
    )
    if best_reply_move is not None:
        board.push(best_reply_move)
        _next_move, _next_san, played_branch_follow_up = best_engine_move_summary(
            board,
            engine,
            depth,
        )
        board.pop()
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
    coach_arrows = [Arrow(move.from_square, move.to_square, color="#c53b2dcc")]
    if best_move is not None and best_move != move:
        coach_arrows.append(
            Arrow(best_move.from_square, best_move.to_square, color="#2f8f4ecc")
        )
    coach_board_svg = chess.svg.board(
        board=board_before,
        size=420,
        arrows=coach_arrows,
    )
    arrows = [Arrow(move.from_square, move.to_square, color="#2f6fedcc")]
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
        move_clock=move_clock,
        board_before_fen=board_before.fen(),
        coach_explanation=None,
        opponent_best_reply=opponent_best_reply,
        played_branch_follow_up=played_branch_follow_up,
        best_move_follow_up=best_move_follow_up,
        best_branch_follow_up=best_branch_follow_up,
        coach_board_svg=coach_board_svg,
        board_svg=board_svg,
    )


def analyze_game(game, engine, depth):
    board = game.board()
    analyses = []
    node = game

    while node.variations:
        next_node = node.variation(0)
        analysis = analyze_move(board, next_node.move, engine, depth, node=next_node)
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
        f"   Clock       : {analysis.move_clock or 'N/A'}",
    ]
    if analysis.coach_explanation:
        lines.append(f"   AI coach    : {analysis.coach_explanation}")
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
    start_dt=None,
    end_dt=None,
):
    username = username.strip()
    if not username:
        raise ValueError("Lichess username is required.")

    params = {"max": str(max_games)}
    if opponent:
        params["vs"] = opponent.strip()
    if perf_type and perf_type != "any":
        params["perfType"] = perf_type
    params["clocks"] = "true"
    if start_dt is not None:
        params["since"] = str(int(start_dt.timestamp() * 1000))
    if end_dt is not None:
        params["until"] = str(int(end_dt.timestamp() * 1000))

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
        if not game_in_datetime_range(game, start_dt=start_dt, end_dt=end_dt):
            continue
        games.append(
            {
                "game": game,
                "pgn_text": export_pgn(game),
                "source_label": game.headers.get("Site", "Lichess game"),
            }
        )
    return games


def fetch_chess_com_user_games(
    username,
    opponent=None,
    time_class="any",
    max_games=DEFAULT_CHESS_COM_FETCH_LIMIT,
    start_dt=None,
    end_dt=None,
):
    username = username.strip()
    if not username:
        raise ValueError("Chess.com username is required.")

    archives_url = CHESS_COM_ARCHIVES_URL.format(
        username=parse.quote(username, safe="")
    )
    archives_payload = chess_com_request_json(archives_url)
    archives = archives_payload.get("archives") or []
    if not archives:
        return []

    username_lower = username.lower()
    opponent_lower = opponent.strip().lower() if opponent else None
    games = []

    for archive_url in reversed(archives):
        if not archive_overlaps_datetime_range(
            archive_url,
            start_dt=start_dt,
            end_dt=end_dt,
        ):
            continue
        month_payload = chess_com_request_json(archive_url)
        for game_data in reversed(month_payload.get("games") or []):
            if time_class != "any" and game_data.get("time_class") != time_class:
                continue

            white_name = game_data.get("white", {}).get("username", "")
            black_name = game_data.get("black", {}).get("username", "")
            participants = {white_name.lower(), black_name.lower()}

            if username_lower not in participants:
                continue
            if opponent_lower and opponent_lower not in participants:
                continue

            pgn_text = (game_data.get("pgn") or "").strip()
            if not pgn_text:
                continue
            game = load_game_from_pgn_text(pgn_text, game_data.get("url") or "Chess.com game")
            if not game_in_datetime_range(game, start_dt=start_dt, end_dt=end_dt):
                continue

            source_label = game_data.get("url") or f"Chess.com game: {white_name} vs {black_name}"
            games.append(
                {
                    "game": game,
                    "pgn_text": pgn_text,
                    "source_label": source_label,
                }
            )
            if len(games) >= max_games:
                return games

    return games


def game_row(game, username):
    headers = game.headers
    white = headers.get("White", "White")
    black = headers.get("Black", "Black")
    game_dt = parse_pgn_game_datetime(game)
    date_text = game_dt.strftime("%Y-%m-%d %H:%M UTC") if game_dt else (
        headers.get("UTCDate") or headers.get("Date") or "?"
    )
    username_lower = username.strip().lower()
    if white.lower() == username_lower:
        opponent = black
    elif black.lower() == username_lower:
        opponent = white
    else:
        opponent = f"{white} vs {black}"

    return (
        date_text,
        opponent,
        headers.get("Event", headers.get("Variant", "?")),
        headers.get("Result", "*"),
    )


class GamePicker:
    def __init__(
        self,
        initial_platform="lichess",
        initial_token=None,
        initial_github_token=None,
        initial_github_model=DEFAULT_GITHUB_MODEL,
        initial_depth=DEFAULT_DEPTH,
    ):
        self.result = None
        self.games = []
        self.root = tk.Tk()
        self.root.title("Chess Game Picker")
        self.root.geometry("980x640")
        self.root.minsize(900, 560)

        if initial_platform not in PLATFORM_OPTIONS:
            initial_platform = "lichess"
        self.platform_var = tk.StringVar(value=initial_platform)
        self.username_var = tk.StringVar()
        self.opponent_var = tk.StringVar()
        self.perf_var = tk.StringVar(value="any")
        self.max_games_var = tk.StringVar(value=str(DEFAULT_LICHESS_FETCH_LIMIT))
        self.token_var = tk.StringVar(value=initial_token or "")
        self.github_token_var = tk.StringVar(value=initial_github_token or "")
        self.github_model_var = tk.StringVar(value=initial_github_model or DEFAULT_GITHUB_MODEL)
        self.start_date_var = tk.StringVar()
        self.start_date_label_var = tk.StringVar(value=format_selected_date(""))
        self.start_hour_var = tk.StringVar(value="Any")
        self.end_date_var = tk.StringVar()
        self.end_date_label_var = tk.StringVar(value=format_selected_date(""))
        self.end_hour_var = tk.StringVar(value="Any")
        normalized_depth = str(initial_depth)
        if normalized_depth not in DEPTH_OPTIONS:
            normalized_depth = str(DEFAULT_DEPTH)
        self.depth_var = tk.StringVar(value=normalized_depth)
        self.note_var = tk.StringVar()
        self.status_var = tk.StringVar(
            value="Choose a platform, fetch games, then pick one to analyze."
        )

        container = ttk.Frame(self.root, padding=16)
        container.pack(fill="both", expand=True)
        container.columnconfigure(1, weight=1)
        container.rowconfigure(8, weight=1)

        ttk.Label(container, text="Platform").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.platform_var,
            values=PLATFORM_OPTIONS,
            state="readonly",
        ).grid(row=0, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Stockfish Depth").grid(row=0, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.depth_var,
            values=DEPTH_OPTIONS,
            state="readonly",
        ).grid(row=0, column=3, sticky="ew", pady=(0, 8))

        self.username_label = ttk.Label(container, text="Lichess Username")
        self.username_label.grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        username_entry = ttk.Entry(container, textvariable=self.username_var)
        username_entry.grid(row=1, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Opponent (Optional)").grid(row=1, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.opponent_var).grid(row=1, column=3, sticky="ew", pady=(0, 8))

        self.time_control_label = ttk.Label(container, text="Time Control")
        self.time_control_label.grid(row=2, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        self.time_control_combo = ttk.Combobox(
            container,
            textvariable=self.perf_var,
            values=PERF_TYPES,
            state="readonly",
        )
        self.time_control_combo.grid(row=2, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="Games To Show").grid(row=2, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.max_games_var).grid(row=2, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="From Date (UTC)").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Button(
            container,
            textvariable=self.start_date_label_var,
            command=lambda: self.open_date_picker("start"),
        ).grid(row=3, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="From Hour").grid(row=3, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.start_hour_var,
            values=HOUR_OPTIONS,
            state="readonly",
        ).grid(row=3, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="To Date (UTC)").grid(row=4, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Button(
            container,
            textvariable=self.end_date_label_var,
            command=lambda: self.open_date_picker("end"),
        ).grid(row=4, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="To Hour").grid(row=4, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.end_hour_var,
            values=HOUR_OPTIONS,
            state="readonly",
        ).grid(row=4, column=3, sticky="ew", pady=(0, 8))

        self.token_label = ttk.Label(container, text="Access Token (Optional)")
        self.token_label.grid(row=5, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        self.token_entry = ttk.Entry(container, textvariable=self.token_var, show="*")
        self.token_entry.grid(row=5, column=1, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Button(container, text="Fetch Games", command=self.fetch_games).grid(row=5, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(container, text="GitHub Token (Optional)").grid(row=6, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        ttk.Entry(container, textvariable=self.github_token_var, show="*").grid(row=6, column=1, sticky="ew", pady=(0, 8))
        ttk.Label(container, text="AI Coach Model").grid(row=6, column=2, sticky="w", padx=(16, 10), pady=(0, 8))
        ttk.Combobox(
            container,
            textvariable=self.github_model_var,
            values=GITHUB_MODEL_OPTIONS,
            state="readonly",
        ).grid(row=6, column=3, sticky="ew", pady=(0, 8))

        ttk.Label(
            container,
            textvariable=self.note_var,
            foreground="#6f6256",
            wraplength=900,
        ).grid(
            row=7, column=0, columnspan=4, sticky="ew", pady=(0, 10)
        )

        table_frame = ttk.Frame(container)
        table_frame.grid(row=8, column=0, columnspan=4, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            table_frame,
            columns=("date", "opponent", "event", "result"),
            show="headings",
            selectmode="browse",
        )
        self.tree.heading("date", text="Date/Time")
        self.tree.heading("opponent", text="Opponent")
        self.tree.heading("event", text="Event")
        self.tree.heading("result", text="Result")
        self.tree.column("date", width=165, anchor="w")
        self.tree.column("opponent", width=180, anchor="w")
        self.tree.column("event", width=415, anchor="w")
        self.tree.column("result", width=80, anchor="center")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda _event: self.analyze_selected())

        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)

        footer = ttk.Frame(container)
        footer.grid(row=9, column=0, columnspan=4, sticky="ew", pady=(12, 0))
        footer.columnconfigure(0, weight=1)

        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        ttk.Button(footer, text="Cancel", command=self.cancel).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(footer, text="Analyze Selected Game", command=self.analyze_selected).grid(row=0, column=2, padx=(8, 0))

        self.platform_var.trace_add("write", self.handle_platform_change)
        self.handle_platform_change()
        username_entry.focus_set()
        self.root.bind("<Return>", self.handle_return)

    def open_date_picker(self, target):
        current_value = (
            self.start_date_var.get() if target == "start" else self.end_date_var.get()
        )
        now = datetime.now(timezone.utc)
        if current_value:
            initial_date = datetime.strptime(current_value, "%Y-%m-%d")
        else:
            initial_date = now

        popup = tk.Toplevel(self.root)
        popup.title("Choose Date")
        popup.transient(self.root)
        popup.grab_set()
        popup.resizable(False, False)

        frame = ttk.Frame(popup, padding=14)
        frame.pack(fill="both", expand=True)

        year_var = tk.StringVar(value=str(initial_date.year))
        month_var = tk.StringVar(value=f"{initial_date.month:02d}")
        day_var = tk.StringVar(value=f"{initial_date.day:02d}")

        ttk.Label(frame, text="Year").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        year_values = [str(year) for year in range(2000, now.year + 2)]
        year_combo = ttk.Combobox(frame, textvariable=year_var, values=year_values, state="readonly", width=8)
        year_combo.grid(row=1, column=0, sticky="ew", padx=(0, 8))

        ttk.Label(frame, text="Month").grid(row=0, column=1, sticky="w", padx=(0, 8), pady=(0, 8))
        month_combo = ttk.Combobox(
            frame,
            textvariable=month_var,
            values=[f"{month:02d}" for month in range(1, 13)],
            state="readonly",
            width=6,
        )
        month_combo.grid(row=1, column=1, sticky="ew", padx=(0, 8))

        ttk.Label(frame, text="Day").grid(row=0, column=2, sticky="w", pady=(0, 8))
        day_combo = ttk.Combobox(frame, textvariable=day_var, state="readonly", width=6)
        day_combo.grid(row=1, column=2, sticky="ew")

        def refresh_days(_event=None):
            year = int(year_var.get())
            month = int(month_var.get())
            max_day = monthrange(year, month)[1]
            day_values = [f"{day:02d}" for day in range(1, max_day + 1)]
            day_combo.configure(values=day_values)
            if day_var.get() not in day_values:
                day_var.set(day_values[-1])

        year_combo.bind("<<ComboboxSelected>>", refresh_days)
        month_combo.bind("<<ComboboxSelected>>", refresh_days)
        refresh_days()

        actions = ttk.Frame(frame)
        actions.grid(row=2, column=0, columnspan=3, sticky="e", pady=(14, 0))

        def apply_date():
            selected = f"{year_var.get()}-{month_var.get()}-{day_var.get()}"
            if target == "start":
                self.start_date_var.set(selected)
                self.start_date_label_var.set(format_selected_date(selected))
            else:
                self.end_date_var.set(selected)
                self.end_date_label_var.set(format_selected_date(selected))
            popup.destroy()

        def clear_date():
            if target == "start":
                self.start_date_var.set("")
                self.start_date_label_var.set(format_selected_date(""))
                self.start_hour_var.set("Any")
            else:
                self.end_date_var.set("")
                self.end_date_label_var.set(format_selected_date(""))
                self.end_hour_var.set("Any")
            popup.destroy()

        ttk.Button(actions, text="Clear", command=clear_date).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(actions, text="Cancel", command=popup.destroy).grid(row=0, column=1, padx=(0, 8))
        ttk.Button(actions, text="Apply", command=apply_date).grid(row=0, column=2)

    def handle_platform_change(self, *_args):
        platform = self.platform_var.get()
        self.root.title(f"{platform_label(platform)} Game Picker")
        if platform == "chess.com":
            self.username_label.configure(text="Chess.com Username")
            self.time_control_label.configure(text="Time Class")
            self.token_label.configure(text="Access Token (Lichess Only)")
            self.time_control_combo.configure(values=CHESS_COM_TIME_CLASSES)
            if self.perf_var.get() not in CHESS_COM_TIME_CLASSES:
                self.perf_var.set("any")
            self.max_games_var.set(str(DEFAULT_CHESS_COM_FETCH_LIMIT))
            self.token_entry.configure(state="disabled")
            self.note_var.set(
                "Chess.com uses the public monthly archive API, so fetching can take a bit longer "
                "while recent archives are scanned. Pick From/To dates from the dropdown chooser "
                "and narrow by hour if you want. Add a GitHub token with models:read if you want "
                "coaching notes for mistakes and blunders. Stockfish depth options are 10 through 30."
            )
        else:
            self.username_label.configure(text="Lichess Username")
            self.time_control_label.configure(text="Time Control")
            self.token_label.configure(text="Access Token (Optional)")
            self.time_control_combo.configure(values=PERF_TYPES)
            if self.perf_var.get() not in PERF_TYPES:
                self.perf_var.set("any")
            self.max_games_var.set(str(DEFAULT_LICHESS_FETCH_LIMIT))
            self.token_entry.configure(state="normal")
            self.note_var.set(
                "Public Lichess games usually do not need a token. If Lichess replies with 401 "
                "or 403, paste a personal API token here and fetch again. Pick From/To dates from "
                "the dropdown chooser and narrow by hour if you want. Add a GitHub token with "
                "models:read if you want coaching notes for mistakes and blunders. Stockfish depth "
                "options are 10 through 30."
            )

    def handle_return(self, _event):
        if self.tree.selection():
            self.analyze_selected()
        else:
            self.fetch_games()

    def fetch_games(self):
        platform = self.platform_var.get()
        platform_name = platform_label(platform)
        username = self.username_var.get().strip()
        if not username:
            messagebox.showerror("Missing Username", f"Enter a {platform_name} username first.")
            return

        try:
            max_games = int(self.max_games_var.get())
        except ValueError:
            messagebox.showerror("Invalid Number", "Games to show must be a whole number.")
            return

        if max_games < 1 or max_games > 100:
            messagebox.showerror("Invalid Number", "Games to show must be between 1 and 100.")
            return

        try:
            start_dt = build_datetime_from_picker(
                self.start_date_var.get(),
                self.start_hour_var.get(),
                "From",
            )
            end_dt = build_datetime_from_picker(
                self.end_date_var.get(),
                self.end_hour_var.get(),
                "To",
                is_end=True,
            )
        except ValueError as exc:
            messagebox.showerror("Invalid Date/Time", str(exc))
            return

        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            messagebox.showerror("Invalid Date/Time", "'From' must be earlier than or equal to 'To'.")
            return

        self.status_var.set(f"Fetching games from {platform_name}...")
        self.root.update_idletasks()

        try:
            if platform == "chess.com":
                self.games = fetch_chess_com_user_games(
                    username=username,
                    opponent=self.opponent_var.get().strip() or None,
                    time_class=self.perf_var.get(),
                    max_games=max_games,
                    start_dt=start_dt,
                    end_dt=end_dt,
                )
            else:
                self.games = fetch_lichess_user_games(
                    username=username,
                    opponent=self.opponent_var.get().strip() or None,
                    perf_type=self.perf_var.get(),
                    max_games=max_games,
                    token=self.token_var.get().strip() or None,
                    start_dt=start_dt,
                    end_dt=end_dt,
                )
        except Exception as exc:
            message = str(exc)
            if platform == "lichess" and ("HTTP 401" in message or "HTTP 403" in message):
                message += (
                    "\n\nThis request may need a Lichess API token. Paste it into the "
                    "'Access Token' field and try again."
                )
            messagebox.showerror(f"{platform_name} Request Failed", message)
            self.status_var.set("Fetch failed.")
            return

        for item_id in self.tree.get_children():
            self.tree.delete(item_id)

        if not self.games:
            messagebox.showinfo("No Games Found", f"No matching games were returned by {platform_name}.")
            self.status_var.set("No games matched the current filters.")
            return

        for index, game_info in enumerate(self.games):
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=game_row(game_info["game"], username),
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
            depth = validate_depth(int(self.depth_var.get()))
        except ValueError:
            messagebox.showerror(
                "Invalid Depth",
                f"Stockfish depth must be a whole number between {MIN_DEPTH} and {MAX_DEPTH}.",
            )
            return

        game_info = self.games[int(selection[0])]
        self.result = {
            "platform": self.platform_var.get(),
            "depth": depth,
            "github_token": self.github_token_var.get().strip() or None,
            "github_model": self.github_model_var.get().strip() or DEFAULT_GITHUB_MODEL,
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


def choose_game_ui(
    initial_platform="lichess",
    initial_token=None,
    initial_github_token=None,
    initial_github_model=DEFAULT_GITHUB_MODEL,
    initial_depth=DEFAULT_DEPTH,
):
    try:
        return GamePicker(
            initial_platform=initial_platform,
            initial_token=initial_token,
            initial_github_token=initial_github_token,
            initial_github_model=initial_github_model,
            initial_depth=initial_depth,
        ).run()
    except tk.TclError as exc:
        raise RuntimeError(f"Could not start the UI: {exc}") from exc


def main():
    args = parse_args()
    try:
        validate_depth(args.depth)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    engine_path = resolve_engine_path(args.engine)
    github_token = args.github_token
    github_model = args.github_model
    use_ui = args.ui or (
        args.lichess_game is None
        and args.platform != "lichess"
        and args.pgn == DEFAULT_PGN_PATH
    ) or (len(sys.argv) == 1 and args.lichess_game is None)
    analysis_depth = args.depth

    if use_ui:
        selection = choose_game_ui(
            initial_platform=args.platform,
            initial_token=args.lichess_token,
            initial_github_token=args.github_token,
            initial_github_model=args.github_model,
            initial_depth=args.depth,
        )
        if selection is None:
            print("No game selected.")
            return
        analysis_depth = selection["depth"]
        github_token = selection.get("github_token") or github_token
        github_model = selection.get("github_model") or github_model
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
    winner_name, winner_color = game_winner_details(game)
    finish_reason = game_finish_reason(game)
    result_text = game.headers.get("Result", "*")

    print("\n=== CHESS ANALYSIS REPORT ===\n")
    print(f"Source      : {source_label}")
    print(f"White       : {white_name}")
    print(f"Black       : {black_name}")
    print(f"Winner      : {winner_name} ({winner_color})")
    print(f"Finish      : {finish_reason}")
    print(f"Result      : {result_text}")
    print(f"Depth       : {analysis_depth}")
    print(
        "AI Coach    : "
        + (
            f"Enabled via GitHub Models ({github_model})"
            if github_token
            else "Disabled (set GITHUB_MODELS_TOKEN/GITHUB_TOKEN or add a GitHub token in the UI)"
        )
    )
    coach_status_message = None

    with chess.engine.SimpleEngine.popen_uci(str(engine_path)) as engine:
        analyses = analyze_game(game, engine, analysis_depth)
        if github_token:
            explained_count, coach_error = add_ai_coach_explanations(
                analyses,
                game,
                github_token,
                github_model,
            )
            if explained_count:
                print(f"AI Notes    : Added coaching to {explained_count} move(s)")
            if coach_error:
                coach_status_message = f"Unavailable: {coach_error}"
                print(f"AI Notes    : {coach_status_message}")
            elif not explained_count:
                coach_status_message = "No mistake/blunder moves needed AI explanations."
                print(f"AI Notes    : {coach_status_message}")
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

    render_html_report(
        analyses,
        html_path,
        source_label,
        game,
        analysis_depth=analysis_depth,
        coach_status_message=coach_status_message,
    )
    print(f"HTML report saved to: {html_path.resolve()}")

    print("=== END OF REPORT ===")


if __name__ == "__main__":
    main()
