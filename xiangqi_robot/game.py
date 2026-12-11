"""
Партія людина проти робота: стан дошки + історія ходів + рушій

Цикл гри (див. play.py):

    game = XiangqiGame(engine, robot_color=BLACK)
    while not game.is_over:
        if game.robot_to_move:
            move = game.plan_robot_move()          # рушій вирішує
            arm.execute(move)                       # рука переставляє фігуру
            game.confirm_robot_move(move, camera.read_colors())  # камера перевіряє
        else:
            wait_for_human()
            game.human_move(camera.read_colors())  # detect_move + перевірка рушієм

Перевірка ходу людини двоступенева:
  1) detect_move (move_detection.py) - зміни на дошці схожі на один хід,
     правильний колір, фігура так ходить (rules.py);
  2) рушій (go perft 1) - хід повністю легальний: не залишає свого генерала
     під шахом, не відкриває «літаючого генерала» тощо. Цього rules.py не перевіряє.
"""
from __future__ import annotations

from typing import List, Optional, Sequence

from .board import BLACK, RED, START_FEN, Board, Move, Square, square_name
from .engine import UCIEngine
from .move_detection import MoveDetectionError, detect_move, diff_colors


class GameOver(Exception):
    def __init__(self, winner: int):
        self.winner = winner
        super().__init__(f"Партію завершено, перемогли {side_name(winner)}")


class RobotMoveMismatch(MoveDetectionError):
    def __init__(self, move: Move, wrong: List[Square]):
        self.move = move
        self.wrong_squares = wrong
        names = ", ".join(square_name(sq) for sq in wrong)
        super().__init__(f"Рука мала зробити {move.uci}, але не збігаються клітинки: {names}")


def side_name(color: int) -> str:
    return "червоні" if color == RED else "чорні"


class XiangqiGame:
    def __init__(
        self,
        engine: UCIEngine,
        robot_color: int = BLACK,
        start_fen: str = START_FEN,
        movetime_ms: Optional[int] = 1000,
        depth: Optional[int] = None,
        hint_depth: Optional[int] = None,
        hint_movetime_ms: Optional[int] = None,
    ):
        if robot_color not in (RED, BLACK):
            raise ValueError("robot_color має бути RED або BLACK")
        self.engine = engine
        self.robot_color = robot_color
        self.start_fen = start_fen
        self.movetime_ms = movetime_ms
        self.depth = depth
        self.hint_depth = hint_depth
        self.hint_movetime_ms = hint_movetime_ms

        self.board = Board.from_fen(start_fen)
        self.history: List[str] = []
        self.moves: List[Move] = []
        self.winner: Optional[int] = None
        self._legal: Optional[List[str]] = None

        engine.new_game()
        self._update_game_over()


    @property
    def side_to_move(self) -> int:
        return self.board.side_color()

    @property
    def robot_to_move(self) -> bool:
        return self.side_to_move == self.robot_color

    @property
    def is_over(self) -> bool:
        return self.winner is not None

    def result_text(self) -> str:
        if self.winner is None:
            return "Партія ще триває"
        who = "рука" if self.winner == self.robot_color else "людина"
        loser = BLACK if self.winner == RED else RED
        plies = len(self.history)
        where = (f"на ході {(plies + 1) // 2} (всього півходів: {plies}, останній {self.history[-1]})"
                 if plies else "до першого ходу")
        return (f"Кінець партії: перемогла {who} ({side_name(self.winner)}) {where}. "
                f"У {side_name(loser)} немає легальних ходів: мат або пат (у сянці це поразка).")

    def legal_moves(self) -> List[str]:
        if self._legal is None:
            self._legal = self.engine.legal_moves(self.history, fen=self.start_fen)
        return self._legal

    def _update_game_over(self) -> None:
        if not self.legal_moves():
            self.winner = RED if self.side_to_move == BLACK else BLACK

    def _push(self, move: Move) -> None:
        self.board = self.board.apply(move)
        self.history.append(move.uci)
        self.moves.append(move)
        self._legal = None
        self._update_game_over()

    def _require(self, robot: bool) -> None:
        if self.is_over:
            raise GameOver(self.winner)
        if robot != self.robot_to_move:
            who = "руки" if self.robot_to_move else "людини"
            raise RuntimeError(f"Зараз черга {who}")


    def human_move(self, after_colors: Sequence[Sequence[int]]) -> Move:
        self._require(robot=False)
        move = detect_move(self.board, after_colors)
        return self._accept_human(move)

    def human_move_uci(self, uci: str) -> Move:
        self._require(robot=False)
        try:
            move = self.board.move_from_uci(uci)
        except ValueError as err:
            raise MoveDetectionError(str(err)) from err
        if move.piece.isupper() != (self.side_to_move == RED):
            raise MoveDetectionError(f"Зараз ходять {side_name(self.side_to_move)}")
        return self._accept_human(move)

    def _accept_human(self, move: Move) -> Move:
        if move.uci not in self.legal_moves():
            raise MoveDetectionError(
                f"Хід {move.uci} нелегальний: генерал залишається під шахом "
                "або фігура так не ходить"
            )
        self._push(move)
        return move


    def plan_robot_move(self) -> Move:
        self._require(robot=True)
        uci = self.engine.best_move(
            self.history, fen=self.start_fen, movetime_ms=self.movetime_ms, depth=self.depth
        )
        if uci is None:
            self._update_game_over()
            raise GameOver(self.winner if self.winner is not None else 3 - self.robot_color)
        if uci not in self.legal_moves():
            raise RuntimeError(f"Рушій запропонував нелегальний хід {uci}")
        return self.board.move_from_uci(uci)

    def suggest_human_move(self) -> Optional[str]:
        self._require(robot=False)
        if self.hint_depth is not None:
            depth, movetime = self.hint_depth, self.movetime_ms
        elif self.hint_movetime_ms is not None:
            depth, movetime = None, self.hint_movetime_ms
        else:
            depth, movetime = self.depth, self.movetime_ms
        return self.engine.best_move(
            self.history, fen=self.start_fen, movetime_ms=movetime, depth=depth
        )

    def expected_colors_after(self, move: Move) -> List[List[int]]:
        return self.board.apply(move).colors()

    def confirm_robot_move(
        self, move: Move, after_colors: Optional[Sequence[Sequence[int]]] = None
    ) -> None:
        self._require(robot=True)
        if after_colors is not None:
            wrong = [sq for sq, _, _ in diff_colors(self.expected_colors_after(move), after_colors)]
            if wrong:
                raise RobotMoveMismatch(move, wrong)
        self._push(move)


    def undo(self) -> Move:
        if not self.moves:
            raise RuntimeError("Немає ходів для скасування")
        last = self.moves.pop()
        self.history.pop()
        board = Board.from_fen(self.start_fen)
        for m in self.moves:
            board = board.apply(m)
        self.board = board
        self.winner = None
        self._legal = None
        self._update_game_over()
        return last
