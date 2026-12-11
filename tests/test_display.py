"""
Тести сенсорного пульта (xiangqi_robot/display.py) і його зв'язки з play.py.
Справжній ESP не потрібен: FakeSerial записує, що ПК надіслав, а «натискання» подаються через handle().
"""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import play
from xiangqi_robot import UCIEngine, XiangqiGame
from xiangqi_robot.arm import DryRunArm, Mover, RobotCalibration
from xiangqi_robot.display import GameAborted, GameSettings, NullDisplay, SerialDisplay

FAKE = [sys.executable, str(Path(__file__).with_name("fake_engine.py"))]
ROOT = Path(__file__).resolve().parents[1]


class FakeSerial:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data.decode("utf-8").rstrip("\n"))

    def readline(self):
        time.sleep(0.02)
        return b""

    def close(self):
        pass

    def commands(self):
        return [line.split(" ")[0] for line in self.sent]


@pytest.fixture
def disp():
    d = SerialDisplay(ser=FakeSerial(), max_speed=60, log=lambda s: None)
    yield d
    d.close()


def test_settings_parse_and_clamp():
    st = GameSettings.parse("9 150 7 B", max_speed=60)
    assert (st.difficulty, st.speed, st.hint, st.human_red) == (5, 60, 5, False)
    assert st.robot_depth is None and st.robot_movetime == 1000
    assert st.hint_depth is None and st.hint_movetime == 1000
    st = GameSettings.parse("1 10 0 R")
    assert st.robot_depth == 1 and not st.hints_on and st.hint_depth is None and st.human_red
    st = GameSettings.parse("3 20 2")
    assert st.human_red and st.hint_depth == 2


def test_hello_ready_and_start(disp):
    disp.handle("HELLO")
    assert disp._ser.sent.count("READY") >= 2
    disp.handle("START 2 30 4 B")
    st = disp.wait_start()
    assert (st.difficulty, st.speed, st.hint, st.human_red) == (2, 30, 4, False)


def test_pause_blocks_until_resume(disp):
    disp.handle("PAUSE")
    threading.Timer(0.3, disp.handle, args=("RESUME",)).start()
    t0 = time.time()
    disp.checkpoint()
    assert time.time() - t0 >= 0.25


def test_stop_aborts_only_at_safe_points(disp):
    disp.handle("PAUSE")
    disp.handle("STOP")
    disp.checkpoint(allow_abort=False)
    with pytest.raises(GameAborted):
        disp.checkpoint()
    disp.handle("START 3 20 2")
    disp.wait_start()
    disp.checkpoint()


def test_text_is_cleaned_for_esp_fonts(disp):
    disp.msg("Хід «h2e2» — ґанок")
    assert disp._ser.sent[-1] == 'MSG Хід "h2e2" - ганок'


class StubEngine:
    def __init__(self):
        self.calls = []

    def new_game(self):
        pass

    def legal_moves(self, moves, fen=None):
        return ["h2e2"]

    def best_move(self, moves, fen=None, movetime_ms=None, depth=None):
        self.calls.append((movetime_ms, depth))
        return "h2e2"


def test_hint_strength_is_separate_from_robot():
    eng = StubEngine()
    game = XiangqiGame(eng, robot_color=2, depth=2, hint_movetime_ms=1000)
    game.suggest_human_move()
    assert eng.calls[-1] == (1000, None)
    game = XiangqiGame(eng, robot_color=2, depth=2, hint_depth=4)
    game.suggest_human_move()
    assert eng.calls[-1][1] == 4


def test_full_turns_and_stop_via_display(disp, monkeypatch):
    calib = RobotCalibration.load(str(ROOT / "robot_calib.example.json"))
    calib.corners = [(200.0, -100.0), (200.0, 100.0), (400.0, 100.0), (400.0, -100.0)]
    arm = DryRunArm(verbose=False)
    monkeypatch.setattr(play, "DISPLAY", disp)
    monkeypatch.setattr(play, "MOVER", Mover(arm, calib, grip_delay_s=0,
                                             checkpoint=lambda: disp.checkpoint(allow_abort=False)))
    with UCIEngine(command=FAKE) as eng:
        game = XiangqiGame(eng, robot_color=1, depth=1, hint_depth=1)
        human_moves = []

        def fake_input(prompt=""):
            uci = game.legal_moves()[0]
            human_moves.append(uci)
            if len(human_moves) == 2:
                disp.handle("STOP")
            return uci

        monkeypatch.setattr("builtins.input", fake_input)
        with pytest.raises(GameAborted):
            play.play_game(game, None, use_camera=False, show_hint=True)

    cmds = disp._ser.commands()
    assert cmds.count("ROBOT") == 2 and cmds.count("HUMAN") == 2 and cmds.count("DONE") == 2
    assert cmds.index("THINK") < cmds.index("ROBOT") < cmds.index("HUMAN") < cmds.index("DONE")
    assert any(a[0] == "suction" for a in arm.log)
    assert len(game.history) == 4


def test_null_display_does_nothing():
    d = NullDisplay()
    d.checkpoint()
    d.msg("x")
    assert not d.enabled
