// Who Stole the Moon? bot ↔ Adafruit ESP32 Feather V2 (product 5400)
// Copied from the Voicers firmware (same serial protocol, so boards already flashed with Voicers
// firmware also work). Only change: BOARD_NUM may be 1-4, giving the names esp32-1 ... esp32-4.
//
// Talks over the USB serial port (115200 baud), one line per message.
//
// Commands from the Voicers server, each answered with one line:
//   PING        -> PONG voicers-esp32
//   ID?         -> ID:esp32-1        (the name compiled into this firmware, see BOARD_NUM below)
//   INFO?       -> OK INFO id=esp32-1 nfc=0x24|miss imu=ok|miss pixels=24
//   LED ON      -> OK LED ON        (red LED next to the USB port, pin 13)
//   LED OFF     -> OK LED OFF
//   LED TOGGLE  -> OK LED ON / OK LED OFF
//   BTN?        -> OK BTN DOWN / OK BTN UP   (is the green button held right now?)
//   NFC?        -> OK NFC <tag id in hex> / OK NFC NONE / OK NFC MISS (no reader found)
//   MOUTH 1     -> (no reply) breadboard LED on pin 27 on   — sent many times a second while the
//   MOUTH 0     -> (no reply) breadboard LED on pin 27 off    left bot talks, so it flickers with its mouth
//   RING OFF               -> (no reply) the NeoPixel ring goes dark (no conversation)
//   RING SOLID r g b       -> (no reply) whole ring steady (listening to you; colour preview while dragging)
//   RING BREATHE r g b     -> (no reply) whole ring gently pulsing (waiting for you)
//   RING ROTATE r g b      -> (no reply) a light slowly circling (the bots are thinking)
//   RING TALK r g b        -> (no reply) whole ring in a bot's colour, brighter as its voice gets louder
//   RING SPIN r g b r g b  -> (no reply) two lights, one in each colour, race round twice (Start);
//                             afterwards the ring goes back to whatever mode was asked for meanwhile
//   LEVEL n                -> (no reply) how loud the talking bot is right now, 0-100 (sent many times a second)
//   anything else -> ERR unknown command: ...
//
// Messages the board sends on its own:
//   READY:esp32-1          after it starts up
//   BTN DOWN / BTN UP      when the green breadboard button is pressed / released
//   SPK DOWN / SPK UP      when the speak button (pins 14-15) is pressed / released
//   NFC <tag id> / NFC NONE   when a tag arrives on / leaves the NFC reader
//   IMU ax ay az gx gy gz mx my mz   ten times a second: accelerometer (g), gyroscope (°/s), compass (µT)
//
// Green button wiring: one leg to pin 32, the diagonally opposite leg to GND (no resistor needed;
// the pin's internal pull-up keeps it HIGH until the button pulls it LOW).
// Mouth LED wiring: pin 27 -> LED long leg; LED short leg -> 220 Ω–1 kΩ resistor -> GND.
// NeoPixel ring wiring (Grove 24-LED ring): yellow (SIG) -> pin 33, red (VCC) -> 3V, black -> GND,
// white -> not connected. (At 5V the ring may ignore the ESP32's 3.3V data signal; 3V works.)
// I2C sensors (STEMMA QT, SDA 22 / SCL 20, all on 3.3V), daisy-chained Feather -> LSM9DS1 -> PN532:
//   LSM9DS1 accelerometer/gyro/compass at 0x6B / 0x1E; Elechouse PN532 NFC reader at 0x24, with its
//   switches set to CH1 ON, CH2 OFF (I2C mode). PN532 IRQ and RST are not connected.
// Needs the libraries "Adafruit NeoPixel", "Adafruit PN532" and "Adafruit LSM9DS1 Library".
//
// Upload with the "Flash all code" button on the page, or ./flash.sh, or Arduino IDE (board "Adafruit
// Feather ESP32 V2", Upload Speed 115200). Stop the Voicers server first — it keeps the USB port open
// (the button and flash.sh do that for you).

