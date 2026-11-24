#!/usr/bin/env python3
"""One-time setup for offline voice input (Vosk speech recognition on this computer).

    python setup_voice.py

Installs the `vosk` Python package and downloads its small English model (about 40 MB) into
models/. After that the game turns the player's speech into text on this computer, with no
online service (Chrome's and Edge's built-in recognition, and ElevenLabs, are not needed).
Restart the game server afterwards.
"""

import os
import subprocess
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = "vosk-model-small-en-us-0.15"
URL = f"https://alphacephei.com/vosk/models/{MODEL}.zip"
DEST = os.path.join(ROOT, "models")


def main():
    try:
        import vosk  # noqa: F401
        print("vosk is already installed.")
    except ImportError:
        print("Installing the vosk package...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "vosk"])
    if os.path.isdir(os.path.join(DEST, MODEL)):
        print(f"The model is already in {DEST}.")
    else:
        os.makedirs(DEST, exist_ok=True)
        zpath = os.path.join(DEST, MODEL + ".zip")
        print(f"Downloading {URL} (about 40 MB)...")
        urllib.request.urlretrieve(URL, zpath)
        print("Unpacking...")
        with zipfile.ZipFile(zpath) as z:
            z.extractall(DEST)
        os.remove(zpath)
    print("Voice input is ready. Restart the game server (start_windows.bat / start.sh).")


if __name__ == "__main__":
    main()
