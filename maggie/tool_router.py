"""Pick only the tools a request needs, so each AI call stays small. Groq's free tier refuses requests over ~8,000
tokens a minute; on gpt-oss-120b all 90 tool descriptions take ~6,200 tokens and the instructions ~2,300 more (measured
Dec 2026), while a routed request usually sends 450 to 1,250 tokens of tools.

The phrases live in data/intents.json. A group is chosen when the request contains one of its keywords or is
similar to one of its example sentences. Groups used in the last two requests are kept, so follow-ups like
"close it" still work. If nothing matches, every tool is sent, so new kinds of sentences are never cut off.
"""
import json
import re

from . import config

_DATA = json.loads((config.DATA_DIR / "intents.json").read_text(encoding="utf-8"))
ALWAYS = set(_DATA["always"])
GROUPS = _DATA["groups"]
_WORD = re.compile(r"[\w\u0900-\u097f']+")
_STOP = {"a", "an", "the", "to", "me", "my", "for", "please", "can", "you", "i", "it", "is", "of", "in", "on",
         "do", "kar", "karo", "do", "de", "mujhe", "mera", "meri", "ko", "se", "hai", "है", "को", "मुझे", "मेरा", "मेरी"}


def _keyword_rx(words):
    parts = []
    for w in words:
        e = re.escape(w.lower()).replace(r"\ ", r"\s+")
        parts.append(e if re.search(r"[\u0900-\u097f]", w) else rf"\b{e}\b")  # Hindi has no \b word edges
    return re.compile("|".join(parts), re.I)


def _tokens(text):
    return {t for t in _WORD.findall(text.lower()) if t not in _STOP}


_KEYWORDS = {name: _keyword_rx(g["keywords"]) for name, g in GROUPS.items()}
_EXAMPLES = {name: [_tokens(e) for e in g.get("examples", [])] for name, g in GROUPS.items()}


def _similar(tokens, examples) -> float:
    best = 0.0
    for ex in examples:
        if ex and tokens:
            best = max(best, len(tokens & ex) / len(ex))
    return best


def groups_for(text: str) -> set[str]:
    text = text or ""
    found = {name for name, rx in _KEYWORDS.items() if rx.search(text)}
    toks = _tokens(text)
    for name, examples in _EXAMPLES.items():
        if name not in found and _similar(toks, examples) >= 0.6:
            found.add(name)
    return found


def register_group(name: str, tools: list[str], keywords: list[str]):
    """Add a group at runtime (used for MCP servers)."""
    GROUPS[name] = {"tools": list(tools), "keywords": list(keywords), "examples": []}
    _KEYWORDS[name] = _keyword_rx(keywords) if keywords else re.compile(r"(?!x)x")
    _EXAMPLES[name] = []


def select(user_text: str, recent_texts: list[str], all_tools: dict) -> list[dict]:
    """Schemas of the tools to send for this request."""
    groups = groups_for(user_text)
    if not groups:
        # unfamiliar request: every built-in tool (MCP tools only when their keywords match: there are many)
        return [t["schema"] for t in all_tools.values() if not t.get("mcp")]
    for t in recent_texts[-2:]:  # keep context for follow-ups
        groups |= groups_for(t)
    names = set(ALWAYS)
    for g in groups:
        names |= set(GROUPS[g]["tools"])
    return [all_tools[n]["schema"] for n in sorted(names) if n in all_tools]