#include <Wire.h>
#include <Adafruit_NeoPixel.h>
#include <Adafruit_PN532.h>
#include <Adafruit_LSM9DS1.h>

// Which bot this firmware is for: compile with -DBOARD_NUM=1..4. The game binds esp32-N to a bot
// in Settings; the name lives in the firmware, not in the USB port.
#ifndef BOARD_NUM
#define BOARD_NUM 1
#endif
#define STR_(x) #x
#define STR(x) STR_(x)
const char *BOARD_ID = "esp32-" STR(BOARD_NUM);   // esp32-1 ... esp32-4
#ifndef PIXEL_COUNT
#define PIXEL_COUNT 24
#endif

const int LED_PIN = 13;      // "#13" on the silkscreen; LED_BUILTIN on this board
const int BUTTON_PIN = 32;   // "32" on the silkscreen
// Speak button (Robot 2): wired between pins 14 and 15, with 15 held LOW as its ground — Robot 2's
// mini breadboard has no free GND hole left for it
const int SPEAK_PIN = 14;
const int SPEAK_GND_PIN = 15;
const int MOUTH_LED_PIN = 27;   // "27" on the silkscreen
const int STRIP_PIN = 33;       // "33" on the silkscreen
const uint8_t STRIP_BRIGHTNESS = 64;   // ~25%: keeps the ring well within what the board can supply
Adafruit_NeoPixel strip(PIXEL_COUNT, STRIP_PIN, NEO_GRB + NEO_KHZ800);   // NEO_GRBW for an RGBW ring
enum RingMode { RING_OFF, RING_SOLID, RING_BREATHE, RING_ROTATE, RING_TALK };
RingMode ringMode = RING_OFF;
uint8_t ringR = 0, ringG = 0, ringB = 0;          // the mode's colour
uint8_t spinA[3], spinB[3];                       // the two Start colours
bool spinning = false;
unsigned long spinStart = 0, lastRingFrame = 0, modeStart = 0;
float talkTarget = 0, talkLevel = 0;              // voice loudness 0-1: as sent, and smoothed
const int SPIN_LAPS = 2;
const unsigned long SPIN_LAP_MS = 750, ROTATE_LAP_MS = 1800, BREATHE_MS = 2600, RING_FRAME_MS = 20;
const long BAUD = 115200;
const unsigned long DEBOUNCE_MS = 25;

const uint8_t NFC_ADDRESS = 0x24;
const unsigned long NFC_POLL_MS = 150;      // how often to look for a tag
const int NFC_GONE_AFTER = 3;               // looks in a row without the tag before it counts as removed
const unsigned long SENSOR_RETRY_MS = 5000; // a missing reader or IMU is looked for again this often
const unsigned long IMU_EVERY_MS = 100;     // ten IMU readings a second

String line;
bool ledOn = false;
// One debounced button: reports "<name> DOWN" / "<name> UP" only once its pin has held steady
struct Button {
  int pin;
  const char *name;
  bool down;
  int lastReading;
  unsigned long lastChange;
};
Button greenButton = {BUTTON_PIN, "BTN", false, HIGH, 0};
Button speakButton = {SPEAK_PIN, "SPK", false, HIGH, 0};
bool &buttonDown = greenButton.down;

Adafruit_PN532 *nfc = nullptr;
bool nfcReady = false;
String nfcUid = "";            // the tag on the reader right now ("" = none)
int nfcMisses = 0;
unsigned long lastNfcPoll = 0, lastNfcProbe = 0;

Adafruit_LSM9DS1 lsm;
bool imuReady = false;
unsigned long lastImu = 0, lastImuProbe = 0;

void setLed(bool on) {
  ledOn = on;
  digitalWrite(LED_PIN, on ? HIGH : LOW);
  Serial.println(on ? "OK LED ON" : "OK LED OFF");
}

