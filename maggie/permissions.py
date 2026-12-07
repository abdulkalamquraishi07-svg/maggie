"""Permissions: Maggie asks before she touches anything personal or powerful.

Every tool belongs to a category. Each category has a policy:
  allow  - just do it (harmless things like opening apps or the weather)
  ask    - ask the first time; "yes" allows it until Maggie restarts, "always" remembers it, "no" refuses
  deny   - never (the user turned it off)

Some actions also confirm every single time no matter what (shutting down, sending email, typing for you,
closing windows). That is handled by each tool's own `confirm` rule.

Security: the AI can only *revoke* permissions (via the revoke_permission tool). Granting happens only
from the user's own answer to a permission question, so a web page or email can't talk Maggie into access.
"""
import json
import threading

from . import config

CATEGORIES = {
    #  name          default   can "always"?  what it covers (said to the user)
    "apps":        ("allow", True,  "open apps, websites, music and volume"),
    "info":        ("allow", True,  "look up weather, news and the web"),
    "personal":    ("allow", True,  "your reminders, calendar, memories and speaking style"),
    "files":       ("ask",   True,  "search, read and open the files in your folders"),
    "files_write": ("ask",   True,  "create new files in your folders"),
    "screen":      ("ask",   True,  "control your windows, keyboard and screen"),
    "email":       ("ask",   True,  "read and send your email"),
    "power":       ("ask",   False, "shut down, restart, sleep or sign out of your laptop"),
    "clipboard":   ("ask",   True,  "read what you've copied to the clipboard"),
    "messaging":   ("ask",   True,  "open your WhatsApp chats and send messages you ask for (I'll check each one with you)"),
    "screen_ai":   ("ask",   True,  "send screenshots to Google Gemini (or NVIDIA when Gemini is busy) so I can "
                                    "describe what's on your screen"),
    "writing":     ("ask",   True,  "copy the text you select, have the online AI rewrite it and paste it back"),
}

TOOL_CATEGORY = {
    # apps
    "open_app": "apps", "open_url": "apps", "web_search": "apps", "play_music": "apps",
    "media_control": "apps", "set_volume": "apps", "set_mute": "apps",
    "bluetooth": "apps", "wifi": "apps", "open_settings": "apps",  # turning off asks every time
    # info
    "get_weather": "info", "get_news": "info", "web_answer": "info",
    # personal
    "set_reminder": "personal", "list_reminders": "personal", "add_event": "personal", "list_events": "personal",
    "remember": "personal", "forget": "personal", "set_speaking_style": "personal",
    "revoke_permission": "personal", "permission_status": "personal", "request_permission": "personal",
    # files
    "allowed_folders": "files", "list_directory": "files", "search_files": "files", "find_folder": "files",
    "read_text_file": "files", "open_path": "files", "create_text_file": "files_write",
    # screen
    "list_windows": "screen", "focus_window": "screen", "close_window": "screen", "minimize_all": "screen",
    "press_keys": "screen", "type_text": "screen", "scroll": "screen", "take_screenshot": "screen",
    "send_screenshot": "screen",  # the picture goes only to the user's own Telegram
    "lock_screen": "screen",
    # email
    "read_recent_emails": "email", "draft_email": "email", "send_email": "email",
    # power
    "shutdown_pc": "power", "restart_pc": "power", "sleep_pc": "power", "sign_out": "power",
    "cancel_shutdown": "apps",  # cancelling is always allowed
    # new features
    "laptop_health": "info", "ai_usage": "info",
    "start_task": "info", "task_status": "info", "task_result": "info", "cancel_task": "info",
    "read_clipboard": "clipboard", "copy_to_clipboard": "apps",
    "set_timer": "personal", "set_alarm": "personal", "list_timers": "personal", "cancel_timer": "personal",
    "save_contact": "personal", "whatsapp_draft": "apps",  # opens a draft; the user presses send
    "whatsapp_send": "messaging",  # first time: permission; every message: "Send ... to ...?"
    "send_task_report": "messaging",  # sends a finished task's report through whatsapp_send (same checks)
    "fix_writing": "writing",  # the selected text goes to the online AI, so the first time it asks
    "merge_pdfs": "files_write", "photos_to_pdf": "files_write", "shrink_photos": "files_write",  # new files only
    "set_job_digest": "info", "job_digest_now": "info", "job_digest_status": "info", "stop_job_digest": "info",
    "show_job_digest": "info",
    "set_resume": "files", "prepare_application": "info",  # the kit is shown to the user; nothing is submitted
    # LinkedIn drafts only go to the user's own phone and screen; Maggie never posts anything
    "linkedin_post_now": "info", "revise_linkedin_post": "info", "show_linkedin_post": "info",
    "set_linkedin_posts": "info", "linkedin_post_settings": "info", "stop_linkedin_posts": "info",
    "remake_linkedin_poster": "info", "set_linkedin_poster": "info",
    "update_application": "personal", "my_applications": "personal",
    "read_screen": "screen", "describe_screen": "screen_ai",
    "ask_documents": "files", "index_documents": "files",
    "read_email": "email",
}

