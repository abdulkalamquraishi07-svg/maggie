"""All settings, read from .env (see .env.example)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"
load_dotenv(ROOT / ".env", override=True)  # .env wins over stale environment variables


def _f(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


# --- AI providers, tried in this order: Groq, then Google Gemini (each has its own free limits) ------------
def _list(name, default):
    return [m.strip() for m in os.getenv(name, default).split(",") if m.strip()]


# One or more Groq keys, comma-separated (GROQ_API_KEY=key1,key2). GROQ_API_KEY_2, _3 ... also work.
GROQ_API_KEYS = []
for _name in ["GROQ_API_KEY"] + [f"GROQ_API_KEY_{i}" for i in range(2, 10)]:
    for _k in os.getenv(_name, "").split(","):
        if _k.strip() and _k.strip() not in GROQ_API_KEYS:
            GROQ_API_KEYS.append(_k.strip())
GROQ_API_KEY = GROQ_API_KEYS[0] if GROQ_API_KEYS else ""
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()  # optional, paid
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
# Groq backups, each with its own free daily allowance. Qwen 3.8 27B passed Maggie's tool tests (an older Qwen
# answered "No problem." without acting); it sometimes answers English in Hinglish. Which job uses which model
# first is set in clients.JOBS.
LLM_FALLBACK_MODELS = _list("LLM_FALLBACK_MODEL", "openai/gpt-oss-20b,qwen/qwen3.8-27b")
# Free Gemini models; Flash-Lite has the highest free daily allowance. Missing models are skipped automatically.
GEMINI_MODELS = _list("GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.8-flash")
# NVIDIA's free API catalog (build.nvidia.com). Its terms make it for trying models out; it allows 40 requests a minute
# (no token limits, unlike Groq), and models there are retired often. Nemotron 3 Ultra and Thinking Machines'
# Inkling 2 Mini passed Maggie's tests; in Dec 2026 Inkling started talking sooner (about 1 s) and kept her "ask
# when" rule for shutting down. Nemotron 3.5 Lightning was left out because it made up WhatsApp messages, and
# Inkling 2 Small because it took 20 to 66 s a reply.
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
NVIDIA_MODELS = _list("NVIDIA_MODELS", "nvidia/nemotron-3-ultra-550b-a55b,thinkingmachines/inkling-2-mini")
# Looks at pictures for "describe my screen" when Gemini is busy or out of free requests (the user chose this).
NVIDIA_VISION_MODELS = _list("NVIDIA_VISION_MODELS", "nvidia/nemotron-3.5-super-vl-120b-a12b")
LLM_API_KEY = GROQ_API_KEY or GEMINI_API_KEY or OPENAI_API_KEY or NVIDIA_API_KEY  # "is any AI configured?"
STT_MODEL = os.getenv("STT_MODEL", "whisper-large-v3-turbo")

# --- Voice (local XTTS-v2) --------------------------------------------------------------------------
VOICE_SAMPLE = str(ROOT / os.getenv("VOICE_SAMPLE", r"voices\maggie_combined.wav"))
VOICE_SAMPLE_HI = str(ROOT / os.getenv("VOICE_SAMPLE_HI", r"voices\maggie_hi.wav"))  # optional
VOICE_LANGUAGE = os.getenv("VOICE_LANGUAGE", "en")
VOICE_TEMPERATURE = _f("VOICE_TEMPERATURE", "0.8")
VOICE_SPEED = _f("VOICE_SPEED", "1.0")
POETRY_SPEED = _f("POETRY_SPEED", "0.85")
# The voice model sits in normal RAM and moves to the graphics card only while she talks.
# It goes back after this many quiet seconds, freeing ~2 GB of GPU memory. 0 = keep it on the card all the time.
VOICE_GPU_IDLE_SECONDS = _f("VOICE_GPU_IDLE_SECONDS", "60")
VOICE_DEVICE = os.getenv("VOICE_DEVICE", "auto").lower()  # auto (GPU when talking) or cpu (never use the GPU)

# --- Waking her up --------------------------------------------------------------------------------------
# One or more wake words, comma-separated: hey_maggie (custom, train it with train_wake_word.bat),
# hey_jarvis, alexa, hey_mycroft, or off (hotkey only).
WAKE_WORDS = [w.strip().lower().replace(" ", "_") for w in os.getenv("WAKE_WORD", "hey_maggie,hey_jarvis").split(",")
              if w.strip()] or ["hey_jarvis"]
WAKE_WORD = "off" if WAKE_WORDS == ["off"] else WAKE_WORDS[0]
WAKE_THRESHOLD = _f("WAKE_THRESHOLD", "0.3")  # for the built-in words
CUSTOM_WAKE_THRESHOLD = _f("CUSTOM_WAKE_THRESHOLD", "0.8")  # for custom-trained words like hey_maggie
MIC_MAX_GAIN = _f("MIC_MAX_GAIN", "12")
HOTKEY = os.getenv("HOTKEY", "ctrl+alt+space")
FOLLOWUP_SECONDS = _f("FOLLOWUP_SECONDS", "4")
WAKE_REPLY = os.getenv("WAKE_REPLY", "chime").lower()  # chime (fastest) or yes (she says "Yes?")
STOP_WORDS = os.getenv("STOP_WORDS", "1") != "0"  # say "stop", "ruko", "bas"... while she talks
TELEGRAM_SPEAK = os.getenv("TELEGRAM_SPEAK", "0") == "1"  # also say phone replies out loud on the laptop
# The public assistant: a second Telegram bot anyone can message (its link goes in the owner's social-media bios).
PUBLIC_BOT_TOKEN = os.getenv("PUBLIC_BOT_TOKEN", "").strip()
OWNER_NAME = os.getenv("OWNER_NAME", "").strip()  # what the public assistant calls the owner, e.g. "Fardeen"
STOP_THRESHOLD = _f("STOP_THRESHOLD", "0.9")  # raise to 0.95 if she stops by mistake, lower to 0.7 if she misses you
SHOW_ICON = os.getenv("SHOW_ICON", "1") != "0"

# --- Email ------------------------------------------------------------------------------------------------
EMAIL_ADDRESS = os.getenv("EMAIL_ADDRESS", "")
EMAIL_APP_PASSWORD = os.getenv("EMAIL_APP_PASSWORD", "")


# --- Files ------------------------------------------------------------------------------------------------
def _known_folders():
    """The user's real Desktop/Documents/etc. (these move into OneDrive when backup is on)."""
    import ctypes
    import uuid

    ids = {
        "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
        "Downloads": "374DE290-123F-4565-9164-39C4925E467B", "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
        "Music": "4BD8D571-6D19-48D3-BE97-422220080E43", "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    }
    out = []
    for name, guid in ids.items():
        try:
            buf = ctypes.c_wchar_p()
            fid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
            if ctypes.windll.shell32.SHGetKnownFolderPath(fid, 0, None, ctypes.byref(buf)) == 0:
                out.append(buf.value)
                ctypes.windll.ole32.CoTaskMemFree(buf)
                continue
        except Exception:
            pass
        out.append(str(Path.home() / name))
    return out


def _allowed_dirs():
    raw = os.getenv("ALLOWED_DIRS", "").strip()
    seen, result = set(), []
    for d in (raw.split(";") if raw else _known_folders()):
        d = d.strip()
        if d and os.path.exists(d):
            p = Path(d).resolve()
            if str(p).lower() not in seen:
                seen.add(str(p).lower())
                result.append(p)
    return result


ALLOWED_DIRS = _allowed_dirs()
DB_PATH = ROOT / "maggie.db"
SAMPLE_RATE = 16000


def problems() -> list[str]:
    """Setup issues worth telling the user about at startup."""
    issues = []
    if not LLM_API_KEY:
        issues.append("No AI key found. Put your free Groq key in .env as GROQ_API_KEY.")
    if not GROQ_API_KEY:
        issues.append("Speech-to-text needs GROQ_API_KEY (Groq's free Whisper).")
    if not os.path.exists(VOICE_SAMPLE):
        issues.append(f"Voice sample not found: {VOICE_SAMPLE}")
    return issues

