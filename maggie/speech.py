import hashlib
import io
import os
import queue
import re
import threading
import time

import numpy as np
import sounddevice as sd

from . import config
from .clients import transcribe_with_fallback

_xtts = None
_latents: dict[str, tuple] = {}  # reference clip -> (gpt_cond_latent, speaker_embedding)
_xtts_lock = threading.Lock()
_infer_lock = threading.Lock()
CACHE_DIR = config.ROOT / "cache" / "voice"

# Whisper often "hears" these in silence or background noise.
_PHANTOM_EXTRA = {
    "guys here we go", "i'm going to be a little bit", "thanks for listening", "see you next time",
    "see you in the next video", "subtitles by the amara org community", "oh", "uh", "hmm hmm",
}


def _norm_phrase(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\u0900-\u097f']", " ", text.lower())).strip()
_PHANTOM = _PHANTOM_EXTRA | {
    "thank you", "thank you.", "thanks for watching", "thanks for watching!", "thank you for watching",
    "thank you for watching.", "please subscribe", "subscribe", "you", "bye", "bye.", ".", "okay.",
    "so", "uh", "um", "hmm", "music", "[music]", "(music)", "applause", "शुक्रिया", "धन्यवाद",
}


_recent_said: list[tuple[float, str]] = []  # what Maggie said recently, to recognise her own echo
last_unclear = [False]  # True when the last recording had sound but no usable words


def _words(text: str) -> set[str]:
    return set(re.findall(r"[\w\u0900-\u097f']+", text.lower()))


def is_own_echo(text: str) -> bool:
    """The microphone picked up Maggie's own voice: most words match something she said in the last 20 s."""
    heard = _words(text)
    if len(heard) < 3:
        return False
    said = set()
    for t, s in _recent_said:
        if time.time() - t < 20:
            said |= _words(s)
    return len(heard & said) / len(heard) >= 0.6


# Any letter that isn't Latin (English, Roman Hinglish) or Devanagari (Hindi, Marathi, Urdu as written here).
# Covers Arabic/Urdu script, Bengali, Gurmukhi, Gujarati, Tamil, Telugu, Kannada, Malayalam, Cyrillic, CJK, Thai...
_FOREIGN = re.compile(r"[\u0370-\u03ff\u0400-\u052f\u0590-\u08ff\u0980-\u0dff\u0e00-\u0eff\u1100-\u11ff"
                      r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\ufb50-\ufdff\ufe70-\ufeff]")


def _foreign_script(text: str) -> bool:
    """Whisper turns noise into Russian/Chinese subtitles ("Продолжение следует..."), and the user only speaks
    English, Hindi, Hinglish, Hyderabadi, Urdu and Marathi, so text in other scripts isn't them."""
    return bool(_FOREIGN.search(text))


def keep_allowed_script(text: str) -> str:
    """Remove words in scripts Maggie mustn't speak (the voice would garble them)."""
    return re.sub(r"\s+", " ", " ".join(w for w in text.split() if not _FOREIGN.search(w))).strip()


# ---------------------------------------------------------------- speech to text

# Languages the user speaks. Hinglish and Hyderabadi come out of Whisper as Hindi; Urdu is asked for as Hindi
# so it's written in Devanagari (the voice can't read Urdu's Arabic script).
_ALLOWED_LANGS = {"english": "en", "en": "en", "hindi": "hi", "hi": "hi", "marathi": "mr", "mr": "mr"}
_REDO_AS_HINDI = {"urdu", "ur"}


def _whisper(wav_bytes: bytes, language: str | None = None, filename: str = "speech.wav"):
    f = io.BytesIO(wav_bytes)
    f.name = filename  # the extension tells Whisper the format (wav, ogg voice notes...)
    kw = {"model": config.STT_MODEL, "file": f, "response_format": "verbose_json", "temperature": 0}
    if language:
        kw["language"] = language
    return transcribe_with_fallback(**kw)


def _segments(r):
    out = []
    for s in getattr(r, "segments", None) or []:
        get = s.get if isinstance(s, dict) else (lambda k, d=None, s=s: getattr(s, k, d))
        out.append((get("text", ""), float(get("no_speech_prob", 0) or 0), float(get("avg_logprob", 0) or 0),
                    float(get("compression_ratio", 1) or 1)))
    return out


def _confidence(r) -> float:
    seg = _segments(r)
    return sum(s[2] for s in seg) / len(seg) if seg else -9.0


def _repetitive(text: str) -> bool:
    """'a pair of pants, and a pair of pants', 'दो दो दो दो': Whisper looping on noise."""
    words = re.findall(r"[\w\u0900-\u097f']+", text.lower())
    if len(words) >= 4 and len(set(words)) <= len(words) / 2.5:
        return True
    for n in range(3, 10):  # the same 3+ word phrase repeated, making up most of the text
        grams = [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]
        if not grams:
            break
        top = max(grams.count(g) for g in set(grams))
        # twice, filling almost all of it ("X, and X"); or three times or more
        if (top >= 2 and n * top >= 0.85 * len(words)) or (top >= 3 and n * top >= 0.6 * len(words)):
            return True
    return False


def transcribe(wav_bytes: bytes, filename: str = "speech.wav", strict: bool = False) -> str:
    """Speech to text, with Whisper's mistakes on noise filtered out.
    strict (follow-up listening, when the user may not be talking to Maggie at all) needs clearer speech."""
    r = _whisper(wav_bytes, filename=filename)
    lang = str(getattr(r, "language", "") or "").lower()
    forced = False
    if lang and lang not in _ALLOWED_LANGS:
        if lang in _REDO_AS_HINDI:
            r, chosen = _whisper(wav_bytes, "hi", filename), "Hindi script"
        else:
            # Whisper guessed a language the user doesn't speak. Usually that means noise or background
            # chatter; sometimes a strong accent. Hear it again as Hindi and English, but only accept a
            # clear result (forcing a language onto noise produces confident-looking nonsense).
            as_hi, as_en = _whisper(wav_bytes, "hi", filename), _whisper(wav_bytes, "en", filename)
            r, chosen = (as_hi, "Hindi") if _confidence(as_hi) >= _confidence(as_en) else (as_en, "English")
            forced = True
        print(f"(Whisper guessed {lang!r}, which isn't one of your languages; re-heard as {chosen})", flush=True)
    seg = _segments(r)
    raw = (r.text or "").strip()
    # Whisper's own warning signs: probably-not-speech, low confidence, or looping text (high compression).
    min_lp = -0.55 if (strict or forced) else -1.0
    kept = [s[0] for s in seg if not ((s[1] > 0.5 and s[2] < -0.7) or s[2] < min_lp or s[3] > 2.4)]
    if strict and seg and sum(s[1] for s in seg) / len(seg) > 0.4:
        kept = []
    text = (" ".join(kept) if seg else raw).strip()
    reason = ""
    if not text and raw:
        reason = "noise"
    elif text.lower().strip(" !.") in _PHANTOM or _norm_phrase(text) in _PHANTOM or len(text.strip(" .!?,")) < 2 \
            or _foreign_script(text) or _repetitive(text):
        reason = "noise"
    elif is_own_echo(text):
        reason = "Maggie's own voice"
    if reason:
        text = ""
    last_unclear[0] = reason == "noise"
    print(f"(heard: {raw!r}" + (f" -> ignored as {reason}" if raw and reason else "") + ")", flush=True)
    return text


# ---------------------------------------------------------------- voice (local XTTS-v2)
# Yields audio chunks (float32 numpy at RATE) so playback can start before generation ends.

RATE = 24000


_device = ["cpu"]  # where the voice model is right now
_last_used = [0.0]


def _gpu_available() -> bool:
    import torch

    return config.VOICE_DEVICE != "cpu" and torch.cuda.is_available()


def _load_xtts():
    """Load the voice model into normal RAM. It moves to the graphics card only while Maggie is talking."""
    global _xtts
    with _xtts_lock:
        if _xtts is None:
            from TTS.api import TTS

            if not os.path.exists(config.VOICE_SAMPLE):
                raise FileNotFoundError(f"Voice sample not found: {config.VOICE_SAMPLE}")
            print("Loading local voice model...", flush=True)
            _xtts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to("cpu")
            _device[0] = "cpu"
            _get_latents(config.VOICE_SAMPLE)
            if _gpu_available() and config.VOICE_GPU_IDLE_SECONDS <= 0:
                _move("cuda")  # "keep it on the graphics card" setting
            threading.Thread(target=_park_when_idle, daemon=True).start()
    return _xtts


def _move(device: str):
    """Move the model and the analysed voice to the GPU or back to RAM (caller holds _xtts_lock)."""
    import torch

    if _device[0] == device:
        return
    t = time.time()
    _xtts.to(device)
    for k, (gpt, spk) in list(_latents.items()):
        _latents[k] = (gpt.to(device), spk.to(device))
    _device[0] = device
    if device == "cpu":
        torch.cuda.empty_cache()  # actually hand the memory back to Windows
    print(f"(voice model moved to {'graphics card' if device == 'cuda' else 'RAM'} in {time.time() - t:.1f}s)",
          flush=True)


def prepare_voice():
    """Get the voice model onto the graphics card in the background (called when Maggie wakes up),
    so it's ready by the time she needs to speak."""
    def work():
        try:
            _load_xtts()
            with _infer_lock, _xtts_lock:
                _last_used[0] = time.time()
                if _gpu_available():
                    _move("cuda")
        except Exception as e:
            print("voice prepare failed:", e, flush=True)
    threading.Thread(target=work, daemon=True).start()


def _park_when_idle():
    """Free the graphics card after VOICE_GPU_IDLE_SECONDS without speaking."""
    while True:
        time.sleep(5)
        idle = config.VOICE_GPU_IDLE_SECONDS
        if idle <= 0 or _device[0] != "cuda" or time.time() - _last_used[0] < idle:
            continue
        if not _infer_lock.acquire(blocking=False):
            continue  # she's speaking right now
        try:
            with _xtts_lock:
                if time.time() - _last_used[0] >= idle:
                    _move("cpu")
        finally:
            _infer_lock.release()


def _get_latents(sample: str):
    """Analyse the reference voice once and reuse it (this used to happen on every sentence)."""
    if sample not in _latents:
        model = _xtts.synthesizer.tts_model
        gpt, spk = model.get_conditioning_latents(audio_path=[sample], gpt_cond_len=30, max_ref_length=30)
        _latents[sample] = (gpt.to(_device[0]), spk.to(_device[0]))
    return _latents[sample]


def _iter_xtts(text: str, speed: float):
    _load_xtts()
    is_hindi = any("\u0900" <= ch <= "\u097f" for ch in text)
    language = "hi" if is_hindi else config.VOICE_LANGUAGE
    if is_hindi:
        text = text.replace("।", ". ").replace("॥", ". ")
    sample = config.VOICE_SAMPLE_HI if is_hindi and os.path.exists(config.VOICE_SAMPLE_HI) else config.VOICE_SAMPLE
    model = _xtts.synthesizer.tts_model
    with _infer_lock:  # the model is not thread-safe
        with _xtts_lock:
            if _gpu_available():
                _move("cuda")  # usually already done by prepare_voice() when she woke up
            gpt_cond_latent, speaker_embedding = _get_latents(sample)
        _last_used[0] = time.time()
        for piece in split_for_voice(text, language):
            for chunk in model.inference_stream(
                piece, language, gpt_cond_latent, speaker_embedding,
                stream_chunk_size=20, temperature=config.VOICE_TEMPERATURE, top_p=0.85, top_k=50,
                repetition_penalty=10.0, length_penalty=1.0,  # 10 = XTTS default; lower values make it loop audio
                speed=speed, enable_text_splitting=False,  # we split ourselves (its splitter needs spaCy)
            ):
                _last_used[0] = time.time()
                yield chunk.squeeze().float().cpu().numpy()


# XTTS refuses text longer than this per language (Hindi is only 150 characters); stay a little under it.
_VOICE_LIMIT = {"hi": 140, "en": 230}


def split_for_voice(text: str, language: str) -> list[str]:
    """Cut text into pieces the voice model accepts: at sentence ends, then commas, then spaces."""
    limit = _VOICE_LIMIT.get(language, 200)
    pieces = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        while len(sentence) > limit:
            cut = max(sentence.rfind(",", 0, limit), sentence.rfind(";", 0, limit), sentence.rfind(":", 0, limit))
            if cut < limit // 3:
                cut = sentence.rfind(" ", 0, limit)
            if cut < limit // 3:
                cut = limit
            pieces.append(sentence[:cut + 1].strip())
            sentence = sentence[cut + 1:].strip()
        if sentence.strip(" .,"):
            pieces.append(sentence)
    return pieces or [text[:limit]]


# ---------------------------------------------------------------- voice cache
# Every sentence is saved once; repeated sentences ("Done.", "Opened Chrome.") play instantly.

def _cache_path(text: str, speed: float):
    key = f"xtts|{config.VOICE_SAMPLE}|{config.VOICE_TEMPERATURE}|{speed}|{text}"
    return CACHE_DIR / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".npy")


