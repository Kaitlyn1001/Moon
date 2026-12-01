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
//
// Five place lights (2026-11-25): one plain LED per place (Bakery, Bell Tower, Repair Shop, Garden, Theater) on
// pins chosen in the Bot console (the game sends them on connect, so rewiring needs no new upload):
//   PLACEPINS b,t,r,g,h   the five pins in that order, -1 = none (reply OK PLACEPINS)
//   PLACES 10110          which of the five are on, same order (no reply)
//   PLACEPULSE <0-4>      that place's LED fades in and out once (~1.6 s), then back to its PLACES state; the
//                         opening uses it while the narrator names each place (no reply)
//   PINTEST <pin>         light one pin for 2 s to find which LED it is (reply OK PINTEST <pin>; only the
//                         pins in TEST_OK, never 27 / 32 / 33)

const char* BOARD_ID = "npc-lights";   // NOT esp32-N: those names belong to the four partner bots
const int NP = 5;
int placePins[NP] = {-1, -1, -1, -1, -1};
const int TEST_OK[] = {4, 5, 7, 8, 12, 13, 14, 15, 19, 20, 21, 22, 25, 26};   // Feather V2 output pins
int testPin = -1;
unsigned long testPinUntil = 0;
bool placeOn[NP] = {false, false, false, false, false};
unsigned long pulseStart[NP] = {0, 0, 0, 0, 0};
bool pulsing[NP] = {false, false, false, false, false};
const unsigned long PULSE_IN = 600, PULSE_HOLD = 300, PULSE_OUT = 700;

// Place LEDs always go through PWM (analogWrite), so on/off and the fades never fight over the pin
void placeWrite(int i, int pct) {
  if (placePins[i] < 0) return;
  pct = constrain(pct, 0, 100);
  analogWrite(placePins[i], (pct * pct * 255) / 10000);
}

bool pinAllowed(int p) {
  for (int q : TEST_OK) if (q == p) return true;
  return false;
}

void setPlaces(String bits) {
  for (int i = 0; i < NP; i++) {
    placeOn[i] = i < (int)bits.length() && bits[i] == '1';
    if (!pulsing[i]) placeWrite(i, placeOn[i] ? 100 : 0);
  }
}

void updatePulses() {
  unsigned long now = millis();
  for (int i = 0; i < NP; i++) {
    if (!pulsing[i]) continue;
    unsigned long t = now - pulseStart[i];
    int pct;
    if (t < PULSE_IN) pct = (int)(t * 100 / PULSE_IN);
    else if (t < PULSE_IN + PULSE_HOLD) pct = 100;
    else if (t < PULSE_IN + PULSE_HOLD + PULSE_OUT) pct = 100 - (int)((t - PULSE_IN - PULSE_HOLD) * 100 / PULSE_OUT);
    else { pulsing[i] = false; placeWrite(i, placeOn[i] ? 100 : 0); continue; }
    if (placeOn[i]) pct = 100;                   // a searched place stays fully lit
    placeWrite(i, pct);
  }
}

void setPlacePins(String list) {
  for (int i = 0; i < NP; i++) { placeWrite(i, 0); pulsing[i] = false; }
  for (int i = 0; i < NP; i++) {
    int comma = list.indexOf(',');
    String part = comma >= 0 ? list.substring(0, comma) : list;
    list = comma >= 0 ? list.substring(comma + 1) : "";
    int p = part.length() ? part.toInt() : -1;
    placePins[i] = pinAllowed(p) ? p : -1;
    if (placePins[i] >= 0) { pinMode(placePins[i], OUTPUT); placeWrite(i, placeOn[i] ? 100 : 0); }
  }
}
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
  else if (cmd.startsWith("PLACEPINS ")) { setPlacePins(cmd.substring(10)); Serial.println("OK PLACEPINS"); }
  else if (cmd.startsWith("PLACES ")) setPlaces(cmd.substring(7));
  else if (cmd.startsWith("PLACEPULSE ")) {
    int i = cmd.substring(11).toInt();
    if (i >= 0 && i < NP && placePins[i] >= 0) { pulsing[i] = true; pulseStart[i] = millis(); }
  }
  else if (cmd.startsWith("PINTEST ")) {
    int p = cmd.substring(8).toInt();
    if (!pinAllowed(p)) Serial.println("ERR:pin not allowed");
    else {
      if (testPin >= 0) analogWrite(testPin, 0);
      pinMode(p, OUTPUT); analogWrite(p, 255);
      testPin = p; testPinUntil = millis() + 2000;
      Serial.print("OK PINTEST "); Serial.println(p);
    }
  }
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
  if (testPin >= 0 && millis() > testPinUntil) {
    bool isPlace = false;                       // a pin that is also a place light goes back to its place state
    for (int i = 0; i < NP; i++) if (placePins[i] == testPin) { isPlace = true; placeWrite(i, placeOn[i] ? 100 : 0); }
    if (!isPlace) analogWrite(testPin, 0);
    testPin = -1;
  }
  updatePulses();
  if (testMode) {
    unsigned long now = millis();
    if (testStep < 0 || now - stepStart >= STEP_MS[testStep]) {
      testStep = (testStep + 1) % 5;
      stepStart = now;
      showStep(testStep);
    }
  }
}
