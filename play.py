"""
Гра людина проти робота.

Запуск:
    python play.py                       # ручний режим: ходи людини вводяться текстом (h2e2)
    python play.py --robot red --depth 4 # рука грає червоними, послаблений рушій
    python play.py --camera              # хід людини читається з камери (потрібні corners.json і calibration.json)
    python play.py --arm dry             # показати, що робитиме рука, без руху (потрібен robot_calib.json)
    python play.py --arm live --speed 10 # справжній рух MG400 (спершу перевірте tools/robot_test.py)
    python play.py --robot red ...       # рука червоними: калібрування те саме (знято для чорних),
                                         # координати дошки перевертаються на 180° автоматично
    python play.py --arm live --speed 50 --camera --suction-do 2 --buzzer-do 1 --depth 3 --hint-depth 5
    python play.py --display COM5 --arm live --camera --suction-do 2 --buzzer-do 1
                                         # сенсорний пульт ESP32-S3: складність, швидкість і підказки
                                         # вибираються на екрані, там же ГРАТИ / ПАУЗА / СТОП (firmware/README.md)

Точки підключення інших модулів:
    read_colors()    - камера (xiangqi_robot/camera.py): карта 10x9 (0 порожньо, 1 червоні, 2 чорні)
    execute_move()   - рука Dobot MG400: фізично виконує хід (див. xiangqi_robot/arm.py)
"""
import argparse
import sys
import time
from pathlib import Path

from xiangqi_robot import (
    BLACK,
    RED,
    EngineError,
    GameOver,
    MoveDetectionError,
    RobotMoveMismatch,
    UCIEngine,
    XiangqiGame,
    flip_colors,
    side_name,
    square_name,
)
from xiangqi_robot.arm import DobotMG400, DryRunArm, Mover, RobotCalibration
from xiangqi_robot.display import GameAborted, NullDisplay, SerialDisplay, strength_text

TUNE_WIN = [(0.12, 0.08)] * 4 + [(0.5, 0.0)]
TUNE_LOSE = [(0.4, 0.35), (0.4, 0.35), (0.4, 0.35), (1.6, 0.0)]

MOVER = None
CAMERA = None
DISPLAY = NullDisplay()

# Калібрування руки (robot_calib.json) і камери (corners.json) робиться один раз, коли рука грає
# CALIBRATED_AS (за замовчуванням чорними, її фігури на її боці дошки). Якщо рука грає іншим кольором,
# її фігури стоять з її боку, тобто дошка «повернута» на 180°: тоді FLIP = True і координати клітинок
# для руки та карта з камери перевертаються автоматично, перекалібровувати нічого не треба.
CALIBRATED_AS = BLACK
FLIP = False


def set_robot_color(robot_color):
    global FLIP
    FLIP = robot_color != CALIBRATED_AS
    if MOVER is not None:
        MOVER.flip = FLIP
    if FLIP:
        print("   Рука грає не тим кольором, що під час калібрування: координати дошки перевернуто на 180°")


def read_colors():
    colors = CAMERA.read_colors()
    return flip_colors(colors) if FLIP else colors


def read_colors_checked():
    DISPLAY.checkpoint()
    return read_colors()


def execute_move(move):
    print(f"   [рука] {move}  ({'взяття, спершу прибрати фігуру' if move.is_capture else 'тихий хід'})")
    if MOVER is not None:
        t0 = time.time()
        MOVER.play(move)
        print(f"   [рука] хід зайняв {time.time() - t0:.1f} с")


def human_turn(game, use_camera, show_hint=True):
    DISPLAY.checkpoint()
    hint = None
    if show_hint:
        uci = game.suggest_human_move()
        print(f"Підказка рушія: {uci}")
        if uci:
            hint = game.board.move_from_uci(uci)
    DISPLAY.human(hint)

    while True:
        if use_camera:
            from xiangqi_robot.camera import wait_stable

            def on_error(e):
                print(f"   {e}. Поправте фігури, камера дивиться далі...")
                DISPLAY.msg(f"{e}. Поправте фігури.")

            print("Чекаю ваш хід (камера стежить сама, Enter не потрібен)...")
            move = wait_stable(read_colors_checked, game.human_move, MoveDetectionError,
                               ignore=game.board.colors(), on_error=on_error)
        else:
            DISPLAY.checkpoint()
            text = input("Ваш хід (наприклад h2e2; undo - скасувати; quit - вийти): ").strip()
            if text == "quit":
                sys.exit(0)
            if text == "undo":
                for _ in range(2 if len(game.history) >= 2 else len(game.history)):
                    game.undo()
                print(game.board)
                continue
            try:
                move = game.human_move_uci(text)
            except MoveDetectionError as err:
                print(f"   {err}")
                DISPLAY.msg(str(err))
                continue
        DISPLAY.done(move)
        return move


