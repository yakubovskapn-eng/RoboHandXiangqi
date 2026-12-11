/*
  Сенсорний пульт для RoboHandXiangqi (Freenove FNK0086: ESP32-S3 + 2.8" ST7789 240x320 + тач FT6336U).

  Що робить:
    1) Меню: складність руки (1-5), швидкість руки (10-100 %), підказки людині (0 = немає, 1-5 як рівні
       руки), кнопки ГРАТИ ЧЕРВОНИМИ / ГРАТИ ЧОРНИМИ (колір людини).
    2) Під час гри: «ХОДИТЬ РУКА» + її хід, або «ВАШ ХІД» + великий рекомендований хід; кнопка ПАУЗА.
    3) Пауза: ДАЛІ або СТОП (друге натискання на СТОП підтверджує вихід у меню).
    4) Кінець партії: хто переміг, кнопка НОВА ГРА.

  Уся логіка гри (рушій, рука, камера) лишається на ПК у play.py. ESP лише показує стан і передає
  натискання. Зв'язок: USB-кабель, послідовний порт 115200, текстові рядки (протокол нижче).

  Бібліотеки (Arduino IDE -> Library Manager):
    - "GFX Library for Arduino" (автор moononournation), 1.5 або новіша
    - "U8g2" (автор oliver) - звідси шрифти з кирилицею
  Плата: ESP32S3 Dev Module, PSRAM "OPI PSRAM", Flash 8MB (див. firmware/README.md).

  ПРОТОКОЛ (рядки тексту, UTF-8, '\n' в кінці)

  ESP -> ПК:
    HELLO                    увімкнувся / чекаю ПК
    START <складн 1-5> <швидк> <підказки 0-5> <R|B>   ГРАТИ ЧЕРВОНИМИ/ЧОРНИМИ, напр. "START 3 20 3 R"
    PAUSE / RESUME           пауза / продовжити
    STOP                     завершити партію (повернутись у меню)

  ПК -> ESP:
    READY                    play.py запущено й чекає ГРАТИ
    THINK                    рушій думає над ходом руки
    ROBOT <uci> <фігура> <взяття 0/1>   рука ходить, напр. "ROBOT h9g7 n 0"
    HUMAN <uci|-> <фігура|-> <0/1>      хід людини + рекомендований хід ("-" якщо підказки вимкнено)
    DONE <uci>               хід людини розпізнано
    MSG <текст>              повідомлення (наприклад «Поправте фігури: e7»)
    OVER <WIN|LOSE> <півходів> <текст>  кінець партії (WIN = перемогла людина)
    ABORTED                  партію перервано, назад у меню
    BYE                      play.py завершився
*/
// U8g2 обов'язково перед Arduino_GFX, інакше не буде шрифтів з кирилицею
#include <U8g2lib.h>
#include <Arduino_GFX_Library.h>
#include <Wire.h>
#include <Preferences.h>

#define PANEL_CFG 2

#define PIN_TFT_MOSI 20
#define PIN_TFT_SCK  21
#define PIN_TFT_DC   0
#define PIN_TFT_CS   GFX_NOT_DEFINED
#define PIN_TFT_RST  GFX_NOT_DEFINED
// Підсвітка світить при LOW: BL на GND або не підключати (-1), або номер GPIO
#define PIN_TFT_BL   -1
#define PIN_TOUCH_SDA 2
#define PIN_TOUCH_SCL 1
#define SPI_HZ 20000000

#define ROTATION 1
#define TOUCH_FLIP_X 0
#define TOUCH_FLIP_Y 0
#define TOUCH_DEBUG  0

#define PANEL_W 240
#define PANEL_H 320
#define W 320
#define H 240

Arduino_DataBus *bus = new Arduino_ESP32SPI(PIN_TFT_DC, PIN_TFT_CS, PIN_TFT_SCK, PIN_TFT_MOSI, GFX_NOT_DEFINED);
#if PANEL_CFG == 2
Arduino_GFX *gfx = new Arduino_ST7789(bus, PIN_TFT_RST, ROTATION, true, PANEL_W, PANEL_H);
#else
Arduino_GFX *gfx = new Arduino_ST7789(bus, PIN_TFT_RST, ROTATION, false, PANEL_W, PANEL_H);
#endif

