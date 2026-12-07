import io
import threading
import time
import wave

import numpy as np
import sounddevice as sd

from .config import SAMPLE_RATE

BLOCK = 960  # 60 ms = two 30 ms frames for the speech detector
BLOCK_S = BLOCK / SAMPLE_RATE
SPEECH_PROB = 0.5  # Silero's "this is a voice" threshold

_vad = None
_vad_lock = threading.Lock()


def _get_vad():
    """Silero VAD (ships with openWakeWord): tells a human voice apart from fans, music, typing and room hum."""
    global _vad
    with _vad_lock:
        if _vad is None:
            try:
                from openwakeword.vad import VAD

                _vad = VAD()
            except Exception as e:
                print("speech detector unavailable, using loudness instead:", e, flush=True)
                _vad = False
    return _vad


def warm_up():
    _get_vad()


def record_until_silence(max_seconds=12, silence_seconds=0.7, start_timeout=6, min_speech=0.25):
    """Record until the user stops talking. Returns WAV bytes, or None if nobody spoke.

    Speech is detected by voice, not loudness, so background noise or music doesn't keep the recording going.
    Recording stops silence_seconds after the voice ends; a short blip (cough, click) doesn't count as speech."""
    vad = _get_vad()
    if vad:
        vad.reset_states()
    chunks, levels = [], []
    speech_start = None
    heard, quiet, voiced, peak = False, 0.0, 0.0, 0.0
    threshold = None  # loudness fallback only
    start = time.time()
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK) as stream:
        while time.time() - start < max_seconds:
            data, _ = stream.read(BLOCK)
            frame = data[:, 0]
            level = float(np.abs(frame).mean())
            peak = max(peak, level)
            chunks.append(frame.copy())
            if vad:
                is_speech = float(vad.predict(frame)) >= SPEECH_PROB
            else:  # fallback: loudness against the quietest part of the first half second
                levels.append(level)
                if threshold is None:
                    if len(levels) < 8:
                        continue
                    threshold = min(max(float(np.percentile(levels, 20)) * 2.5, 60.0), 500.0)
                is_speech = level > threshold
            if is_speech:
                if not heard:
                    speech_start = len(chunks) - 1
                heard, quiet = True, 0.0
                voiced += BLOCK_S
            elif heard:
                quiet += BLOCK_S
            if heard and quiet >= silence_seconds:
                if voiced >= min_speech:
                    break  # finished talking
                heard, voiced, quiet, speech_start = False, 0.0, 0.0, None  # only a blip: keep waiting
            if not heard and time.time() - start > start_timeout:
                break
    secs = len(chunks) * BLOCK_S
    print(f"(mic: {secs:.1f}s recorded, speech {voiced:.1f}s, {'voice detector' if vad else 'loudness'}, "
          f"peak {peak:.0f})", flush=True)
    if not heard or voiced < min_speech:
        return None
    first = max(0, (speech_start or 0) - int(0.3 / BLOCK_S))  # keep a little audio before the first word
    audio = np.concatenate(chunks[first:]).astype(np.float32)
    peak_sample = float(np.abs(audio).max()) or 1.0
    gain = min(26000.0 / peak_sample, 20.0)  # normalise quiet recordings so Whisper hears them clearly
    pcm = np.clip(audio * max(gain, 1.0), -32768, 32767).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()