def robot_turn(game, use_camera):
    DISPLAY.checkpoint()
    DISPLAY.think()
    move = game.plan_robot_move()
    print(f"Рука ходить: {move.uci}")
    DISPLAY.checkpoint()
    DISPLAY.robot(move)
    execute_move(move)
    if not use_camera:
        game.confirm_robot_move(move)
        return move
    from xiangqi_robot.camera import wait_stable
    while True:
        try:
            wait_stable(read_colors_checked, lambda colors: game.confirm_robot_move(move, colors),
                        RobotMoveMismatch, timeout=15, on_error=lambda e: None)
            return move
        except RobotMoveMismatch as err:
            print(f"   {err}")
            if DISPLAY.enabled:
                def show(e):
                    names = ", ".join(square_name(sq) for sq in e.wrong_squares)
                    DISPLAY.msg(f"Поправте фігури: {names}. Камера перевіряє.")
                show(err)
                wait_stable(read_colors_checked, lambda colors: game.confirm_robot_move(move, colors),
                            RobotMoveMismatch, on_error=show)
                return move
            input("   Поправте фігури вручну і натисніть Enter, камера перевірить ще раз...")


def play_game(game, arm, use_camera, show_hint):
    try:
        while not game.is_over:
            print(f"\n{game.board}\nХодять {side_name(game.side_to_move)}")
            if game.robot_to_move:
                robot_turn(game, use_camera)
            else:
                if arm is not None:
                    arm.beep()
                human_turn(game, use_camera, show_hint)
    except GameOver:
        pass


def finish_game(game, arm):
    print(f"\n{game.board}\n{game.result_text()}")
    human_won = game.winner != game.robot_color
    loser = BLACK if game.winner == RED else RED
    last = f"Останній хід {game.history[-1]}. " if game.history else ""
    DISPLAY.over(human_won, len(game.history), f"{last}У {side_name(loser)} немає ходів: мат або пат.")
    if arm is not None:
        arm.play_tune(TUNE_WIN if human_won else TUNE_LOSE)
    print("Ходи:", " ".join(game.history))


