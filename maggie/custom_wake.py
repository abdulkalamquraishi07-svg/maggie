"""A custom wake word ("Hey Maggie") trained on this laptop in a couple of minutes.

openWakeWord ships only a few ready-made words. This trains a small classifier on top of openWakeWord's
speech features (the same features its own models use), from:
  - the user's own recordings of the phrase (most important),
  - Windows voices saying the phrase (Indian-English voices included), for variety,
  - lots of "not the wake word": the user talking, room noise, sound-alikes ("hey baby", "magazine"...)
    and Maggie's own cloned voice saying her name, so she doesn't wake herself up.
"""
import pickle
import random
import time
import wave
from pathlib import Path

import numpy as np

from . import config

RATE = 16000
CLIP = 2 * RATE  # 2 seconds = exactly 16 feature frames
MODEL_DIR = config.ROOT / "voices" / "wake"

POSITIVE_PHRASES = ["Hey Maggie", "Hey, Maggie", "Hey Maggie!", "Hey Maggie?"]
# Sound-alikes, and "Maggie" without "Hey" (she says her own name): practised hardest, at several speeds.
HARD_NEGATIVES = [
    "Maggie", "I'm Maggie", "I'm Maggie, how can I help", "Maggie is ready", "This is Maggie", "Magazine",
    "a magazine", "Maggi noodles", "Hey baby", "Hey maybe", "Hey Maddie", "Hey Mackie", "Hey Margie", "Hey mag",
    "maggot", "Hey Jarvis",
]
NEGATIVE_PHRASES = [
    "Hey Alexa", "Okay Google", "Hey buddy", "Hey man", "Make it happen", "Hey, may I come in",
    "Hey mommy", "Hey money", "Happy Monday", "What's the weather like today", "Open Chrome please",
    "Play some music", "I'm a bit busy right now", "Mujhe gaana sunao", "Aaj mausam kaisa hai", "Kya haal hai",
    "Theek hai, ho gaya", "Sorry, I didn't catch that", "Okay, I won't do that", "One moment",
]


def model_path(word: str) -> Path:
    return MODEL_DIR / f"{word}_custom.pkl"


def exists(word: str) -> bool:
    return model_path(word).exists()


# ---------------------------------------------------------------- audio helpers

def read_wav(path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        if w.getnchannels() == 2:
            a = a.reshape(-1, 2).mean(axis=1)
        if w.getframerate() != RATE:
            n = int(len(a) * RATE / w.getframerate())
            a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
    return a


def trim(a: np.ndarray) -> np.ndarray:
    """Cut the silence around the spoken phrase."""
    if not len(a):
        return a
    env = np.convolve(np.abs(a), np.ones(400) / 400, mode="same")
    thr = max(env.max() * 0.12, 60)
    idx = np.where(env > thr)[0]
    return a[idx[0]:idx[-1] + 1] if len(idx) else a


def place(speech: np.ndarray, end_at: float, noise: np.ndarray | None = None, gain: float = 1.0) -> np.ndarray:
    """Put the phrase into a 2 s window so it ends `end_at` seconds in (the live detector sees the phrase just
    after it was said), on top of optional background noise."""
    out = np.zeros(CLIP, np.float32)
    if noise is not None and len(noise) >= CLIP:
        s = random.randint(0, len(noise) - CLIP)
        out += noise[s:s + CLIP] * random.uniform(0.2, 1.0)
    speech = speech[-int(end_at * RATE):] * gain
    end = int(end_at * RATE)
    out[end - len(speech):end] += speech
    return np.clip(out, -32768, 32767)


def windows(a: np.ndarray, step: float = 0.4):
    for s in range(0, max(1, len(a) - CLIP + 1), int(step * RATE)):
        w = a[s:s + CLIP]
        if len(w) == CLIP:
            yield w


def normalise(a: np.ndarray, target: float = 3000.0) -> np.ndarray:
    rms = float(np.sqrt(np.mean(a ** 2))) + 1e-6
    return a * min(target / rms, 30.0)


def _powershell() -> str:
    """PowerShell 7 sees all Windows voices (incl. the Indian-English ones); 5.1 only sees two."""
    import shutil

    return shutil.which("pwsh") or "powershell"


def sapi_say_many(jobs: list[tuple[str, str, int, Path]]):
    """Windows' built-in text-to-speech for many (text, voice, rate, path) at once, as 16 kHz mono WAVs.
    One PowerShell process for all of them (starting one per clip would take minutes)."""
    import json
    import subprocess
    import tempfile

    todo = [{"t": t, "v": v, "r": r, "p": str(p)} for t, v, r, p in jobs if not Path(p).exists()]
    if not todo:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(todo, f)
        jobs_file = f.name
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
        " [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono);"
        f"$jobs = Get-Content -Raw -Encoding utf8 '{jobs_file}' | ConvertFrom-Json;"
        "foreach ($j in $jobs) { $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        " try { $s.SelectVoice($j.v); $s.Rate = [int]$j.r; $s.SetOutputToWaveFile($j.p, $fmt); $s.Speak($j.t) }"
        " catch {} finally { $s.Dispose() } }"
    )
    subprocess.run([_powershell(), "-NoProfile", "-Command", script], capture_output=True, timeout=900,
                   creationflags=0x08000000)
    Path(jobs_file).unlink(missing_ok=True)


