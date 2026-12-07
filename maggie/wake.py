"""Wake detection: a spoken wake word (openWakeWord, free and local) plus the hotkey, whichever comes first.
Also used while Maggie is talking, so the wake word or hotkey can interrupt her.
If you trained your voice with train_wake_word.bat, the personal verifier in voices/wake/ is used automatically."""
import threading
import time

import keyboard
import numpy as np
import sounddevice as sd

from . import config

FRAME = 1280  # 80 ms at 16 kHz, what openWakeWord expects
_hotkey = threading.Event()
_hotkey_registered = False
_oww = None
_oww_lock = threading.Lock()
_last_near = [0.0]


def _on_hotkey():
    print("(hotkey pressed)", flush=True)
    _hotkey.set()


def _register_hotkey():
    global _hotkey_registered
    if not _hotkey_registered:
        keyboard.add_hotkey(config.HOTKEY, _on_hotkey)
        _hotkey_registered = True


def trigger():
    """Wake Maggie programmatically (e.g. double-clicking the floating assistant)."""
    _hotkey.set()


BUILT_IN = ("hey_jarvis", "alexa", "hey_mycroft")
_custom = {}  # word -> custom_wake.Detector
_stop = None  # custom_wake.Detector for "stop / ruko / bas / chup", used only while she's busy


def enabled() -> bool:
    return config.WAKE_WORD != "off"


def words() -> list[str]:
    """The wake words actually in use. A custom word (e.g. hey_maggie) needs its trained model;
    until then Maggie falls back to hey_jarvis so she never goes deaf."""
    from . import custom_wake

    out = []
    for w in config.WAKE_WORDS:
        if w in BUILT_IN or custom_wake.exists(w):
            out.append(w)
    return out or ["hey_jarvis"]


def mode() -> str:
    if not enabled():
        return f"press {config.HOTKEY}"
    said = " or ".join(f"'{w.replace('_', ' ')}'" for w in words())
    missing = [w for w in config.WAKE_WORDS if w not in words()]
    note = f" ({', '.join(missing)} not trained yet: run train_wake_word.bat)" if missing else ""
    return f"say {said} or press {config.HOTKEY}{note}"


def verifier_path(word: str | None = None):
    return config.ROOT / "voices" / "wake" / f"{word or 'hey_jarvis'}_verifier.pkl"


def _load_oww():
    """Built-in openWakeWord models (plus the personal verifier if trained) and any custom-trained words."""
    global _oww
    with _oww_lock:
        if _oww is None:
            import openwakeword.utils as u
            from openwakeword.model import Model

            from . import custom_wake

            built = [w for w in words() if w in BUILT_IN]
            kwargs = {"wakeword_models": built or ["hey_jarvis"], "inference_framework": "onnx"}
            u.download_models(model_names=kwargs["wakeword_models"])
            verifiers = {w: str(verifier_path(w)) for w in kwargs["wakeword_models"] if verifier_path(w).exists()}
            if verifiers:
                print("(wake word: using your personal voice model)", flush=True)
                kwargs.update(custom_verifier_models=verifiers, custom_verifier_threshold=0.05)
            _oww = Model(**kwargs) if built else None
            for w in words():
                if w not in BUILT_IN:
                    _custom[w] = custom_wake.Detector(w)
                    print(f"(wake word: '{w.replace('_', ' ')}' custom model loaded)", flush=True)
            global _stop
            if config.STOP_WORDS and custom_wake.exists(custom_wake.STOP_WORD):
                _stop = custom_wake.Detector(custom_wake.STOP_WORD)
                print("(stop words: say 'stop', 'ruko', 'bas karo' or 'chup' while she talks)", flush=True)
            if _oww is None and not _custom:
                _oww = Model(**kwargs)
    return _oww


def _scores(frame) -> dict:
    out = {}
    if _oww is not None:
        out.update(_oww.predict(frame))
    for w, det in _custom.items():
        out[w] = det.score(frame)
    return out


def _reset_all():
    if _oww is not None:
        _oww.reset()
    for det in list(_custom.values()) + ([_stop] if _stop is not None else []):
        det.reset()


class AutoGain:
    """Boost quiet microphones so the wake word model hears a normal speaking level.
    The gain follows the loudest recent sound, so loud speech isn't distorted and silence isn't over-boosted."""

    TARGET = 3000.0  # typical RMS of normal speech for the model

    def __init__(self):
        self.level = 300.0

    def apply(self, frame: np.ndarray) -> np.ndarray:
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2))) + 1.0
        self.level = rms if rms > self.level else self.level * 0.975 + rms * 0.025  # fast rise, slow fall
        gain = min(max(self.TARGET / max(self.level, 60.0), 1.0), config.MIC_MAX_GAIN)
        return np.clip(frame.astype(np.float32) * gain, -32768, 32767).astype(np.int16)


def _listen(stop_when, on_stop_word=None):
    _load_oww()
    _reset_all()
    agc = AutoGain()
    with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=FRAME) as stream:
        while not _hotkey.is_set():
            if stop_when and stop_when():
                return False
            data, _ = stream.read(FRAME)
            frame = agc.apply(data[:, 0])
            if on_stop_word and _stop is not None:
                s = _stop.score(frame)
                if s >= config.STOP_THRESHOLD:
                    print(f"(stop word heard, score {s:.2f})", flush=True)
                    on_stop_word()
                    return False
            scores = _scores(frame)
            word, score = max(scores.items(), key=lambda kv: kv[1])
            # custom words are judged by their own threshold (their scores are on a different scale)
            need = config.CUSTOM_WAKE_THRESHOLD if word in _custom else config.WAKE_THRESHOLD
            if score >= need:
                print(f"(wake word '{word.replace('_', ' ')}' heard, score {score:.2f})", flush=True)
                _reset_all()
                return True
            if score >= need * 0.6 and time.time() - _last_near[0] > 2:
                _last_near[0] = time.time()
                print(f"(wake word almost: '{word}' score {score:.2f}, needs {need})", flush=True)
    return True


def _wait_hotkey(stop_when):
    while not _hotkey.wait(0.1):
        if stop_when and stop_when():
            return False
    return True


def wait_for_wake(stop_when=None, on_stop_word=None) -> bool:
    """Block until the wake word is heard or the hotkey is pressed (returns True),
    or until stop_when() becomes true (returns False).
    With on_stop_word, also listens for "stop / ruko / bas / chup" and calls it (then returns False)."""
    _register_hotkey()
    try:
        if not enabled() and not (on_stop_word and _stop is not None):
            return _wait_hotkey(stop_when)
        try:
            return _listen(stop_when, on_stop_word)
        except Exception as e:  # never lose the hotkey because the wake word failed
            print("wake word error, using hotkey only:", e, flush=True)
            return _wait_hotkey(stop_when)
    finally:
        _hotkey.clear()


def warm_up():
    """Load the wake word model in advance so the first wait starts instantly."""
    if enabled():
        try:
            _load_oww()
        except Exception as e:
            print("wake word model failed to load:", e, flush=True)