def _audio_chunks(text: str, is_current, speed: float | None = None):
    """Yield audio for text, from the cache if possible, saving it otherwise."""
    speed = speed or config.VOICE_SPEED
    path = _cache_path(text, speed)
    if path.exists():
        try:
            yield np.load(path)
            return
        except Exception:
            path.unlink(missing_ok=True)
    parts = []
    for chunk in _iter_xtts(text, speed):
        if not is_current():
            return  # interrupted: don't cache a partial sentence
        parts.append(chunk)
        yield chunk
    if parts and len(text) <= 200:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.save(path, np.concatenate(parts))


def _clean(text: str) -> str:
    """Replace typographic characters the voice model may mispronounce."""
    for bad in ("\u2010", "\u2011", "\u2012", "\u00ad"):
        text = text.replace(bad, "-")
    for dash in ("\u2013", "\u2014"):
        text = text.replace(dash, ", ")
    for quote in ("\u2018", "\u2019"):
        text = text.replace(quote, "'")
    for quote in ("\u201c", "\u201d"):
        text = text.replace(quote, '"')
    text = text.replace("\u202f", " ").replace("\u00a0", " ").replace("*", "").replace("#", "")
    return re.sub(r"\s+", " ", re.sub(r"\s+,", ",", text)).strip()


