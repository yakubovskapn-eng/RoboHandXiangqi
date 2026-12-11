"""Рука калібрується, граючи чорними; коли вона грає червоними, дошка «повертається» на 180° автоматично."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import play
from xiangqi_robot import BLACK, RED, START_FEN, Board, flip_colors, flip_square, parse_square
from xiangqi_robot.arm import DryRunArm, Mover, RobotCalibration

CAL = RobotCalibration(corners=[(0.0, 0.0), (80.0, 0.0), (80.0, 90.0), (0.0, 90.0)],
                       z_board=0.0, discard=(-50.0, 0.0))


def test_flip_square_corners():
    assert flip_square(parse_square("a0")) == parse_square("i9")
    assert flip_square(parse_square("e4")) == parse_square("e5")
    assert flip_square(flip_square(parse_square("c3"))) == parse_square("c3")


def test_flip_colors_matches_flip_square():
    grid = Board.from_fen(START_FEN).colors()
    flipped = flip_colors(grid)
    for r in range(10):
        for c in range(9):
            fr, fc = flip_square((r, c))
            assert flipped[fr][fc] == grid[r][c]


def test_mover_uses_flipped_coordinates():
    mover = Mover(DryRunArm(verbose=False), CAL, grip_delay_s=0)
    sq = parse_square("a0")
    assert mover.square_xy(sq) == CAL.square_xy(sq)
    mover.flip = True
    assert mover.square_xy(sq) == CAL.square_xy(parse_square("i9"))


def test_play_sets_flip_and_camera_is_flipped(monkeypatch):
    mover = Mover(DryRunArm(verbose=False), CAL, grip_delay_s=0)
    physical = flip_colors(Board.from_fen(START_FEN).colors())

    class Cam:
        def read_colors(self):
            return physical

    monkeypatch.setattr(play, "MOVER", mover)
    monkeypatch.setattr(play, "CAMERA", Cam())
    monkeypatch.setattr(play, "CALIBRATED_AS", BLACK)

    play.set_robot_color(RED)
    assert mover.flip and play.read_colors() == Board.from_fen(START_FEN).colors()

    play.set_robot_color(BLACK)
    assert not mover.flip and play.read_colors() == physical
