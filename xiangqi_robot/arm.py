"""Керування рукою: клітинка шахівниці -> координати робота -> підняти й поставити фігуру.

Ідея: логіка гри не залежить від конкретної руки. Є інтерфейс `Arm` (3 дії:
рухатись у точку, увімкнути/вимкнути присоску, повернутись у безпечну позу) і
кілька реалізацій:

* DryRunArm   : нічого не рухає, лише друкує/записує дії (для перевірки без робота);
* DobotMG400  : справжня рука Dobot MG400 по мережі (TCP/IP);
* власна рука на ESP32/Arduino пізніше буде ще однією реалізацією тієї ж трійки дій.

Усе, що вище (Mover, калібрування, гра), працює з `Arm` і не знає, яка це рука.

ВАЖЛИВО: код для MG400 не перевірявся на справжньому роботі. Перший запуск
робіть у режимі DryRun, потім повільно (speed 10-20 %) з рукою над порожньою
дошкою і з однією рукою на кнопці аварійної зупинки.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import re
import time
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from .board import COLS, ROWS, Move, Square, flip_square

XYZ = Tuple[float, float, float]


@dataclass
class RobotCalibration:
    corners: List[Tuple[float, float]]
    z_board: float
    discard: Tuple[float, float]
    z_safe: Optional[float] = None
    r: float = 0.0
    lift: float = 50.0
    park: Optional[Tuple[float, float]] = None

    def __post_init__(self) -> None:
        if len(self.corners) != 4:
            raise ValueError("Потрібно рівно 4 кути")
        if self.z_safe is None:
            self.z_safe = self.z_board + self.lift
        if self.z_safe <= self.z_board:
            raise ValueError("z_safe має бути вищим за z_board")

    def square_xy(self, sq: Square) -> Tuple[float, float]:
        row, col = sq
        if not (0 <= row < ROWS and 0 <= col < COLS):
            raise ValueError(f"Клітинка поза дошкою: {sq}")
        u = col / (COLS - 1)
        v = row / (ROWS - 1)
        (x00, y00), (x10, y10), (x11, y11), (x01, y01) = self.corners
        x = (1 - u) * (1 - v) * x00 + u * (1 - v) * x10 + u * v * x11 + (1 - u) * v * x01
        y = (1 - u) * (1 - v) * y00 + u * (1 - v) * y10 + u * v * y11 + (1 - u) * v * y01
        return x, y

    def save(self, path: str) -> None:
        Path(path).write_text(json.dumps(self.__dict__, indent=2))

    @classmethod
    def load(cls, path: str) -> "RobotCalibration":
        d = json.loads(Path(path).read_text())
        d["corners"] = [tuple(p) for p in d["corners"]]
        d["discard"] = tuple(d["discard"])
        if d.get("park"):
            d["park"] = tuple(d["park"])
        return cls(**d)


class Arm:
    def move_to(self, x: float, y: float, z: float, r: float = 0.0) -> None:
        raise NotImplementedError

    def suction(self, on: bool) -> None:
        raise NotImplementedError

    def buzzer(self, on: bool) -> None:
        pass

    def beep(self, seconds: float = 0.5) -> None:
        self.buzzer(True)
        time.sleep(seconds)
        self.buzzer(False)

    def play_tune(self, tune: Sequence[Tuple[float, float]]) -> None:
        try:
            for on_s, off_s in tune:
                self.buzzer(True)
                time.sleep(on_s)
                self.buzzer(False)
                time.sleep(off_s)
        finally:
            self.buzzer(False)

    def wait(self) -> None:
        pass

    def set_speed(self, percent: int) -> None:
        pass

    def close(self, disable: bool = False) -> None:
        pass


@dataclass
class DryRunArm(Arm):
    verbose: bool = True
    log: List[Tuple] = field(default_factory=list)

    def move_to(self, x, y, z, r=0.0):
        self.log.append(("move", round(x, 1), round(y, 1), round(z, 1)))
        if self.verbose:
            print(f"  [dry] move  x={x:7.1f} y={y:7.1f} z={z:6.1f}")

    def suction(self, on):
        self.log.append(("suction", on))
        if self.verbose:
            print(f"  [dry] suction {'ON ' if on else 'OFF'}")

    def buzzer(self, on):
        self.log.append(("buzzer", on))
        if self.verbose:
            print(f"  [dry] buzzer  {'ON ' if on else 'OFF'}")

    def set_speed(self, percent):
        self.log.append(("speed", percent))
        if self.verbose:
            print(f"  [dry] speed   {percent} %")


class DobotMG400(Arm):
    def __init__(self, ip: str = "192.168.1.6", suction_do: int = 1, speed_percent: int = 20,
                 tool_do: bool = False, buzzer_do: Optional[int] = None, enable_wait_s: float = 3.0, ready_timeout_s: float = 10.0) -> None:
        try:
            from dobot_api import DobotApiDashboard, DobotApiMove
        except ImportError as e:
            raise RuntimeError(
                "Не знайдено dobot_api.py. Завантажте його з "
                "https://github.com/Dobot-Arm/TCP-IP-4Axis-Python і покладіть поруч."
            ) from e
        self._dash = self._connect(DobotApiDashboard, ip, 29999)
        try:
            self._move = self._connect(DobotApiMove, ip, 30003)
        except Exception:
            if hasattr(self._dash, "close"):
                self._dash.close()
            raise
        if buzzer_do is not None and buzzer_do == suction_do:
            raise ValueError(f"Зумер і присоска не можуть бути на одному виході DO{suction_do}")
        self._suction_do = suction_do
        self._buzzer_do = buzzer_do
        self._tool_do = tool_do
        self.last_reply = ""
        self._target = None
        self._move_time = 0.0
        self._speed = speed_percent
        self.base_s = 1.0
        self.mm_per_s_per_percent = 2.0
        self.poll_s = 0.2
        self.trace = False
        self._patch_reply_decoding(self._move)
        self._dash.ClearError()
        self._dash.EnableRobot()
        time.sleep(enable_wait_s)
        if hasattr(self._dash, "SpeedFactor"):
            self._dash.SpeedFactor(speed_percent)
        self._wait_ready(ready_timeout_s)

    def set_speed(self, percent: int) -> None:
        percent = max(1, min(100, int(percent)))
        self._speed = percent
        if hasattr(self._dash, "SpeedFactor"):
            self._dash.SpeedFactor(percent)

    def _wait_ready(self, timeout: float) -> None:
        if timeout <= 0 or not hasattr(self._dash, "GetPose"):
            return
        end = time.time() + timeout
        while time.time() < end:
            if self._pose() is not None:
                return
            time.sleep(0.5)
        raise RuntimeError(
            "Рука не віддає позу після Enable (повертає нулі). Ймовірно, тривога або вона вимкнулась: "
            "подивіться Log у DobotStudio, натисніть Clear Alarm / Enable і спробуйте ще раз."
        )

    @staticmethod
    def _connect(cls, ip: str, port: int, tries: int = 3, delay_s: float = 2.0):
        last = None
        for i in range(tries):
            try:
                return cls(ip, port)
            except Exception as err:
                last = err
                if i + 1 < tries:
                    print(f"  Контролер ще не приймає з'єднання на порту {port}, чекаю {delay_s:.0f} с "
                          f"(спроба {i + 1}/{tries})...")
                    time.sleep(delay_s)
        raise RuntimeError(
            f"Контролер {ip} не приймає з'єднання на порту {port} (спроб: {tries}). "
            "Закрийте інші програми, що підключені до руки (інший запуск скрипта), зачекайте хвилину, "
            "перевірте ping і режим TCP/IP secondary development у DobotStudio."
        ) from last

    def _patch_reply_decoding(self, api) -> None:
        sock = getattr(api, "socket_dobot", None)
        if sock is None:
            return
        outer = self

        def wait_reply(self_api):
            data = sock.recv(1024)
            if len(data) >= 1000 or data.count(b"\x00") > 20:
                outer.last_reply = "<feedback packet>"
                return outer.last_reply
            for enc in ("utf-8", "gbk"):
                try:
                    text = data.decode(enc)
                    break
                except UnicodeDecodeError:
                    text = None
            if text is None:
                text = repr(data)
            outer.last_reply = text
            if not text.lstrip().startswith("0"):
                print(f"  [dobot] відповідь контролера: {text!r}")
            return text

        api.wait_reply = types.MethodType(wait_reply, api)

    def move_to(self, x, y, z, r=0.0):
        prev, self._target = self._target, (x, y, z)
        dist = 300.0 if prev is None else math.dist(prev, self._target)
        self._move_time = self.base_s + dist / (self._speed * self.mm_per_s_per_percent)
        self._move.MovL(x, y, z, r)

    def _set_do(self, number: int, on: bool) -> None:
        status = 1 if on else 0
        if self._tool_do and hasattr(self._dash, "ToolDO"):
            self._dash.ToolDO(number, status)
        else:
            self._dash.DO(number, status)

    def suction(self, on):
        self._set_do(self._suction_do, on)

    def buzzer(self, on):
        if self._buzzer_do is None:
            return
        self._set_do(self._buzzer_do, on)

    def _pose(self):
        with contextlib.redirect_stdout(io.StringIO()):
            text = str(self._dash.GetPose())
        m = re.search(r"\{([^}]*)\}", text)
        if not m:
            return None
        try:
            vals = [float(v) for v in m.group(1).split(",")]
        except ValueError:
            return None
        if len(vals) < 3 or all(abs(v) < 1e-9 for v in vals[:4]):
            return None
        return tuple(vals[:3])

    def wait(self, tol: float = 1.0, timeout: float = 30.0):
        if self._target is None:
            return
        time.sleep(self._move_time)
        self._move_time = 0.0
        if not hasattr(self._dash, "GetPose"):
            return
        start = time.time()
        pose = None
        while True:
            got = self._pose()
            if self.trace:
                shown = tuple(round(v, 1) for v in got) if got else "нулі/немає"
                print(f"    [перевірка +{time.time() - start:5.1f} с] поза {shown}")
            if got is not None:
                pose = got
                if max(abs(a - b) for a, b in zip(pose, self._target)) <= tol:
                    return
            if time.time() - start > timeout:
                cur = tuple(round(v, 1) for v in pose) if pose else "невідомо"
                raise RuntimeError(
                    f"Рука не дійшла до {tuple(round(v, 1) for v in self._target)} за {timeout:.0f} с, "
                    f"остання поза {cur}. Подивіться тривоги в DobotStudio."
                )
            time.sleep(self.poll_s)

    def close(self, disable: bool = False):
        try:
            if disable:
                self._dash.DisableRobot()
        finally:
            for s in (self._dash, self._move):
                sock = getattr(s, "socket_dobot", None)
                if sock is not None:
                    try:
                        sock.shutdown(2)
                    except (OSError, AttributeError):
                        pass
                if hasattr(s, "close"):
                    s.close()


class Mover:
    def __init__(self, arm: Arm, calib: RobotCalibration, grip_delay_s: float = 1,
                 checkpoint: Optional[Callable[[], None]] = None) -> None:
        self.arm, self.cal, self.delay = arm, calib, grip_delay_s
        self.checkpoint = checkpoint
        self.flip = False

    def square_xy(self, sq: Square) -> Tuple[float, float]:
        return self.cal.square_xy(flip_square(sq) if self.flip else sq)

    # Після КОЖНОГО руху чекаємо, поки рука доїде. На MG400 кілька MovL підряд без очікування губляться
    # (виконується лише частина), а goto, де ми чекаємо після кожного руху, працює стабільно.
    def _above(self, xy: Tuple[float, float]) -> None:
        if self.checkpoint:
            self.checkpoint()
        self.arm.move_to(xy[0], xy[1], self.cal.z_safe, self.cal.r)
        self.arm.wait()

    def _down(self, xy: Tuple[float, float]) -> None:
        if self.checkpoint:
            self.checkpoint()
        self.arm.move_to(xy[0], xy[1], self.cal.z_board, self.cal.r)
        self.arm.wait()

    def _pause(self) -> None:
        self.arm.wait()
        if self.delay and not isinstance(self.arm, DryRunArm):
            import time
            time.sleep(self.delay)

    def pick_and_place(self, src_xy: Tuple[float, float], dst_xy: Tuple[float, float]) -> None:
        self._above(src_xy)
        self._down(src_xy)
        self.arm.suction(True)
        self._pause()
        self._above(src_xy)
        self._above(dst_xy)
        self._down(dst_xy)
        self.arm.suction(False)
        self._pause()
        self._above(dst_xy)

    def play(self, move: Move) -> None:
        src = self.square_xy(move.from_sq)
        dst = self.square_xy(move.to_sq)
        if move.is_capture:
            self.pick_and_place(dst, self.cal.discard)
        self.pick_and_place(src, dst)
        if self.cal.park:
            self.arm.move_to(self.cal.park[0], self.cal.park[1], self.cal.z_safe, self.cal.r)
        self.arm.wait()