def sapi_voices() -> list[str]:
    import subprocess

    r = subprocess.run([_powershell(), "-NoProfile", "-Command",
                        "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                        ".GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"],
                       capture_output=True, text=True, timeout=60, creationflags=0x08000000)
    return sorted({v.strip() for v in r.stdout.splitlines() if v.strip()})


# ---------------------------------------------------------------- training

def _embed(clips: list[np.ndarray]) -> np.ndarray:
    from openwakeword.utils import AudioFeatures

    feats = AudioFeatures(inference_framework="onnx")
    x = np.stack([np.clip(c, -32768, 32767).astype(np.int16) for c in clips])
    return feats.embed_clips(x, batch_size=64).reshape(len(clips), -1)


def _pitch(a: np.ndarray, factor: float) -> np.ndarray:
    """Higher or lower voice (and a little faster/slower): resample by factor. Makes 6 Windows voices sound
    like many different people, so the model learns the word rather than the voices."""
    n = int(len(a) / factor)
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)


PITCHES = (0.86, 0.93, 1.07, 1.15)


def build_dataset(user_pos: list[np.ndarray], user_neg: list[np.ndarray], synth_dir: Path, log=print,
                  positives=None, hard=None, others=None, extra_neg: list[np.ndarray] = (), augment=False):
    """Return (positive clips, negative clips), each a list of 2 s arrays.
    positives / hard / others are phrase lists for the Windows voices (defaults: the "Hey Maggie" lists);
    extra_neg is more audio that must never trigger (e.g. Maggie's own voice)."""
    positives = positives or POSITIVE_PHRASES[:2]
    hard = HARD_NEGATIVES if hard is None else hard
    others = NEGATIVE_PHRASES if others is None else others
    synth_dir.mkdir(parents=True, exist_ok=True)
    voices = sapi_voices()
    log(f"  making practice audio with {len(voices)} Windows voices (first time takes a minute)...")
    pos_jobs, neg_jobs, hard_jobs = [], [], []
    for vi, v in enumerate(voices):
        for rate in (-2, 0, 2):
            for i, phrase in enumerate(positives):
                pos_jobs.append((phrase, v, rate, synth_dir / f"pos_{vi}_{rate + 2}_{_slug(phrase)}.wav"))
        for phrase in others:
            for rate in ((0,) if len(others) > 25 else (-2, 0, 2)):
                neg_jobs.append((phrase, v, rate, synth_dir / f"neg_{vi}_{rate + 2}_{_slug(phrase)}.wav"))
        for phrase in hard:
            for rate in (-2, 0, 2):
                hard_jobs.append((phrase, v, rate, synth_dir / f"hard_{vi}_{rate + 2}_{_slug(phrase)}.wav"))
    sapi_say_many(pos_jobs + neg_jobs + hard_jobs)
    synth_pos = [trim(read_wav(p)) for *_, p in pos_jobs if Path(p).exists()]
    synth_neg = [read_wav(p) for *_, p in neg_jobs if Path(p).exists()]
    synth_hard = [read_wav(p) for *_, p in hard_jobs if Path(p).exists()]
    if augment:  # same pitch changes for "yes" and "no" examples, so pitch itself means nothing
        synth_pos += [_pitch(a, f) for a in synth_pos for f in PITCHES]
        synth_hard += [_pitch(a, f) for a in synth_hard for f in PITCHES[1:3]]
        user_pos = list(user_pos) + [_pitch(a, f) for a in user_pos for f in PITCHES[1:3]]
    noise = _background(user_neg)

    pos = []
    for sp in [trim(normalise(a)) for a in user_pos]:  # the user's own voice, many variations
        for _ in range(25):
            pos.append(place(sp, random.uniform(1.55, 1.95), noise, random.uniform(0.5, 1.6)))
    for sp in synth_pos:
        for _ in range(3):
            pos.append(place(normalise(sp), random.uniform(1.55, 1.95), noise, random.uniform(0.5, 1.5)))

    neg = []
    for a in user_neg:  # the user talking and the room
        neg += [normalise(w) for w in windows(a, 0.25)]
    for a in synth_neg:  # ordinary sentences
        t = trim(normalise(a))
        for _ in range(3):
            neg.append(place(t, random.uniform(1.0, 1.95), noise, random.uniform(0.5, 1.5)))
    for a in synth_hard:  # "Maggie" without "Hey", and sound-alikes: placed exactly where a real one would be
        t = trim(normalise(a))
        for _ in range(4):
            neg.append(place(t, random.uniform(1.5, 1.95), noise, random.uniform(0.5, 1.5)))
    for a in user_pos:  # the phrase cut short ("Hey Mag...") must not trigger
        t = trim(normalise(a))
        half = t[: len(t) // 2]
        if len(half) > RATE // 10:
            neg.append(place(half, 1.9, noise))
    if noise is not None:
        neg += [np.zeros(CLIP, np.float32) + w * 0.3 for w in windows(noise, 0.5)]
    for a in extra_neg:  # e.g. Maggie's own voice coming out of the speakers
        neg += [normalise(w) * random.uniform(0.5, 1.5) for w in windows(a, 0.5)]
    return pos, neg


def _background(recordings: list[np.ndarray]) -> np.ndarray | None:
    """Room noise to put behind practice phrases: only the quiet half-seconds of the user's recordings.
    (Using their talking as 'background' taught the model that their speech is part of the phrase.)"""
    if not recordings:
        return None
    step = RATE // 2
    chunks = [c for a in recordings for c in (a[i:i + step] for i in range(0, len(a) - step + 1, step))]
    if not chunks:
        return None
    rms = np.array([float(np.sqrt(np.mean(c.astype(np.float32) ** 2))) for c in chunks])
    quiet = [c for c, r in zip(chunks, rms) if r <= np.percentile(rms, 30)]
    noise = np.concatenate(quiet).astype(np.float32)
    level = float(np.sqrt(np.mean(noise ** 2))) or 80.0
    if level > 150:  # recordings saved with loudness boost: their "quiet" is loud hiss, so turn it down
        noise *= 150 / level
        level = 150.0
    if len(noise) < CLIP * 2:  # too little quiet audio: stretch it with soft noise at the same level
        noise = np.concatenate([noise, np.random.randn(CLIP * 3).astype(np.float32) * level])
    return noise


def _slug(text: str) -> str:
    import hashlib

    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def train(user_pos: list[np.ndarray], user_neg: list[np.ndarray], word: str = "hey_maggie", log=print,
          **dataset_options) -> dict:
    """Train and save the model. Returns a small report."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import train_test_split

    random.seed(7)
    np.random.seed(7)
    t = time.time()
    pos, neg = build_dataset(user_pos, user_neg, MODEL_DIR / "practice", log, **dataset_options)
    # Keep training to a few minutes on a laptop CPU (13,000 clips took over 25 minutes).
    if len(pos) > 2500:
        pos = random.sample(pos, 2500)
    if len(neg) > 6000:
        neg = random.sample(neg, 6000)
    log(f"  {len(pos)} wake word examples, {len(neg)} other sounds; analysing...")
    X = np.vstack([_embed(pos), _embed(neg)])
    y = np.array([1] * len(pos) + [0] * len(neg))
    from sklearn.neural_network import MLPClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.2, random_state=7, stratify=y)
    candidates = {
        "linear": lambda: LogisticRegression(C=0.5, class_weight="balanced", max_iter=3000),
        "small neural net": lambda: make_pipeline(StandardScaler(), MLPClassifier(
            hidden_layer_sizes=(96,), alpha=1e-2, max_iter=400, early_stopping=True, random_state=7)),
    }
    best = None
    for name, make in candidates.items():
        clf = make().fit(Xtr, ytr)
        p = clf.predict_proba(Xte)[:, 1]
        caught = float((p[yte == 1] >= 0.5).mean())       # wake word recognised
        false = float((p[yte == 0] >= 0.5).mean())        # other sounds wrongly accepted
        log(f"  {name}: catches {caught * 100:.0f}%, false alarms {false * 100:.1f}%")
        score = caught - 4 * false  # a false wake-up is worse than a missed one
        if best is None or score > best[0]:
            best = (score, name, make, caught, false)
    _, name, make, caught, false = best
    report = {"model": name, "caught": caught, "false_alarms": false, "seconds": round(time.time() - t)}
    clf = make().fit(X, y)  # final model on everything
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    with open(model_path(word), "wb") as f:
        pickle.dump({"clf": clf, "word": word, "report": report}, f)
    return report


# ---------------------------------------------------------------- live detection

class Detector:
    """Streams 80 ms microphone frames and scores the last 2 s."""

    def __init__(self, word: str):
        from openwakeword.utils import AudioFeatures

        with open(model_path(word), "rb") as f:
            self.clf = pickle.load(f)["clf"]
        self.feats = AudioFeatures(inference_framework="onnx")
        self.recent = [0.0, 0.0]
        self.frames = 0

    def reset(self):
        self.feats.reset()
        self.recent = [0.0, 0.0]
        self.frames = 0

    def score(self, frame: np.ndarray) -> float:
        self.feats(frame)
        self.frames += 1
        if self.frames < 25:  # need 2 s of audio first
            return 0.0
        x = self.feats.get_features(16).reshape(1, -1)
        p = float(self.clf.predict_proba(x)[0, 1])
        self.recent = [self.recent[-1], p]
        return min(self.recent)  # two frames in a row: fewer false alarms from a single click



# ---------------------------------------------------------------- "stop" while she talks

STOP_WORD = "stop_words"
STOP_PHRASES = ["stop", "stop!", "Stop.", "stop now", "okay stop", "stop stop", "stop it", "Maggie stop",
                "stop talking", "please stop", "enough", "ruko", "ruk jao", "bus karo", "bus bus", "chup",
                "chup karo", "shut up"]
STOP_HARD = ["shop", "top", "tops", "on top", "step", "stock", "spot", "start", "store", "rocket", "cup", "chips",
             "boss", "book", "look", "cook", "jump", "soup", "stuff", "stay", "Tuesday", "rookie", "open", "chrome",
             "hop", "drop", "pop", "laptop", "desktop", "nonstop"]
STOP_OTHERS = ["What's the weather like today", "Open Chrome", "Open Chrome please", "Play some music",
               "How are you", "Hey Maggie", "Hey Jarvis", "Theek hai, ho gaya", "Aaj mausam kaisa hai",
               "Kya haal hai", "Thank you", "Okay sure", "Next song", "Turn up the volume", "Open notepad",
               "Close it", "Go on", "Yes", "No", "Tell me more", "Continue", "Open YouTube", "Hello",
               "Achha", "Haan", "Sahi hai"]


def maggie_voice_audio(limit_seconds: int = 900) -> list[np.ndarray]:
    """Maggie's own speech from the voice cache (24 kHz) resampled to 16 kHz, so the stop detector learns to
    ignore her voice coming out of the speakers."""
    out, total = [], 0.0
    for p in sorted((config.ROOT / "cache" / "voice").glob("*.npy")):
        try:
            a = np.load(p).astype(np.float32)
        except Exception:
            continue
        n = int(len(a) * RATE / 24000)
        a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a) * 20000
        if len(a) >= CLIP:
            out.append(a)
            total += len(a) / RATE
        if total >= limit_seconds:
            break
    return out


def train_stop_words(log=print) -> dict:
    """Train the stop-word detector (no recordings needed; uses the user's wake-word recordings as 'not stop'
    if they exist)."""
    talk = [read_wav(f) for f in list((MODEL_DIR / "hey_maggie").glob("talk.wav"))
            + list((MODEL_DIR / "negative").glob("talk*.wav"))]
    mine = [read_wav(f) for f in sorted((MODEL_DIR / STOP_WORD).glob("pos_*.wav"))]  # train_wake_word.bat stop
    room = [np.random.randn(RATE * 10).astype(np.float32) * 80]  # soft, even background
    # the user's talking and Maggie's voice are "not stop" examples, not background
    return train(mine, room, word=STOP_WORD, log=log, positives=STOP_PHRASES, hard=STOP_HARD,
                 others=STOP_OTHERS, extra_neg=talk + maggie_voice_audio(), augment=True)
