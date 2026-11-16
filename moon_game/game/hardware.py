"""USB serial bridge for up to four ESP32 Feather V2 bots (same line protocol as the Voicers firmware).

Each board is identified by the name compiled into its firmware ("esp32-1" ... "esp32-4"),
never by USB port order. NFC events go into the very same GameEngine.scan() used by the
simulator. Nothing here changes game state directly.
"""

import glob
import threading
import time

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pragma: no cover
    serial = None
    list_ports = None

BAUD = 115200
REMOVE_GRACE_S = 1.5   # a card must stay away this long to count as lifted (smooths reader flicker)
USB_VIDS = {0x1A86, 0x10C4, 0x303A, 0x239A, 0x0403}   # CH9102/CH340, CP210x, Espressif, Adafruit, FTDI


class Board:
    def __init__(self, port):
        self.port = port
        self.ser = None
        self.device_id = None
        self.info = ""
        self.connected = False
        self.nfc_uid = None
        self.nfc_reader = None       # True/False once known
        self.imu = None              # [ax ay az gx gy gz mx my mz]
        self.imu_ok = None
        self.buttons = {}
        self.last_line = ""
        self.last_seen = 0
        self.synced = False          # first NFC report after connecting is a state sync
        self.held_uid = None         # the card the reader is resting on (after smoothing flicker)
        self.removed_at = None       # when the card last disappeared (pending "lifted")
        self.lines = []              # recent raw lines (debug panel only)
        self.write_lock = threading.Lock()

    def view(self):
        return {"port": self.port, "device_id": self.device_id, "connected": self.connected, "info": self.info,
                "nfc_uid": self.nfc_uid, "nfc_reader": self.nfc_reader, "imu": self.imu, "imu_ok": self.imu_ok,
                "buttons": self.buttons, "last_seen": self.last_seen,
                "recent_lines": self.lines[-12:]}   # raw messages from the board (debugging only)