_PATH = config.ROOT / "permissions.json"
_lock = threading.Lock()
_session: set[str] = set()  # categories allowed until Maggie restarts


def _load() -> dict:
    try:
        return json.loads(_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(saved: dict):
    _PATH.write_text(json.dumps(saved, indent=2), encoding="utf-8")


def category_of(tool_name: str) -> str:
    return TOOL_CATEGORY.get(tool_name, "screen")  # unknown tools are treated as sensitive


def policy(category: str) -> str:
    default, can_always, _ = CATEGORIES.get(category, ("ask", False, ""))
    saved = _load().get(category)
    if saved == "deny":
        return "deny"
    if saved == "allow" and can_always:
        return "allow"
    if category in _session:
        return "allow"
    return default


def is_allowed(tool_name: str) -> bool:
    """True if the tool may run right now without asking (used by the command cache)."""
    return policy(category_of(tool_name)) == "allow"


def check(tool_name: str, ask) -> tuple[bool, str]:
    """Make sure the tool may run, asking the user if needed.

    ask(question, allow_always) must return "yes", "always" or "no".
    Returns (allowed, message for the AI if not allowed)."""
    cat = category_of(tool_name)
    pol = policy(cat)
    if pol == "allow":
        return True, ""
    _, can_always, what = CATEGORIES.get(cat, ("ask", False, "do that"))
    if pol == "deny":
        return False, (f"Permission denied: the user turned off access to {what}. They can turn it back on by "
                       "saying so (then call request_permission) or with Reset permissions in Maggie's right-click menu.")
    if cat == "power":
        return True, ""  # power actions confirm every single time in the tool itself
    question = f"To do that I need permission to {what}. Is that okay?"
    if can_always:
        question += " Say yes for now, always, or no."
    answer = ask(question, can_always)
    with _lock:
        if answer == "always" and can_always:
            saved = _load()
            saved[cat] = "allow"
            _save(saved)
            return True, ""
        if answer in ("yes", "always"):
            _session.add(cat)
            return True, ""
    return False, f"The user said no to letting you {what}. Don't try again unless they ask."


def request(category: str, ask) -> str:
    """The user (or the AI on their behalf) wants to allow a category: ask the user and save the answer."""
    if category not in CATEGORIES:
        return "Unknown permission."
    _, can_always, what = CATEGORIES[category]
    if category == "power":
        return "Shutdown and restart always ask you each time, so there's nothing to allow."
    question = f"Do you want me to be able to {what}? Say yes for now, always, or no."
    answer = ask(question, can_always)
    with _lock:
        saved = _load()
        if answer == "always" and can_always:
            saved[category] = "allow"
            _save(saved)
            return f"The user allowed you to {what} from now on."
        if answer in ("yes", "always"):
            saved.pop(category, None)  # lift a previous "deny"
            _save(saved)
            _session.add(category)
            return f"The user allowed you to {what} until Maggie restarts."
    return f"The user did not allow you to {what}."


def revoke(category: str):
    with _lock:
        _session.discard(category)
        saved = _load()
        saved[category] = "deny"
        _save(saved)


def reset() -> None:
    """Forget every saved answer (back to the defaults)."""
    with _lock:
        _session.clear()
        if _PATH.exists():
            _PATH.unlink()


def status() -> dict:
    return {cat: policy(cat) for cat in CATEGORIES}
