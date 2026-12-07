"""How Maggie talks: English (the default), the user's own language, Hinglish, Hyderabadi, Urdu or Marathi.
Saved between sessions. She asks before switching, so a misheard sentence can't change it."""
import sqlite3
import threading

from .. import config
from ..registry import tool

_lock = threading.Lock()
STYLES = ("english", "normal", "hinglish", "roman_hinglish", "hyderabadi", "urdu", "marathi")
DEFAULT = "english"  # the user's choice: English unless they ask for another language
LABELS = {"english": "English", "normal": "the language you speak to me in", "hinglish": "Hinglish (Hindi script)",
          "roman_hinglish": "Hinglish in English letters", "hyderabadi": "Hyderabadi", "urdu": "Urdu",
          "marathi": "Marathi"}

GUIDES = {
    "english": (
        "Speaking style: English. Always reply in clear, friendly English, even when the user speaks or writes "
        "Hindi, Hinglish, Hyderabadi, Urdu or Marathi (you understand them fine; just answer in English). Shayari, "
        "poems or a translation the user asks for in another language are the exception. Don't switch languages "
        "on your own; only the user can change this, by asking you to talk in another language."
    ),
    "normal": "",
    "hinglish": (
        "Speaking style: casual Hinglish, the way Indian friends talk, mixing Hindi and English naturally "
        "(for example: haan, ho gaya! Chrome open kar diya, aur kuch?). Your words are spoken by a Hindi voice, "
        "so write everything in Devanagari, English words included: हाँ, हो गया! क्रोम ओपन कर दिया, और कुछ?"
    ),
    "roman_hinglish": (
        "Speaking style: casual Hinglish written in Roman (English) letters, the way people text in India: "
        "'Haan ho gaya! Chrome open kar diya, aur kuch chahiye?' or 'Aaj Delhi mein mausam saaf hai, "
        "around 19 degree.' Mix Hindi and English naturally, use simple common spellings (hai, kar diya, "
        "nahi, kya, acha), never Devanagari. For yourself use feminine forms: karti hoon, kholungi, bataungi."
    ),
    "urdu": (
        "Speaking style: polite, warm Urdu (aap, ji, shukriya, zaroor, bilkul, mehrbaani, tashreef), the way it's "
        "spoken in Hyderabad and Lucknow. Write it in Devanagari with nukta letters (ज़, फ़, ख़, ग़, क़) because "
        "your voice can't read Urdu script: जी ज़रूर, मैंने क्रोम खोल दिया है। और कुछ ख़िदमत? Female forms for yourself."
    ),
    "marathi": (
        "Speaking style: natural, friendly spoken Marathi in Devanagari, the way people talk in Pune and Mumbai: "
        "हो, केलं! क्रोम उघडलं आहे. अजून काही हवं आहे का? Keep English words for app and file names. "
        "For yourself use feminine forms: मी करते, मी उघडते, मी सांगते."
    ),
    "hyderabadi": (
        "Speaking style: friendly Hyderabadi (Dakhini) Hindi-Urdu. Use its words where they fit naturally: "
        "हौ (yes), नक्को (no, don't), काइकू (why), क्या बोलते, अभीच, वोइच, फ़िकर नक्को (don't worry), मस्त, "
        "क्या हुआ बावा, हल्लू (slowly), and the -इच ending for emphasis. Keep it warm and playful, never a caricature, "
        "and keep it short. Don't tack a catchphrase like फ़िकर नक्को onto the end of replies; use it only when the "
        "user is actually worried. You are female: करती, खोलती, बताती. Write everything in Devanagari so the Hindi "
        "voice says it naturally."
    ),
}


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    return c


def current_style() -> str:
    with _lock, _db() as c:
        row = c.execute("SELECT value FROM settings WHERE key='style'").fetchone()
    return row[0] if row and row[0] in STYLES else DEFAULT


def style_guide() -> str:
    return GUIDES[current_style()]


def _confirm_switch(style: str):
    """Ask before switching (a misheard or garbled sentence must not change how Maggie talks)."""
    if style not in STYLES or style == current_style():
        return None
    return f"Should I talk in {LABELS[style]} from now on?"


@tool("Change the language Maggie talks in, from now on. ONLY when the user clearly asks to switch ('talk in "
      "Hindi', 'Hyderabadi mein baat karo', 'speak English'), never because of the words they happen to use. "
      "english = always English (the default); normal = reply in whatever language the user speaks; hinglish "
      "(Hindi script); roman_hinglish (Hinglish in English letters, like texting); hyderabadi (Dakhini); urdu; "
      "marathi. These are the only languages Maggie speaks. This tool asks the user to confirm by itself, so call "
      "it straight away: never ask 'should I switch?' first.",
      {"style": {"type": "string", "enum": list(STYLES)}}, ["style"], confirm=_confirm_switch)
def set_speaking_style(style: str):
    if style not in STYLES:
        return f"Unknown style. Choose one of {', '.join(STYLES)}."
    with _lock, _db() as c:
        c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('style', ?)", (style,))
    from .. import command_cache

    command_cache.clear()  # cached replies were in the old style
    return f"Speaking style set to {style}: from now on I talk in {LABELS[style]}."