class HardwareBridge:
    def __init__(self, engine, on_event=None):
        self.engine = engine
        self.on_event = on_event or (lambda e: None)
        self.boards = {}          # port -> Board
        self.paused = False       # True while flashing firmware
        self.stop = False
        self.lock = threading.Lock()
        self.available = serial is not None

    # ------------------------------------------------------------------ discovery
    def candidate_ports(self):
        ports = set()
        if list_ports:
            for p in list_ports.comports():
                if (p.vid in USB_VIDS) or "usbserial" in p.device or "usbmodem" in p.device or "SLAB" in p.device:
                    if p.device.startswith("/dev/cu.") or not p.device.startswith("/dev/tty."):
                        ports.add(p.device)
        for pat in ("/dev/cu.usbserial*", "/dev/cu.usbmodem*", "/dev/cu.SLAB*", "/dev/cu.wchusbserial*"):
            ports.update(glob.glob(pat))
        return sorted(ports)

    def start(self):
        if not self.available:
            return
        threading.Thread(target=self._scan_loop, daemon=True).start()

    def _scan_loop(self):
        while not self.stop:
            if not self.paused:
                for port in self.candidate_ports():
                    with self.lock:
                        if port in self.boards:
                            continue
                        b = Board(port)
                        self.boards[port] = b
                    threading.Thread(target=self._run_board, args=(b,), daemon=True).start()
            time.sleep(2.0)

    def _run_board(self, b):
        try:
            b.ser = serial.Serial(b.port, BAUD, timeout=0.2)
            b.connected = True
            t0 = time.time()
            asked = 0
            buf = b""
            while not self.stop and not self.paused:
                if b.device_id is None and time.time() - t0 > asked * 1.0 and asked < 12:
                    self._write(b, "ID?")
                    asked += 1
                if b.device_id and not b.info and time.time() - t0 > 2:
                    self._write(b, "INFO?")
                    b.info = "?"
                data = b.ser.read(256)
                if not data:
                    continue
                buf += data
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        self._handle_line(b, line)
        except Exception as e:
            b.last_line = f"error: {e}"
        finally:
            was = b.device_id
            b.connected = False
            try:
                if b.ser:
                    b.ser.close()
            except Exception:
                pass
            with self.lock:
                self.boards.pop(b.port, None)
            if was:
                self.on_event({"type": "hw", "event": "disconnected", "device_id": was, "port": b.port})

    # ------------------------------------------------------------------ protocol
    def _handle_line(self, b, line):
        b.last_seen = time.time()
        if not line.startswith("IMU "):
            b.lines.append(line)
            b.lines = b.lines[-40:]
            b.last_line = line
        if line.startswith("READY:") or line.startswith("ID:"):
            # "ID:esp32-1" (Voicers / this game) or "ID:esp32-1 ROLE:keeper" (MossBells firmware):
            # the board name is the first word either way
            rest = line.split(":", 1)[1].strip()
            name = rest.split()[0] if rest else ""
            if name and name != b.device_id:
                b.device_id = name
                b.synced = False
                self.on_event({"type": "hw", "event": "connected", "device_id": name, "port": b.port})
                self._write(b, "INFO?")
            return
        if line.startswith("OK INFO"):
            b.info = line[8:]
            b.nfc_reader = "nfc=0x24" in line
            b.imu_ok = "imu=ok" in line
            return
        if line.startswith("IMU "):
            try:
                b.imu = [float(x) for x in line[4:].split()]
            except ValueError:
                pass
            return
        if line in ("BTN DOWN", "BTN UP", "SPK DOWN", "SPK UP"):
            name, state = line.split()
            b.buttons[name] = state == "DOWN"
            if b.device_id:
                self.on_event({"type": "hw", "event": "button", "device_id": b.device_id, "button": name, "down": state == "DOWN"})
            return
        if line == "NFC MISS":
            b.nfc_reader = False
            b.nfc_uid = None
            return
        if line.startswith("OK NFC "):
            v = line[7:]
            b.nfc_reader = v != "MISS"
            b.nfc_uid = None if v in ("NONE", "MISS") else v
            return
        if line == "NFC NONE":
            b.nfc_reader = True
            b.nfc_uid = None
            if b.device_id:
                # A reader at the edge of a card flickers: card gone / card back several times a
                # second. Only count it as "lifted" if the card stays away for REMOVE_GRACE_S.
                b.removed_at = time.time()
                lifted_uid = b.held_uid
                dev = b.device_id

                def confirm_removed(stamp=b.removed_at):
                    if b.removed_at == stamp and b.nfc_uid is None:
                        b.held_uid = None
                        self.engine.tag_removed(dev)
                        self.on_event({"type": "hw", "event": "nfc", "device_id": dev, "uid": None})
                if lifted_uid:
                    threading.Timer(REMOVE_GRACE_S, confirm_removed).start()
                else:
                    confirm_removed()
            return
        if line.startswith("NFC "):
            uid = line[4:].strip().upper()
            b.nfc_reader = True
            b.nfc_uid = uid
            if b.device_id:
                b.removed_at = None
                if uid == b.held_uid:
                    return          # the same card came back within the grace time: still resting on it
                b.held_uid = uid
                self.on_event({"type": "hw", "event": "nfc", "device_id": b.device_id, "uid": uid})
                source = "hardware" if b.synced else "hardware-sync"
                b.synced = True
                # Same pipeline as the simulator: all rules are checked inside the engine
                threading.Thread(target=self.engine.scan, args=(b.device_id, uid, source), daemon=True).start()
            return

    def _write(self, b, text):
        try:
            with b.write_lock:
                b.ser.write((text + "\n").encode())
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------ commands
    def board_for(self, device_id):
        for b in list(self.boards.values()):
            if b.device_id == device_id and b.connected:
                return b
        return None

    def send(self, device_id, text):
        b = self.board_for(device_id)
        return bool(b) and self._write(b, text)

    def status(self):
        return [b.view() for b in list(self.boards.values())]

    def ring(self, device_id, mode, rgb=(0, 0, 0)):
        return self.send(device_id, f"RING {mode} {rgb[0]} {rgb[1]} {rgb[2]}")

    def level(self, device_id, n):
        return self.send(device_id, f"LEVEL {int(max(0, min(100, n)))}")

    def pause_for_flash(self, on):
        self.paused = on
        if on:
            for b in list(self.boards.values()):
                try:
                    b.ser.close()
                except Exception:
                    pass
            time.sleep(0.5)