void sendInfo() {
  Serial.print("OK INFO id=");
  Serial.print(BOARD_ID);
  Serial.print(nfcReady ? " nfc=0x24" : " nfc=miss");
  Serial.print(imuReady ? " imu=ok" : " imu=miss");
  Serial.print(" pixels=");
  Serial.println(PIXEL_COUNT);
}

void handle(String cmd) {
  cmd.trim();
  cmd.toUpperCase();
  if (cmd.length() == 0) return;
  if (cmd == "PING")            Serial.println("PONG voicers-esp32");
  else if (cmd == "ID?")        { Serial.print("ID:"); Serial.println(BOARD_ID); }
  else if (cmd == "INFO?")      sendInfo();
  else if (cmd == "LED ON")     setLed(true);
  else if (cmd == "LED OFF")    setLed(false);
  else if (cmd == "LED TOGGLE") setLed(!ledOn);
  else if (cmd == "BTN?")       Serial.println(buttonDown ? "OK BTN DOWN" : "OK BTN UP");
  else if (cmd == "NFC?")       Serial.println(!nfcReady ? "OK NFC MISS" : nfcUid.length() ? "OK NFC " + nfcUid : "OK NFC NONE");
  else if (cmd == "MOUTH 1")    digitalWrite(MOUTH_LED_PIN, HIGH);   // no reply: these come fast
  else if (cmd == "MOUTH 0")    digitalWrite(MOUTH_LED_PIN, LOW);
  else if (cmd.startsWith("RING "))  setRing(cmd.substring(5));   // no reply
  else if (cmd.startsWith("LEVEL ")) talkTarget = constrain(cmd.substring(6).toInt(), 0, 100) / 100.0;
  else                          Serial.println("ERR unknown command: " + cmd);
}

// "SOLID 120 200 255", "SPIN r g b r g b", "OFF", ...: switches what the ring is doing
void setRing(String args) {
  args.trim();
  int sp = args.indexOf(' ');
  String name = sp < 0 ? args : args.substring(0, sp);
  int v[6] = {0, 0, 0, 0, 0, 0};
  if (sp >= 0) sscanf(args.substring(sp + 1).c_str(), "%d %d %d %d %d %d", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]);
  for (int i = 0; i < 6; i++) v[i] = constrain(v[i], 0, 255);
  if (name == "SPIN") {   // an overlay: plays out, then the current mode carries on
    spinA[0] = v[0]; spinA[1] = v[1]; spinA[2] = v[2];
    spinB[0] = v[3]; spinB[1] = v[4]; spinB[2] = v[5];
    spinning = true;
    spinStart = millis();
    return;
  }
  RingMode next = name == "SOLID" ? RING_SOLID : name == "BREATHE" ? RING_BREATHE
                : name == "ROTATE" ? RING_ROTATE : name == "TALK" ? RING_TALK : RING_OFF;
  if (next != ringMode) modeStart = millis();
  if (next == RING_TALK && ringMode != RING_TALK) talkTarget = talkLevel = 0;
  ringMode = next;
  ringR = v[0]; ringG = v[1]; ringB = v[2];
}

uint32_t scaled(uint8_t r, uint8_t g, uint8_t b, float k) {
  k = constrain(k, 0.0f, 1.0f);
  return strip.Color(r * k, g * k, b * k);
}

// One light with a fading tail, its head at `head` (in pixels, may be fractional)
void comet(float head, const uint8_t *c, int tail) {
  for (int i = 0; i < tail; i++) {
    int p = ((int)head - i + PIXEL_COUNT * 4) % PIXEL_COUNT;
    float k = 1.0f - (float)i / tail;
    uint32_t old = strip.getPixelColor(p);
    uint8_t r = max((uint8_t)(c[0] * k * k), (uint8_t)(old >> 16)), g = max((uint8_t)(c[1] * k * k), (uint8_t)(old >> 8)),
            b = max((uint8_t)(c[2] * k * k), (uint8_t)old);
    strip.setPixelColor(p, r, g, b);
  }
}

