"""Long-term memory: short facts about the user, kept in SQLite and shown to the AI every turn."""
import sqlite3
import threading

from .. import config
from ..registry import S, tool

_lock = threading.Lock()
MAX_FACTS = 60


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY, fact TEXT UNIQUE)")
    return c


def all_facts() -> list[str]:
    with _lock, _db() as c:
        return [r[0] for r in c.execute("SELECT fact FROM memories ORDER BY id").fetchall()]


@tool("Remember a lasting fact or preference about the user (one short sentence). Never store passwords. "
      "The user is asked to confirm first.",
      {"fact": S("The fact, as a short sentence, e.g. 'The user's mom's email is x@y.com'")}, ["fact"],
      confirm=lambda fact: f"Should I remember this: {fact.strip()[:120]}?")  # bad memories stick, so ask
def remember(fact: str):
    fact = fact.strip()[:300]
    if not fact:
        return "Nothing to remember."
    with _lock, _db() as c:
        if c.execute("SELECT COUNT(*) FROM memories").fetchone()[0] >= MAX_FACTS:
            return "My memory is full. Ask me to forget something first."
        c.execute("INSERT OR IGNORE INTO memories(fact) VALUES (?)", (fact,))
    return "Remembered."


@tool("Forget remembered facts that contain a keyword.", {"keyword": S("Word or phrase to match")}, ["keyword"])
def forget(keyword: str):
    with _lock, _db() as c:
        n = c.execute("DELETE FROM memories WHERE fact LIKE ?", (f"%{keyword.strip()}%",)).rowcount
    return f"Forgot {n} thing{'s' if n != 1 else ''}."