#if PANEL_CFG == 2
#define C(r, g, b) ((uint16_t)((((r) & 0xF8) << 8) | (((g) & 0xFC) << 3) | ((b) >> 3)))
#else
#define C(r, g, b) ((uint16_t)((((b) & 0xF8) << 8) | (((g) & 0xFC) << 3) | ((r) >> 3)))
#endif
const uint16_t COL_BG     = C(18, 20, 28);
const uint16_t COL_PANEL  = C(40, 44, 58);
const uint16_t COL_TEXT   = C(235, 235, 240);
const uint16_t COL_DIM    = C(150, 155, 170);
const uint16_t COL_GREEN  = C(40, 170, 90);
const uint16_t COL_ORANGE = C(230, 120, 30);
const uint16_t COL_BLUE   = C(50, 110, 210);
const uint16_t COL_RED    = C(200, 50, 50);
const uint16_t COL_BTN    = C(200, 40, 40);
const uint16_t COL_BTN2   = C(130, 20, 20);
const uint16_t COL_YELLOW = C(220, 180, 40);
const uint16_t COL_GRAY   = C(90, 95, 110);
const uint16_t COL_BLACK  = C(0, 0, 0);

#define F_SMALL u8g2_font_7x13_t_cyrillic
#define F_MID   u8g2_font_9x15_t_cyrillic
#define F_BIG   u8g2_font_10x20_t_cyrillic
#define F_HUGE  u8g2_font_inb46_mr

Preferences prefs;
int setDiff = 3;
int setSpeed = 20;
int setHint = 3;

const char *LEVEL_NAMES[] = {"Немає", "Новачок", "Легко", "Середньо", "Сильно", "Майстер"};

enum Screen { SCR_MENU, SCR_GAME, SCR_OVER };
enum Mode { M_WAIT, M_THINK, M_ROBOT, M_HUMAN };
Screen screen = SCR_MENU;
Mode mode = M_WAIT;
bool pcReady = false;
bool paused = false;
uint32_t stopArmedAt = 0;
uint32_t lastHello = 0;

String moveUci;
char movePiece = '-';
bool moveCapture = false;
bool humanRed = true;
String message;
bool humanWon = false;
int plies = 0;

struct Btn { int16_t x, y, w, h; };
const Btn B_DIFF_MINUS = {6, 48, 44, 38},   B_DIFF_PLUS = {170, 48, 44, 38};
const Btn B_SPD_MINUS  = {6, 112, 44, 38},  B_SPD_PLUS  = {170, 112, 44, 38};
const Btn B_HINT_MINUS = {6, 176, 44, 38},  B_HINT_PLUS = {170, 176, 44, 38};
const Btn B_PLAY_RED   = {222, 30, 92, 96};
const Btn B_PLAY_BLACK = {222, 134, 92, 96};
const Btn B_PAUSE      = {236, 28, 78, 44};
const Btn B_STOP       = {70, 170, 180, 50};
const Btn B_NEW        = {8, 192, 304, 42};

bool hit(const Btn &b, int x, int y) { return x >= b.x && x < b.x + b.w && y >= b.y && y < b.y + b.h; }

void textCentered(const char *s, int cx, int baseline, const uint8_t *font, uint16_t color) {
  gfx->setFont(font);
  int16_t x1, y1; uint16_t w, h;
  gfx->getTextBounds(s, 0, baseline, &x1, &y1, &w, &h);
  gfx->setTextColor(color);
  gfx->setCursor(cx - (int)w / 2 - x1, baseline);
  gfx->print(s);
}

void textAt(const char *s, int x, int baseline, const uint8_t *font, uint16_t color) {
  gfx->setFont(font);
  gfx->setTextColor(color);
  gfx->setCursor(x, baseline);
  gfx->print(s);
}

void button(const Btn &b, const char *label, uint16_t bg, uint16_t fg = COL_TEXT, const uint8_t *font = F_BIG) {
  gfx->fillRoundRect(b.x, b.y, b.w, b.h, 8, bg);
  textCentered(label, b.x + b.w / 2, b.y + b.h / 2 + 7, font, fg);
}

