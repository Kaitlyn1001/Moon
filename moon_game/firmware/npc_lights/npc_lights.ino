// NPC lights for "Who Stole the Moon?" — Adafruit Feather ESP32 V2 with three plain LEDs, each through its own
// 470 ohm resistor to GND. While a resident speaks, the game sends their voice loudness and their LED flickers
// with it (PWM brightness); silent = off.
//
//   Ben  -> GPIO27 (blue)     Iris -> GPIO32 (red)     Nora -> GPIO33 (yellow)
//
// On power-up all three are off and a TEST loop runs: Ben 2 s, Iris 2 s, Nora 2 s, all three 3 s, all off 2 s,
// repeat. The game turns it off as soon as it connects (any NPC / NPCL command stops the test loop).
//
// Serial line protocol, 115200 baud, one command per line:
//   ID?                  -> ID:npc-lights
//   INFO?                -> OK INFO npc-lights ben=27 iris=32 nora=33
//   NPCL <who> <0-100>   brightness, e.g. NPCL BEN 70 (no reply: about 11 a second while someone speaks)
//   NPC <who> <0|1>      full on / off       who = BEN | IRIS | NORA | ALL   (no reply)
//   NPC OFF              all off
//   TEST ON / TEST OFF   start / stop the test loop (TEST OFF also turns everything off)

const char* BOARD_ID = "npc-lights";   // NOT esp32-N: those names belong to the four partner bots
const int N = 3;
const int PINS[N] = {27, 32, 33};
const char* NAMES[N] = {"BEN", "IRIS", "NORA"};

bool testMode = true;
int testStep = -1;
unsigned long stepStart = 0;
const unsigned long STEP_MS[5] = {2000, 2000, 2000, 3000, 2000};   // Ben, Iris, Nora, all, off
String line;

void setLevel(int i, int pct) {            // 0-100 -> PWM, squared so low levels still look dim, not half-on
  pct = constrain(pct, 0, 100);
  analogWrite(PINS[i], (pct * pct * 255) / 10000);
}

void setAll(int pct) {
  for (int i = 0; i < N; i++) setLevel(i, pct);
}

void showStep(int s) {
  setAll(0);
  if (s < 3) setLevel(s, 100);
  else if (s == 3) setAll(100);
}

// "BEN 70" -> applies to the named light(s)
void apply(String args, bool percent) {
  int sp = args.indexOf(' ');
  String who = sp > 0 ? args.substring(0, sp) : args;
  int v = sp > 0 ? args.substring(sp + 1).toInt() : 0;
  int pct = percent ? v : (v == 1 ? 100 : 0);
  if (who == "ALL") setAll(pct);
  for (int i = 0; i < N; i++)
    if (who == NAMES[i]) setLevel(i, pct);
}

void handle(String cmd) {
  cmd.trim();
  cmd.toUpperCase();
  if (cmd == "ID?") { Serial.print("ID:"); Serial.println(BOARD_ID); }
  else if (cmd == "INFO?") Serial.println("OK INFO npc-lights ben=27 iris=32 nora=33");
  else if (cmd == "TEST ON") { testMode = true; testStep = -1; Serial.println("OK TEST ON"); }
  else if (cmd == "TEST OFF") { testMode = false; setAll(0); Serial.println("OK TEST OFF"); }
  else if (cmd == "NPC OFF") { testMode = false; setAll(0); }
  else if (cmd.startsWith("NPCL ")) { testMode = false; apply(cmd.substring(5), true); }
  else if (cmd.startsWith("NPC ")) { testMode = false; apply(cmd.substring(4), false); }
  else if (cmd.length()) Serial.println("ERR:unknown command");
}

void setup() {
  for (int i = 0; i < N; i++) { pinMode(PINS[i], OUTPUT); digitalWrite(PINS[i], LOW); }
  setAll(0);
  Serial.begin(115200);
  delay(200);
  Serial.print("READY:"); Serial.println(BOARD_ID);
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') { if (line.length()) handle(line); line = ""; }
    else if (line.length() < 60) line += c;
  }
  if (testMode) {
    unsigned long now = millis();
    if (testStep < 0 || now - stepStart >= STEP_MS[testStep]) {
      testStep = (testStep + 1) % 5;
      stepStart = now;
      showStep(testStep);
    }
  }
}
