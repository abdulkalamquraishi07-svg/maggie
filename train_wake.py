"""Teach Maggie her wake word from your voice (about 3 minutes). Run with train_wake_word.bat.

Default: "Hey Maggie" (a custom model trained on this laptop). Run `train_wake.py hey_jarvis` to instead
improve the built-in "Hey Jarvis" for your voice.
"""
import os
import pickle
import socket
import sys
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("GROQ_API_KEY", "x")
from maggie import config, custom_wake, wake  # noqa: E402

RATE = 16000
WORD = (sys.argv[1] if len(sys.argv) > 1 else "hey_maggie").lower()
SAY = WORD.replace("_", " ").title()
OUT = config.ROOT / "voices" / "wake" / WORD
TAKES = 8


def maggie_running() -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 47653))
        return False
    except OSError:
        return True
    finally:
        s.close()


def record(seconds: float) -> np.ndarray:
    audio = sd.rec(int(RATE * seconds), samplerate=RATE, channels=1, dtype="int16")
    sd.wait()
    return audio[:, 0].astype(np.float32)


def save(path: Path, audio: np.ndarray):
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.clip(audio, -32768, 32767).astype(np.int16).tobytes())


def collect():
    print(f"Step 1 of 2: say '{SAY}' {TAKES} times, the way you normally would.")
    print("  Tip: press Enter, then say it straight away. Vary it a little: normal, softer, a bit faster.")
    pos = []
    i = 0
    while len(pos) < TAKES:
        i += 1
        input(f"  [{len(pos) + 1}/{TAKES}] Press Enter, then say '{SAY}'...")
        a = record(2.5)
        level = float(np.abs(a).mean())
        speech = custom_wake.trim(a)
        if level < 40 or len(speech) < RATE * 0.25:
            print(f"        too quiet or too short (level {level:.0f}). Let's try that one again, a bit louder.")
            continue
        print(f"        got it ({len(speech) / RATE:.1f}s, level {level:.0f})")
        save(OUT / f"pos_{len(pos) + 1}.wav", a)
        pos.append(a)

    print("\nStep 2 of 2: talk normally for 20 seconds about anything. Don't say the wake word.")
    print("  For example: what you did today, or read something on your screen aloud.")
    input("  Press Enter to start...")
    print("  recording 20 s...", flush=True)
    talk = record(20)
    print("  now 5 seconds of quiet, please...", flush=True)
    quiet = record(5)
    save(OUT / "talk.wav", talk)
    save(OUT / "quiet.wav", quiet)
    return pos, [talk, quiet]


def train_custom(pos, neg):
    print("\nTraining (2-3 minutes)...", flush=True)
    report = custom_wake.train(pos, neg, word=WORD, log=lambda *a: print(*a, flush=True))
    print(f"\nDone! It recognised '{SAY}' {report['caught'] * 100:.0f}% of the time in testing, and wrongly "
          f"accepted other sounds {report['false_alarms'] * 100:.1f}% of the time.")
    if report["caught"] < 0.8:
        print("That's lower than ideal. Running this again a bit closer to the microphone usually helps.")


def train_verifier(pos, neg):
    """Improve a built-in word (e.g. hey_jarvis) for your voice."""
    from openwakeword.custom_verifier_model import get_reference_clip_features, train_verifier_model
    from openwakeword.model import Model

    print("\nTraining...", flush=True)
    oww = Model(wakeword_models=[WORD], inference_framework="onnx")
    files = sorted(str(p) for p in OUT.glob("pos_*.wav"))
    pos_f = [p for p in (get_reference_clip_features(f, oww, WORD, threshold=0.05, N=5) for f in files) if len(p)]
    if len(pos_f) < 3:
        print("I couldn't hear the wake word clearly in enough recordings. Move closer and try again.")
        return
    neg_f = [n for n in (get_reference_clip_features(str(OUT / f), oww, WORD, threshold=0.0, N=1)
                         for f in ("talk.wav", "quiet.wav")) if len(n)]
    X = np.vstack(pos_f + neg_f)
    y = np.array([1] * sum(len(p) for p in pos_f) + [0] * sum(len(n) for n in neg_f))
    with open(wake.verifier_path(WORD), "wb") as f:
        pickle.dump(train_verifier_model(X, y), f)
    print("Done!")


def main():
    print(f"\n=== Teach Maggie your voice for '{SAY}' ===\n")
    if maggie_running():
        print("Maggie is running. Right-click her and choose 'Quit Maggie' first, then run this again.")
        input("Press Enter to close.")
        return
    pos, neg = collect()
    if WORD in wake.BUILT_IN:
        train_verifier(pos, neg)
    else:
        train_custom(pos, neg)
    print(f"\nStart Maggie again (start_maggie_hidden.vbs) and say '{SAY}'.")
    input("Press Enter to close.")


if __name__ == "__main__":
    main()