int utf8Len(const String &s) {
  int n = 0;
  for (size_t i = 0; i < s.length(); i++) if (((uint8_t)s[i] & 0xC0) != 0x80) n++;
  return n;
}

void wrapText(const String &txt, int x, int y, int maxChars, int lineH, int maxLines, const uint8_t *font, uint16_t color) {
  String rest = txt, line;
  int lines = 0;
  while (rest.length() && lines < maxLines) {
    int sp = rest.indexOf(' ');
    String word = sp < 0 ? rest : rest.substring(0, sp);
    rest = sp < 0 ? "" : rest.substring(sp + 1);
    String candidate = line.length() ? line + " " + word : word;
    if (utf8Len(candidate) <= maxChars || !line.length()) {
      line = candidate;
    } else {
      textAt(line.c_str(), x, y + lines * lineH, font, color);
      lines++;
      line = word;
    }
  }
  if (line.length() && lines < maxLines) textAt(line.c_str(), x, y + lines * lineH, font, color);
}

const char *pieceName(char p) {
  switch (tolower(p)) {
    case 'k': return "Генерал";
    case 'a': return "Радник";
    case 'b': return "Слон";
    case 'n': return "Кінь";
    case 'r': return "Колісниця";
    case 'c': return "Гармата";
    case 'p': return "Солдат";
  }
  return "";
}

String prettyMove(const String &uci) {
  if (uci.length() != 4) return uci;
  return uci.substring(0, 2) + "-" + uci.substring(2);
}

void drawSettingRow(int y, const char *label, const String &value, bool canMinus, bool canPlus,
                    const Btn &minus, const Btn &plus) {
  gfx->fillRect(0, y, 218, 62, COL_BG);
  textAt(label, 8, y + 14, F_MID, COL_DIM);
  button(minus, "-", canMinus ? COL_BTN : COL_GRAY);
  button(plus, "+", canPlus ? COL_BTN : COL_GRAY);
  gfx->fillRoundRect(54, minus.y, 112, minus.h, 6, COL_PANEL);
  textCentered(value.c_str(), 110, minus.y + 26, F_BIG, COL_TEXT);
}

void drawMenuStatus() {
  gfx->fillRect(0, 218, 218, 22, COL_BG);
  if (pcReady) textCentered("ПК на зв'язку", 110, 233, F_SMALL, COL_GREEN);
  else if (message.length()) textCentered(message.c_str(), 110, 233, F_SMALL, COL_ORANGE);
  else textCentered("Чекаю ПК (play.py --display)", 110, 233, F_SMALL, COL_ORANGE);
}

String levelText(int lvl) { return String(lvl) + " " + LEVEL_NAMES[lvl]; }

void button2(const Btn &b, const char *l1, const char *l2, uint16_t bg, uint16_t fg, uint16_t outline) {
  gfx->fillRoundRect(b.x, b.y, b.w, b.h, 8, bg);
  if (outline != bg) {
    gfx->drawRoundRect(b.x, b.y, b.w, b.h, 8, outline);
    gfx->drawRoundRect(b.x + 1, b.y + 1, b.w - 2, b.h - 2, 7, outline);
  }
  textCentered(l1, b.x + b.w / 2, b.y + b.h / 2 - 4, F_BIG, fg);
  textCentered(l2, b.x + b.w / 2, b.y + b.h / 2 + 18, F_MID, fg);
}

void drawPlayButtons() {
  gfx->fillRect(218, 26, W - 218, H - 26, COL_BG);
  if (pcReady) {
    button2(B_PLAY_RED, "ГРАТИ", "ЧЕРВОНИМИ", COL_BTN, COL_TEXT, COL_BTN);
    button2(B_PLAY_BLACK, "ГРАТИ", "ЧОРНИМИ", COL_BLACK, COL_TEXT, COL_DIM);
  } else {
    button2(B_PLAY_RED, "ГРАТИ", "ЧЕРВОНИМИ", COL_GRAY, COL_DIM, COL_GRAY);
    button2(B_PLAY_BLACK, "ГРАТИ", "ЧОРНИМИ", COL_GRAY, COL_DIM, COL_GRAY);
  }
}