// Draws the ring's current animation frame, fifty times a second
void renderRing() {
  unsigned long now = millis();
  if (now - lastRingFrame < RING_FRAME_MS) return;
  lastRingFrame = now;
  strip.clear();
  if (spinning) {
    unsigned long t = now - spinStart;
    if (t >= SPIN_LAPS * SPIN_LAP_MS) spinning = false;
    else {
      float head = (float)t / SPIN_LAP_MS * PIXEL_COUNT;
      comet(head, spinA, 9);
      comet(head + PIXEL_COUNT / 2, spinB, 9);
      strip.show();
      return;
    }
  }
  uint8_t c[3] = {ringR, ringG, ringB};
  float phase = (float)((now - modeStart) % BREATHE_MS) / BREATHE_MS;
  switch (ringMode) {
    case RING_OFF: break;
    case RING_SOLID: strip.fill(scaled(ringR, ringG, ringB, 1.0f)); break;
    case RING_BREATHE: strip.fill(scaled(ringR, ringG, ringB, 0.45f + 0.55f * (0.5f - 0.5f * cosf(phase * 2 * PI)))); break;
    case RING_ROTATE:
      strip.fill(scaled(ringR, ringG, ringB, 0.08f));
      comet((float)((now - modeStart) % ROTATE_LAP_MS) / ROTATE_LAP_MS * PIXEL_COUNT, c, 10);
      break;
    case RING_TALK:
      // rises fast with the voice, falls back gently between words
      talkLevel += (talkTarget - talkLevel) * (talkTarget > talkLevel ? 0.6f : 0.15f);
      strip.fill(scaled(ringR, ringG, ringB, 0.35f + 0.65f * talkLevel));
      break;
  }
  strip.show();
}

// Reports a button only once it has held steady for DEBOUNCE_MS, so one press is one event
void watchButton(Button &btn) {
  int reading = digitalRead(btn.pin);
  if (reading != btn.lastReading) {
    btn.lastReading = reading;
    btn.lastChange = millis();
  }
  bool down = (btn.lastReading == LOW);
  if (down != btn.down && millis() - btn.lastChange >= DEBOUNCE_MS) {
    btn.down = down;
    Serial.print(btn.name);
    Serial.println(down ? " DOWN" : " UP");
  }
}

// Whether something answers at this I2C address. The PN532 sleeps until it's spoken to, so the first
// try may only wake it up.
bool i2cPresent(uint8_t address) {
  for (int i = 0; i < 3; i++) {
    Wire.beginTransmission(address);
    if (Wire.endTransmission() == 0) return true;
    delay(20);
  }
  return false;
}

// Finds the PN532 at 0x24 and sets it to look for tags quickly instead of waiting for one
void startNfc() {
  nfcReady = false;
  if (!i2cPresent(NFC_ADDRESS)) return;
  if (!nfc->begin() || nfc->getFirmwareVersion() == 0) return;
  nfc->setPassiveActivationRetries(0x01);   // each look returns right away, tag or not
  // The library doesn't read the reader's reply to that command. Left unread, it makes the PN532 lock up
  // (holding the I2C clock low, which also silences the IMU) on the first look for a tag — so read it here.
  delay(5);
  Wire.requestFrom(NFC_ADDRESS, (uint8_t)10);
  while (Wire.available()) Wire.read();
  nfcReady = true;
}

String toHex(const uint8_t *bytes, uint8_t length) {
  String hex;
  for (uint8_t i = 0; i < length; i++) {
    if (bytes[i] < 0x10) hex += '0';
    hex += String(bytes[i], HEX);
  }
  hex.toUpperCase();
  return hex;
}