def main():
    p = argparse.ArgumentParser(description="Сянці: людина проти Dobot MG400")
    p.add_argument("--robot", choices=["red", "black"], default="black",
                   help="колір руки (з --display колір вибирається кнопкою на екрані)")
    p.add_argument("--depth", type=int, help="глибина пошуку (3-6 слабше, для людини)")
    p.add_argument("--movetime", type=int, default=1000, help="час на хід у мс, якщо не задано --depth")
    p.add_argument("--hint-depth", type=int, help="глибина для підказки людині (інакше така сама, як --depth)")
    p.add_argument("--no-hint", action="store_true", help="не показувати людині підказку ходу")
    p.add_argument("--camera", action="store_true", help="читати хід людини з камери")
    p.add_argument("--camera-config", default="camera_settings.json", help="камера, розмір кадру й експозиція")
    p.add_argument("--corners", default="corners.json", help="кути дошки на кадрі (camera_test.py corners)")
    p.add_argument("--vision-calib", default="calibration.json", help="пороги розпізнавання (camera_test.py check)")
    p.add_argument("--engine", help="шлях до рушія (інакше engines/ або PIKAFISH_PATH)")
    p.add_argument("--arm", choices=["off", "dry", "live"], default="off",
                   help="off: рука не підключена; dry: лише показати рухи; live: справжня MG400")
    p.add_argument("--calib", default="robot_calib.json", help="координати дошки в системі робота")
    p.add_argument("--ip", default="192.168.1.6", help="IP контролера MG400")
    p.add_argument("--speed", type=int, default=10, help="швидкість руки, %% (для початку 10)")
    p.add_argument("--suction-do", type=int, default=1, help="номер виходу присоски")
    p.add_argument("--buzzer-do", type=int, help="номер виходу зумера: пищить, коли настає хід людини")
    p.add_argument("--tool-do", action="store_true", help="присоска на виході інструмента (ToolDO)")
    p.add_argument("--display", metavar="PORT",
                   help="порт сенсорного пульта ESP32-S3 (COM5, /dev/ttyUSB0): налаштування й ГРАТИ на екрані")
    p.add_argument("--calibrated-as", choices=["red", "black"], default="black",
                   help="яким кольором грала рука, коли знімали robot_calib.json і corners.json "
                        "(для іншого кольору координати перевертаються самі)")
    p.add_argument("--max-speed", type=int, default=60,
                   help="найбільша швидкість руки, яку можна вибрати на пульті, %% (за замовчуванням 60)")
    args = p.parse_args()

    global MOVER, CAMERA, DISPLAY, CALIBRATED_AS
    CALIBRATED_AS = RED if args.calibrated_as == "red" else BLACK
    if args.display:
        DISPLAY = SerialDisplay(args.display, max_speed=args.max_speed)
        print(f"Пульт: {args.display}")
    if args.camera:
        from xiangqi_robot.camera import BoardCamera, load_settings
        CAMERA = BoardCamera(load_settings(args.camera_config), args.corners, args.vision_calib)
    arm = None
    try:
        if args.arm != "off":
            if not Path(args.calib).exists():
                sys.exit(f"Немає файлу {args.calib}. Скопіюйте robot_calib.example.json у {args.calib} "
                         "і впишіть координати з DobotStudio.")
            calib = RobotCalibration.load(args.calib)
            if args.arm == "live":
                input("УВАГА: рука рухатиметься. Зона вільна, рука біля перемикача POWER? "
                      "Enter, щоб продовжити, Ctrl+C щоб скасувати. ")
                arm = DobotMG400(args.ip, suction_do=args.suction_do, speed_percent=args.speed,
                                 tool_do=args.tool_do, buzzer_do=args.buzzer_do)
            else:
                arm = DryRunArm()
            MOVER = Mover(arm, calib, checkpoint=lambda: DISPLAY.checkpoint(allow_abort=False))

        try:
            engine = UCIEngine(path=args.engine)
        except EngineError as err:
            print(err)
            DISPLAY.msg("Помилка рушія, дивіться консоль ПК")
            sys.exit(1)

        robot_color = RED if args.robot == "red" else BLACK
        with engine:
            print(f"Рушій: {engine.name}")
            if not DISPLAY.enabled:
                set_robot_color(robot_color)
                game = XiangqiGame(engine, robot_color=robot_color, movetime_ms=args.movetime,
                                   depth=args.depth, hint_depth=args.hint_depth)
                play_game(game, arm, args.camera, show_hint=not args.no_hint)
                finish_game(game, arm)
                return

            while True:
                print("\nЧекаю, поки на пульті натиснуть ГРАТИ...")
                st = DISPLAY.wait_start()
                print(f"Нова партія: {st.describe()} "
                      f"(рука: {strength_text(st.robot_depth, st.robot_movetime)})")
                if arm is not None:
                    arm.set_speed(st.speed)
                robot_color = BLACK if st.human_red else RED
                set_robot_color(robot_color)
                game = XiangqiGame(
                    engine,
                    robot_color=robot_color,
                    movetime_ms=st.robot_movetime or args.movetime,
                    depth=st.robot_depth,
                    hint_depth=st.hint_depth,
                    hint_movetime_ms=st.hint_movetime,
                )
                try:
                    play_game(game, arm, args.camera, show_hint=st.hints_on)
                except GameAborted:
                    print("Партію перервано з пульта (СТОП). Розставте фігури на початкову позицію.")
                    DISPLAY.aborted()
                    continue
                finish_game(game, arm)
    finally:
        DISPLAY.close()
        if CAMERA is not None:
            CAMERA.close()
        if arm is not None:
            arm.close()


if __name__ == "__main__":
    main()