void drawMenu() {
  gfx->fillScreen(COL_BG);
  gfx->fillRect(0, 0, W, 24, COL_PANEL);
  textCentered("СЯНЦІ: людина проти руки", W / 2, 18, F_MID, COL_TEXT);

  drawSettingRow(28, "Складність руки", levelText(setDiff),
                 setDiff > 1, setDiff < 5, B_DIFF_MINUS, B_DIFF_PLUS);
  drawSettingRow(92, "Швидкість руки", String(setSpeed) + " %",
                 setSpeed > 10, setSpeed < 100, B_SPD_MINUS, B_SPD_PLUS);
  drawSettingRow(156, "Підказки людині", levelText(setHint),
                 setHint > 0, setHint < 5, B_HINT_MINUS, B_HINT_PLUS);
  drawMenuStatus();
  drawPlayButtons();
}

void drawTopRow() {
  const char *title = "ЗАЧЕКАЙТЕ...";
  uint16_t col = COL_GRAY;
  if (mode == M_THINK) { title = "РУКА ДУМАЄ..."; col = COL_BLUE; }
  if (mode == M_ROBOT) { title = "ХОДИТЬ РУКА";   col = COL_ORANGE; }
  if (mode == M_HUMAN) { title = "ВАШ ХІД";       col = COL_GREEN; }
  if (paused)          { title = "ПАУЗА";         col = COL_GRAY; }
  gfx->fillRect(0, 26, W, 50, COL_BG);
  gfx->fillRoundRect(6, 28, 224, 44, 10, col);
  textCentered(title, 118, 57, F_BIG, COL_TEXT);
  button(B_PAUSE, paused ? "ДАЛІ" : "ПАУЗА", COL_BTN);
}

void drawMainArea() {
  gfx->fillRoundRect(6, 78, W - 12, H - 82, 10, COL_PANEL);
  const int cx = W / 2;

  if (paused) {
    textCentered("Гру зупинено", cx, 108, F_BIG, COL_TEXT);
    textCentered("Рука стане після поточного руху.", cx, 134, F_MID, COL_DIM);
    textCentered("ДАЛІ - продовжити, СТОП - у меню", cx, 156, F_MID, COL_DIM);
    gfx->fillRoundRect(B_STOP.x, B_STOP.y, B_STOP.w, B_STOP.h, 8, COL_BTN2);
    textCentered(stopArmedAt ? "ТОЧНО? ЩЕ РАЗ" : "СТОП", B_STOP.x + B_STOP.w / 2, B_STOP.y + 33, F_BIG, COL_TEXT);
    return;
  }

  bool showMove = moveUci.length() && (mode == M_ROBOT || mode == M_HUMAN);
  if (mode == M_THINK) {
    textCentered("Рушій шукає хід...", cx, 165, F_BIG, COL_DIM);
  } else if (mode == M_HUMAN && !showMove) {
    textCentered("Підказки вимкнено", cx, 120, F_BIG, COL_DIM);
    textCentered("Зробіть свій хід", cx, 165, F_BIG, COL_TEXT);
  } else if (showMove) {
    textCentered(mode == M_ROBOT ? "Хід руки:" : "Рекомендований хід:", cx, 104, F_BIG, COL_DIM);
    textCentered(prettyMove(moveUci).c_str(), cx, 166, F_HUGE, COL_TEXT);
    String sub = pieceName(movePiece);
    if (moveCapture) sub += sub.length() ? ", взяття" : "Взяття";
    textCentered(sub.c_str(), cx, 200, F_BIG, moveCapture ? COL_RED : COL_TEXT);
  }
  if (message.length()) {
    gfx->fillRect(10, 210, W - 20, 26, COL_PANEL);
    wrapText(message, 12, 228, 42, 14, 1, F_SMALL, COL_YELLOW);
  }
}