// Reports a tag when it arrives, and NFC NONE once it has been gone for a few looks in a row
void watchNfc() {
  if (!nfcReady) {
    if (millis() - lastNfcProbe < SENSOR_RETRY_MS) return;
    lastNfcProbe = millis();
    startNfc();
    if (nfcReady) Serial.println("NFC NONE");   // the reader just appeared: nothing on it yet
    return;
  }
  if (millis() - lastNfcPoll < NFC_POLL_MS) return;
  lastNfcPoll = millis();
  uint8_t uid[10];
  uint8_t length = 0;
  if (nfc->readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &length, 60) && length > 0 && length <= sizeof(uid)) {
    nfcMisses = 0;
    String hex = toHex(uid, length);
    if (hex != nfcUid) {
      nfcUid = hex;
      Serial.println("NFC " + hex);
    }
  } else {
    if (nfcUid.length() && ++nfcMisses >= NFC_GONE_AFTER) {
      nfcUid = "";
      Serial.println("NFC NONE");
    }
    // A reader that stops answering (e.g. it browned out when its radio switched on, and now holds the
    // I2C clock line low) is reported as missing instead of looking like "no tag"
    if (!i2cPresent(NFC_ADDRESS)) {
      nfcReady = false;
      nfcUid = "";
      lastNfcProbe = millis();
      Serial.println("NFC MISS");
    }
  }
}

void startImu() {
  imuReady = lsm.begin();
  if (!imuReady) return;
  lsm.setupAccel(lsm.LSM9DS1_ACCELRANGE_2G);
  lsm.setupMag(lsm.LSM9DS1_MAGGAIN_4GAUSS);
  lsm.setupGyro(lsm.LSM9DS1_GYROSCALE_245DPS);
}

// Sends one IMU line ten times a second: acceleration in g, rotation in °/s, magnetic field in µT
void streamImu() {
  if (!imuReady) {
    if (millis() - lastImuProbe < SENSOR_RETRY_MS) return;
    lastImuProbe = millis();
    startImu();
    return;
  }
  if (millis() - lastImu < IMU_EVERY_MS) return;
  lastImu = millis();
  lsm.read();
  sensors_event_t a, m, g, temp;
  lsm.getEvent(&a, &m, &g, &temp);
  char out[120];
  snprintf(out, sizeof(out), "IMU %.3f %.3f %.3f %.1f %.1f %.1f %.1f %.1f %.1f",
           a.acceleration.x / SENSORS_GRAVITY_STANDARD, a.acceleration.y / SENSORS_GRAVITY_STANDARD,
           a.acceleration.z / SENSORS_GRAVITY_STANDARD,
           g.gyro.x * SENSORS_RADS_TO_DPS, g.gyro.y * SENSORS_RADS_TO_DPS, g.gyro.z * SENSORS_RADS_TO_DPS,
           m.magnetic.x, m.magnetic.y, m.magnetic.z);
  Serial.println(out);
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      handle(line);
      line = "";
    } else if (line.length() < 64) {
      line += c;
    }
  }
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(SPEAK_GND_PIN, OUTPUT);
  digitalWrite(SPEAK_GND_PIN, LOW);
  pinMode(SPEAK_PIN, INPUT_PULLUP);
  pinMode(MOUTH_LED_PIN, OUTPUT);
  digitalWrite(MOUTH_LED_PIN, LOW);
  strip.begin();
  strip.setBrightness(STRIP_BRIGHTNESS);
  strip.show();   // start with every pixel off
  Serial.begin(BAUD);
  Wire.begin();   // SDA 22 / SCL 20, the STEMMA QT port (the board powers it on by itself)
  nfc = new Adafruit_PN532(-1, -1, &Wire);   // I2C; IRQ and RST aren't connected
  startNfc();
  startImu();
  lastNfcProbe = lastImuProbe = millis();
  delay(200);
  Serial.print("READY:");
  Serial.println(BOARD_ID);
}

void loop() {
  readSerial();
  watchButton(greenButton);
  watchButton(speakButton);
  watchNfc();
  readSerial();   // again, so a quick MOUTH command isn't held up by the NFC check
  renderRing();
  streamImu();
}
