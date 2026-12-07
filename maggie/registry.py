"""Tool registry: functions the LLM may call."""
import threading

TOOLS = {}
DECLINED = "USER SAID NO."  # tool results starting with this mean the user said no (the brain replies itself)
_ctx = threading.local()


def tool(description: str, properties: dict | None = None, required: list | None = None, confirm=None):
    """Register a tool. `confirm` is a format string or a function returning the question (or None);
    if it gives a question, the user must say yes before the tool runs."""

    def deco(fn):
        TOOLS[fn.__name__] = {
            "fn": fn,
            "confirm": confirm,
            "schema": {
                "type": "function",
                "function": {
                    "name": fn.__name__,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": properties or {},
                        "required": required or [],
                    },
                },
            },
        }
        return fn

    return deco


def ask_user(question: str, allow_always: bool = False) -> str:
    """For tools that must ask partway through, after checking something (e.g. "Send this to Farhan?" once the
    right chat is open). Uses the same channel as the request: voice, the chat-box dialog or Telegram buttons.
    Returns "yes", "always" or "no"."""
    ask = getattr(_ctx, "ask", None)
    return ask(question, allow_always) if ask else "no"


def S(desc):
    return {"type": "string", "description": desc}


def N(desc):
    return {"type": "integer", "description": desc}