void drawGame() {
  gfx->fillScreen(COL_BG);
  gfx->fillRect(0, 0, W, 22, COL_PANEL);
  String top = String("Ви: ") + (humanRed ? "червоні" : "чорні") + "   Рука: " + setDiff +
               "   Підказки: " + setHint + "   " + setSpeed + "%";
  textCentered(top.c_str(), W / 2, 16, F_SMALL, COL_DIM);
  drawTopRow();
  drawMainArea();
}

void drawOver() {
  gfx->fillScreen(COL_BG);
  gfx->fillRoundRect(6, 16, W - 12, 64, 12, humanWon ? COL_GREEN : COL_ORANGE);
  textCentered(humanWon ? "ВИ ПЕРЕМОГЛИ!" : "ПЕРЕМОГЛА РУКА", W / 2, 55, F_BIG, COL_TEXT);
  String s = String("Півходів у партії: ") + plies;
  textCentered(s.c_str(), W / 2, 108, F_MID, COL_DIM);
  if (message.length()) wrapText(message, 8, 134, 43, 16, 3, F_SMALL, COL_DIM);
  button(B_NEW, "НОВА ГРА", COL_BTN);
}

void redraw() {
  if (screen == SCR_MENU) drawMenu();
  else if (screen == SCR_GAME) drawGame();
  else drawOver();
}

void sendStart() {
  Serial.printf("START %d %d %d %c\n", setDiff, setSpeed, setHint, humanRed ? 'R' : 'B');
}

void goMenu() {
  screen = SCR_MENU;
  paused = false;
  stopArmedAt = 0;
  message = "";
  redraw();
}

void handleLine(String line) {
  line.trim();
  if (!line.length()) return;
  int sp = line.indexOf(' ');
  String cmd = sp < 0 ? line : line.substring(0, sp);
  String arg = sp < 0 ? "" : line.substring(sp + 1);

  if (cmd == "READY") {
    bool was = pcReady;
    pcReady = true;
    if (screen == SCR_GAME) { goMenu(); return; }
    if (screen == SCR_MENU && !was) { message = ""; drawMenuStatus(); drawPlayButtons(); }
  } else if (cmd == "BYE") {
    pcReady = false;
    if (screen != SCR_MENU) goMenu(); else { drawMenuStatus(); drawPlayButtons(); }
  } else if (cmd == "THINK") {
    mode = M_THINK; moveUci = ""; message = "";
    if (screen == SCR_GAME) drawGame();
  } else if (cmd == "ROBOT" || cmd == "HUMAN") {
    char u[8] = "", p[4] = "-"; int cap = 0;
    sscanf(arg.c_str(), "%7s %3s %d", u, p, &cap);
    mode = cmd == "ROBOT" ? M_ROBOT : M_HUMAN;
    moveUci = strcmp(u, "-") == 0 ? "" : String(u);
    movePiece = p[0];
    moveCapture = cap != 0;
    message = "";
    if (screen == SCR_GAME) drawGame();
  } else if (cmd == "DONE") {
  } else if (cmd == "MSG") {
    message = arg;
    if (screen == SCR_GAME) drawMainArea();
    else if (screen == SCR_MENU) drawMenuStatus();
  } else if (cmd == "OVER") {
    char who[8] = ""; int n = 0;
    sscanf(arg.c_str(), "%7s %d", who, &n);
    humanWon = strcmp(who, "WIN") == 0;
    plies = n;
    int sp2 = arg.indexOf(' ', arg.indexOf(' ') + 1);
    message = sp2 > 0 ? arg.substring(sp2 + 1) : "";
    paused = false;
    screen = SCR_OVER;
    redraw();
  } else if (cmd == "ABORTED") {
    goMenu();
  }
}

String rx;
void pollSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') { handleLine(rx); rx = ""; }
    else if (c != '\r' && rx.length() < 300) rx += c;
  }
}

bool readTouch(int &x, int &y) {
  Wire.beginTransmission(0x38);
  Wire.write(0x02);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint16_t)0x38, (size_t)5, true) != 5) return false;
  uint8_t td = Wire.read(), xh = Wire.read(), xl = Wire.read(), yh = Wire.read(), yl = Wire.read();
  int n = td & 0x0F;
  if (n < 1 || n > 2) return false;
  int rx = ((xh & 0x0F) << 8) | xl;
  int ry = ((yh & 0x0F) << 8) | yl;