# ---------------------------------------------------------------- speaker
# One thread generates audio, another plays it, so sentence N+1 is prepared while N plays.
# stop() cuts everything off immediately.

class _Speaker:
    def __init__(self):
        self._texts: queue.Queue = queue.Queue()
        self._audio: queue.Queue = queue.Queue()
        self._pending = 0
        self._gen = 0  # bumped by stop(); older items are dropped
        self._cv = threading.Condition()
        self.on_text = None  # optional callback(text), e.g. to show replies in the floating window
        self.on_first_audio = None  # optional callback when a reply's first sound starts playing
        self._first_audio_pending = False
        threading.Thread(target=self._synth_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    def say(self, text: str, speed: float | None = None, pause: float = 0.0):
        """Queue a sentence. speed overrides VOICE_SPEED; pause adds silence after it (seconds)."""
        text = _clean(text)
        if _foreign_script(text):
            kept = keep_allowed_script(text)
            print(f"(removed text in another language/script before speaking: {text[:60]!r})", flush=True)
            text = kept if len(kept.strip(" .,!?।")) >= 3 else ""
        if not text:
            return
        print(f"Maggie: {text}", flush=True)
        _recent_said.append((time.time(), text))
        del _recent_said[:-12]
        if self.on_text:
            try:
                self.on_text(text)
            except Exception:
                pass
        with self._cv:
            if self._pending == 0:
                self._first_audio_pending = True
            self._pending += 1
            gen = self._gen
        self._texts.put((gen, text, speed, pause))

    def busy(self) -> bool:
        with self._cv:
            return self._pending > 0

    def wait(self, timeout=None) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._pending == 0, timeout=timeout)

    def stop(self):
        with self._cv:
            self._gen += 1
            self._pending = 0
            self._cv.notify_all()
        for q in (self._texts, self._audio):
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass

    def _current(self, gen):
        return lambda: gen == self._gen

    def _synth_loop(self):
        while True:
            gen, text, speed, pause = self._texts.get()
            if gen != self._gen:
                continue
            try:
                for chunk in _audio_chunks(text, self._current(gen), speed):
                    self._audio.put((gen, chunk))
                if pause > 0:
                    self._audio.put((gen, np.zeros(int(RATE * pause), dtype=np.float32)))
            except Exception as e:
                print(f"voice error ({type(e).__name__}): {e!r} for text {text[:80]!r}", flush=True)
            self._audio.put((gen, None))  # end of this sentence

    def _play_loop(self):
        with sd.OutputStream(samplerate=RATE, channels=1, dtype="float32") as out:
            while True:
                gen, chunk = self._audio.get()
                if gen != self._gen:
                    continue
                if chunk is not None and self._first_audio_pending:
                    self._first_audio_pending = False
                    if self.on_first_audio:
                        self.on_first_audio()
                if chunk is None:
                    if self._audio.empty() and gen == self._gen:
                        # write() returns while the last audio is still in the sound card's buffer;
                        # wait until it has really played, so the microphone doesn't record her own voice
                        time.sleep(float(out.latency or 0.1) + 0.3)
                    with self._cv:
                        if gen == self._gen and self._pending > 0:
                            self._pending -= 1
                        self._cv.notify_all()
                    continue
                step = RATE // 10  # write 0.1 s at a time so stop() takes effect quickly
                for i in range(0, len(chunk), step):
                    if gen != self._gen:
                        break
                    out.write(np.ascontiguousarray(chunk[i:i + step], dtype=np.float32))


speaker = _Speaker()


def say(text: str, speed: float | None = None, pause: float = 0.0):
    """Queue text to be spoken; returns immediately."""
    speaker.say(text, speed=speed, pause=pause)


def wait_speaking():
    speaker.wait()


def stop_speaking():
    speaker.stop()


def _make_chime() -> np.ndarray:
    """A soft two-note 'I'm listening' sound (0.18 s)."""
    t1 = np.arange(int(RATE * 0.08)) / RATE
    t2 = np.arange(int(RATE * 0.10)) / RATE
    a = np.concatenate([np.sin(2 * np.pi * 880 * t1), np.sin(2 * np.pi * 1320 * t2)])
    env = np.minimum(1, np.minimum(np.arange(len(a)), np.arange(len(a))[::-1]) / (RATE * 0.01))
    return (a * env * 0.25).astype(np.float32)


_CHIME = _make_chime()


def chime():
    """Play the listening sound without waiting (recording can start at the same time)."""
    try:
        sd.play(_CHIME, RATE)
    except Exception as e:
        print("chime failed:", e, flush=True)


def speak(text: str):
    """Speak text and wait until it has finished (or was stopped)."""
    speaker.say(text)
    speaker.wait()
