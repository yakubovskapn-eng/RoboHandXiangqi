"""
Сенсорний пульт на ESP32-S3 (Freenove FNK0086): меню налаштувань, ГРАТИ, ПАУЗА, підказки на екрані.

ESP підключається до ПК USB-кабелем і з'являється як послідовний порт (COM5 у Windows,
/dev/ttyUSB0 або /dev/ttyACM0 у Linux). Протокол текстовий, див. кінець firmware/xiangqi_display.ino.

    disp = SerialDisplay("COM5")
    settings = disp.wait_start()        # людина налаштувала й натиснула ГРАТИ
    disp.think(); disp.robot(move)      # «ХОДИТЬ РУКА h9-g7»
    disp.human(hint_move)               # «ВАШ ХІД, рекомендований хід h2-e2»
    disp.checkpoint()                   # тут гра стоїть, якщо натиснули ПАУЗА; кидає GameAborted після СТОП

Без --display використовується NullDisplay: усі методи нічого не роблять, гра працює як раніше.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .board import Move

DIFFICULTY = {
    1: (1, None),
    2: (2, None),
    3: (4, None),
    4: (7, None),
    5: (None, 1000),
}
DIFFICULTY_NAMES = {1: "новачок", 2: "легко", 3: "середньо", 4: "сильно", 5: "майстер"}

HINTS = {0: None, **DIFFICULTY}
HINT_NAMES = {0: "без підказок", **DIFFICULTY_NAMES}


class GameAborted(Exception):
    pass


@dataclass
class GameSettings:
    difficulty: int = 3
    speed: int = 20
    hint: int = 3
    human_red: bool = True

    @property
    def robot_depth(self) -> Optional[int]:
        return DIFFICULTY[self.difficulty][0]

    @property
    def robot_movetime(self) -> Optional[int]:
        return DIFFICULTY[self.difficulty][1]

    @property
    def hints_on(self) -> bool:
        return HINTS[self.hint] is not None

    @property
    def hint_depth(self) -> Optional[int]:
        return HINTS[self.hint][0] if self.hints_on else None

    @property
    def hint_movetime(self) -> Optional[int]:
        return HINTS[self.hint][1] if self.hints_on else None

    def describe(self) -> str:
        return (f"людина грає {'червоними' if self.human_red else 'чорними'}, "
                f"рука: рівень {self.difficulty} ({DIFFICULTY_NAMES[self.difficulty]}), "
                f"швидкість руки {self.speed} %, підказки: {self.hint} ({HINT_NAMES[self.hint]})")

    @classmethod
    def parse(cls, text: str, max_speed: int = 100) -> "GameSettings":
        parts = text.split()
        d, s, h = (int(v) for v in parts[:3])
        human_red = not (len(parts) > 3 and parts[3].upper().startswith("B"))
        return cls(difficulty=min(max(d, 1), 5), speed=min(max(s, 1), max_speed),
                   hint=min(max(h, 0), 5), human_red=human_red)


def _clean(text: str) -> str:
    table = {"«": '"', "»": '"', "—": "-", "–": "-", "’": "'", "ґ": "г", "Ґ": "Г", "…": "...", "\n": " ", "\r": " "}
    return "".join(table.get(ch, ch) for ch in str(text))


class NullDisplay:
    enabled = False

    def ready(self) -> None: ...
    def think(self) -> None: ...
    def robot(self, move: Move) -> None: ...
    def human(self, hint: Optional[Move]) -> None: ...
    def done(self, move: Move) -> None: ...
    def msg(self, text: str) -> None: ...
    def over(self, human_won: bool, plies: int, text: str) -> None: ...
    def aborted(self) -> None: ...
    def close(self) -> None: ...

    def checkpoint(self, allow_abort: bool = True) -> None: ...

    def wait_start(self) -> GameSettings:
        raise RuntimeError("Без пульта налаштування беруться з аргументів командного рядка")


class SerialDisplay(NullDisplay):
    enabled = True

    def __init__(self, port: Optional[str] = None, baud: int = 115200, max_speed: int = 100,
                 ser=None, log: Callable[[str], None] = print) -> None:
        if ser is None:
            try:
                import serial
            except ImportError as err:
                raise RuntimeError("Потрібен pyserial: pip install pyserial") from err
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = port, baud, 0.2
            # Не смикати DTR/RTS при відкритті, інакше ESP32 через автоскидання перезавантажиться
            ser.dtr = False
            ser.rts = False
            ser.open()
        self._ser = ser
        self._max_speed = max_speed
        self._log = log
        self._lock = threading.Lock()
        self._starts: "queue.Queue[GameSettings]" = queue.Queue()
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._closed = threading.Event()
        threading.Thread(target=self._reader, daemon=True).start()
        self.send("READY")


    def send(self, line: str) -> None:
        data = (_clean(line) + "\n").encode("utf-8")
        with self._lock:
            try:
                self._ser.write(data)
                if hasattr(self._ser, "flush"):
                    self._ser.flush()
            except Exception as err:
                self._log(f"   [пульт] не вдалося надіслати: {err}")

    def _reader(self) -> None:
        while not self._closed.is_set():
            try:
                raw = self._ser.readline()
            except Exception as err:
                self._log(f"   [пульт] зв'язок втрачено: {err}")
                return
            if not raw:
                continue
            self.handle(raw.decode("utf-8", errors="replace").strip())

    def handle(self, line: str) -> None:
        if not line:
            return
        cmd, _, arg = line.partition(" ")
        if cmd == "HELLO":
            self.send("READY")
        elif cmd == "START":
            try:
                self._starts.put(GameSettings.parse(arg, self._max_speed))
            except (ValueError, KeyError):
                self._log(f"   [пульт] незрозумілий START: {arg!r}")
        elif cmd == "PAUSE":
            self._paused.set()
            self._log("   [пульт] ПАУЗА")
        elif cmd == "RESUME":
            self._paused.clear()
            self._log("   [пульт] продовжуємо")
        elif cmd == "STOP":
            self._stop.set()
            self._paused.clear()
            self._log("   [пульт] СТОП")
        elif cmd.startswith("#"):
            self._log(f"   [пульт] {line}")


    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def checkpoint(self, allow_abort: bool = True) -> None:
        while self._paused.is_set() and not self._stop.is_set():
            time.sleep(0.1)
        if allow_abort and self._stop.is_set():
            raise GameAborted()

    def wait_start(self) -> GameSettings:
        self._stop.clear()
        self._paused.clear()
        self.send("READY")
        return self._starts.get()


    def ready(self) -> None:
        self.send("READY")

    def think(self) -> None:
        self.send("THINK")

    @staticmethod
    def _move_args(move: Optional[Move]) -> str:
        if move is None:
            return "- - 0"
        return f"{move.uci} {move.piece} {int(move.is_capture)}"

    def robot(self, move: Move) -> None:
        self.send("ROBOT " + self._move_args(move))

    def human(self, hint: Optional[Move]) -> None:
        self.send("HUMAN " + self._move_args(hint))

    def done(self, move: Move) -> None:
        self.send(f"DONE {move.uci}")

    def msg(self, text: str) -> None:
        self.send(f"MSG {text}")

    def over(self, human_won: bool, plies: int, text: str) -> None:
        self.send(f"OVER {'WIN' if human_won else 'LOSE'} {plies} {text}")

    def aborted(self) -> None:
        self.send("ABORTED")

    def close(self) -> None:
        self.send("BYE")
        self._closed.set()
        try:
            self._ser.close()
        except Exception:
            pass


def strength_text(depth: Optional[int], movetime: Optional[int]) -> str:
    return f"depth {depth}" if depth is not None else f"{movetime} мс на хід"