#if ROTATION == 1
  x = ry;             y = PANEL_W - 1 - rx;
#elif ROTATION == 3
  x = PANEL_H - 1 - ry; y = rx;
#else
  x = rx;             y = ry;
#endif
  if (TOUCH_FLIP_X) x = W - 1 - x;
  if (TOUCH_FLIP_Y) y = H - 1 - y;
  return x >= 0 && x < W && y >= 0 && y < H;
}

void saveSettings() {
  prefs.putInt("diff", setDiff);
  prefs.putInt("speed", setSpeed);
  prefs.putInt("hint", setHint);
}

void onTap(int x, int y) {
#if TOUCH_DEBUG
  gfx->fillCircle(x, y, 4, COL_RED);
  Serial.printf("# tap %d %d\n", x, y);
#endif
  if (screen == SCR_MENU) {
    bool changed = true;
    if      (hit(B_DIFF_MINUS, x, y) && setDiff > 1)  setDiff--;
    else if (hit(B_DIFF_PLUS, x, y)  && setDiff < 5)  setDiff++;
    else if (hit(B_SPD_MINUS, x, y)  && setSpeed > 10)  setSpeed -= 10;
    else if (hit(B_SPD_PLUS, x, y)   && setSpeed < 100) setSpeed += 10;
    else if (hit(B_HINT_MINUS, x, y) && setHint > 0)  setHint--;
    else if (hit(B_HINT_PLUS, x, y)  && setHint < 5)  setHint++;
    else changed = false;
    if (changed) { saveSettings(); drawMenu(); return; }
    bool red = hit(B_PLAY_RED, x, y), black = hit(B_PLAY_BLACK, x, y);
    if (red || black) {
      if (!pcReady) { message = "Немає зв'язку з ПК"; drawMenuStatus(); return; }
      humanRed = red;
      screen = SCR_GAME; mode = M_WAIT; paused = false; moveUci = ""; message = "";
      sendStart();
      redraw();
    }
  } else if (screen == SCR_GAME) {
    if (hit(B_PAUSE, x, y)) {
      paused = !paused; stopArmedAt = 0;
      Serial.println(paused ? "PAUSE" : "RESUME");
      drawTopRow();
      drawMainArea();
    } else if (paused && hit(B_STOP, x, y)) {
      if (stopArmedAt == 0) { stopArmedAt = millis(); drawMainArea(); }
      else { Serial.println("STOP"); message = "Завершую партію..."; stopArmedAt = 0; drawMainArea(); }
    }
  } else if (screen == SCR_OVER) {
    if (hit(B_NEW, x, y)) goMenu();
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(10);

  prefs.begin("xiangqi", false);
  setDiff  = constrain(prefs.getInt("diff", 3), 1, 5);
  setSpeed = constrain(prefs.getInt("speed", 20), 10, 100);
  setHint  = constrain(prefs.getInt("hint", 3), 0, 5);

  if (!gfx->begin(SPI_HZ)) Serial.println("# gfx->begin() failed");
  if (PIN_TFT_BL >= 0) { pinMode(PIN_TFT_BL, OUTPUT); digitalWrite(PIN_TFT_BL, LOW); }
  gfx->setUTF8Print(true);

  Wire.begin(PIN_TOUCH_SDA, PIN_TOUCH_SCL, 400000);

  redraw();
  Serial.println("HELLO");
}

void loop() {
  pollSerial();

  if (!pcReady && millis() - lastHello > 2000) {
    lastHello = millis();
    Serial.println("HELLO");
  }

  if (stopArmedAt && millis() - stopArmedAt > 3000) {
    stopArmedAt = 0;
    if (screen == SCR_GAME && paused) drawMainArea();
  }

  static bool wasDown = false;
  static uint32_t lastTap = 0;
  int x, y;
  bool down = readTouch(x, y);
  if (down && !wasDown && millis() - lastTap > 250) {
    lastTap = millis();
    onTap(x, y);
  }
  wasDown = down;
  delay(15);
}
