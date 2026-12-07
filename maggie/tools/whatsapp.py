"""WhatsApp.
- whatsapp_send: opens WhatsApp Desktop, searches the contact by name, opens that chat (checking it's the right
  one), types the message, reads back who and what, and sends only when the user says yes.
- whatsapp_draft: opens WhatsApp with a message ready, for the user to send (by number, or pick the chat).
WhatsApp is driven through Windows UI Automation (its accessibility labels), so nothing is typed blindly.
"""
import ctypes
import os
import re
import sqlite3
import subprocess
import threading
import time
from urllib.parse import quote

from .. import config
from ..registry import DECLINED, S, ask_user, tool

_lock = threading.Lock()


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS contacts(name TEXT PRIMARY KEY COLLATE NOCASE, phone TEXT)")
    return c


def _phone(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:  # Indian mobile without country code
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    return digits if 11 <= len(digits) <= 15 else None


def find_contact(name: str):
    with _lock, _db() as c:
        row = c.execute("SELECT name, phone FROM contacts WHERE name=?", (name.strip(),)).fetchone()
        if not row:
            rows = c.execute("SELECT name, phone FROM contacts WHERE name LIKE ?", (f"%{name.strip()}%",)).fetchall()
            row = rows[0] if len(rows) == 1 else None
    return row


@tool("Save a contact's phone number so WhatsApp drafts can go straight to them.",
      {"name": S("Contact name, e.g. 'Rahul' or 'Mom'"), "phone": S("Phone number, e.g. 98765 43210")},
      ["name", "phone"])
def save_contact(name: str, phone: str):
    p = _phone(phone)
    if not p:
        return "That doesn't look like a phone number."
    with _lock, _db() as c:
        c.execute("INSERT OR REPLACE INTO contacts(name, phone) VALUES (?, ?)", (name.strip(), p))
    return f"Saved {name}."


@tool("Open WhatsApp with a message ready for the USER to send themselves (only when they want to check or send it "
      "themselves). 'to' is a saved number's name or a phone number; empty lets them pick the chat. To actually send "
      "a message to someone, use whatsapp_send instead.",
      {"message": S("The message text, written the way the user would say it"),
       "to": S("Contact name or phone number (optional)")}, ["message"])
def whatsapp_draft(message: str, to: str = ""):
    phone, who = None, None
    if to:
        phone = _phone(to)
        if not phone:
            row = find_contact(to)
            if row:
                who, phone = row
        if not phone:
            return (f"I don't have a number for {to}. Tell me their number and I'll save it, or say 'just open it' "
                    "and you can pick the chat.")
    uri = "whatsapp://send?" + (f"phone={phone}&" if phone else "") + "text=" + quote(message)
    try:
        os.startfile(uri)  # opens WhatsApp Desktop; text is URL-encoded, no shell
    except OSError:
        return "Error: WhatsApp Desktop doesn't seem to be installed."
    return (f"The message to {who or to} is ready in WhatsApp. Press Enter to send it." if phone
            else "WhatsApp is open with the message ready. Pick the chat, then press send.")


# ---------------------------------------------------------------- sending through WhatsApp Desktop

_wa_lock = threading.Lock()
user32 = ctypes.WinDLL("user32")  # private copies: uiautomation uses the shared ones
kernel32 = ctypes.WinDLL("kernel32")
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
user32.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
user32.IsIconic.argtypes = [ctypes.c_void_p]
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ulong, ctypes.c_void_p]
_SKIP_NAMES = ("contact info", "type a message", "search", "new chat", "menu", "chats", "calls", "status",
               "channels", "communities", "meta ai", "unread", "more lists", "archived")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s\u0900-\u097f]", " ", (s or "").lower())).strip()


def _plain(s: str) -> str:
    return re.sub(r"[{}]", "", s or "").strip()  # braces are key codes for SendKeys


def _ua():
    import uiautomation as auto

    return auto


def _wa_window(auto, timeout: float = 0.0):
    """WhatsApp Desktop's main window (checked by process, so a WhatsApp Web tab in a browser is never used)."""
    import psutil

    end = time.time() + timeout
    while True:
        for w in auto.GetRootControl().GetChildren():
            try:
                if w.ControlTypeName == "WindowControl" and "whatsapp" in (w.Name or "").lower() \
                        and "whatsapp" in psutil.Process(w.ProcessId).name().lower():
                    return w
            except Exception:
                continue
        if time.time() >= end:
            return None
        time.sleep(0.5)


def _name(c) -> str:
    """An element's label, or "" if it changed or vanished while we looked (WhatsApp redraws constantly)."""
    try:
        return (c.Name or "").strip()
    except Exception:
        return ""


def _type(c) -> str:
    try:
        return c.ControlTypeName
    except Exception:
        return ""


def _walk(root, depth):
    """Like WalkControl, but a part of the page vanishing mid-walk just ends that walk instead of crashing."""
    auto = _ua()
    try:
        for c, _ in auto.WalkControl(root, maxDepth=depth):
            yield c
    except Exception:
        return


def _find(root, pred, timeout: float = 0.0, depth: int = 45):
    end = time.time() + timeout
    while True:
        for c in _walk(root, depth):
            try:
                if pred(c):
                    return c
            except Exception:
                continue
        if time.time() >= end:
            return None
        time.sleep(0.3)


def _find_all(root, pred, depth: int = 45, limit: int = 60):
    out = []
    for c in _walk(root, depth):
        try:
            if pred(c):
                out.append(c)
                if len(out) >= limit:
                    break
        except Exception:
            continue
    return out


def _is_front(win) -> bool:
    """Is a WhatsApp window (the main one or one of its pop-ups) in front, so keys go to WhatsApp?"""
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(fg), ctypes.byref(pid))
    try:
        return pid.value == win.ProcessId
    except Exception:
        return False


def _bring_front(win) -> bool:
    """Put WhatsApp in front so keys reach it. uiautomation's SetActive does the heavy lifting (restore, the
    Alt/AttachThreadInput focus-steal dance Windows requires); a manual SetForegroundWindow is the fallback."""
    hwnd = win.NativeWindowHandle
    for attempt in range(3):
        if _is_front(win):
            return True
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            win.SetActive(waitTime=0.1)
        except Exception:
            pass
        for _ in range(16):
            if _is_front(win):
                return True
            time.sleep(0.05)
        fg = user32.GetForegroundWindow()  # fallback: borrow input from whatever's in front
        me = kernel32.GetCurrentThreadId()
        other = user32.GetWindowThreadProcessId(ctypes.c_void_p(fg), None) if fg else 0
        attached = bool(other and other != me and user32.AttachThreadInput(me, other, 1))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(me, other, 0)
        time.sleep(0.2)
    return _is_front(win)


def _focus(win, ctrl) -> bool:
    """WhatsApp in front with real keyboard focus in ctrl. SetActive (which WhatsApp's web search needs to
    actually filter) runs first; then a click moves the caret into the web input."""
    if not _bring_front(win):
        return False
    try:
        ctrl.Click(simulateMove=False, waitTime=0.1)  # caret into the web input
    except Exception:
        try:
            ctrl.SetFocus()
        except Exception:
            pass
    time.sleep(0.15)
    return _is_front(win)


def _value(ctrl) -> str | None:
    """Text inside an edit box, or None if it can't be read."""
    try:
        vp = ctrl.GetValuePattern()
        if vp:
            return vp.Value or ""
    except Exception:
        pass
    try:
        tp = ctrl.GetTextPattern()
        if tp:
            return tp.DocumentRange.GetText(-1) or ""
    except Exception:
        pass
    return None


def _paste(auto, text: str):
    from .clipboard import get_text, set_text

    before = get_text()
    set_text(text)
    time.sleep(0.1)
    auto.SendKeys("{Ctrl}v", waitTime=0.3)
    time.sleep(0.3)
    if isinstance(before, str):
        set_text(before)  # put back what the user had copied


def _clear(auto, win, ctrl):
    if _focus(win, ctrl):
        auto.SendKeys("{Ctrl}a{Del}", waitTime=0.15)


def _matches(name: str, query: str) -> bool:
    """A chat/contact name for this query: 'Farhan' matches 'Farhan' and 'Farhan Ali', not a message that
    merely mentions Farhan."""
    n, q = _norm(name), _norm(query)
    if not n or not q or len(name) > 50 or n.startswith(_SKIP_NAMES):
        return False
    return n == q or n.startswith(q + " ") or (set(q.split()) <= set(n.split()[:4]) and len(n.split()) <= 5)


def _results(win, query: str, wait: float = 4.0):
    """Chat/contact buttons in the search results whose name matches, de-duplicated by name."""
    end = time.time() + wait
    while True:
        found = {}
        for c in _find_all(win, lambda c: _type(c) == "ButtonControl" and _matches(_name(c), query)):
            n = _name(c)
            if n:
                found.setdefault(n, c)
        if found or time.time() >= end:
            return found
        time.sleep(0.4)


def _find_search(win, timeout: float = 8):
    """WhatsApp's chat search box. By label normally; if WhatsApp's wording changes, the top-left edit box."""
    box = _find(win, lambda c: _type(c) == "EditControl" and "search" in _name(c).lower(), timeout=timeout)
    if box is not None:
        return box
    edits = _find_all(win, lambda c: _type(c) == "EditControl" and "type a message" not in _name(c).lower())
    top_left = []
    for e in edits:
        try:
            r = e.BoundingRectangle
            if r.width() > 60 and r.top < win.BoundingRectangle.top + win.BoundingRectangle.height() * 0.4:
                top_left.append((r.left + r.top, e))
        except Exception:
            continue
    return min(top_left, key=lambda t: t[0])[1] if top_left else None


def _open_result(win, chosen: str, query: str) -> bool:
    """Click the search result for `chosen` (found again just before, since results go stale quickly)."""
    for _ in range(3):
        btn = _results(win, query, wait=1.5).get(chosen)
        if btn is None:
            return False
        try:
            btn.GetInvokePattern().Invoke()  # like clicking it, without moving the mouse
            return True
        except Exception:
            time.sleep(0.4)
    return False


def _compose_for(win, chat: str, wait: float = 6.0):
    """The message box of the open chat, only if that chat is `chat` (its label is 'Type a message to <name>')."""
    want = _norm(chat)
    return _find(win, lambda c: _type(c) == "EditControl" and _name(c).lower().startswith("type a message")
                 and _norm(re.sub(r"(?i)^type a message( to)?", "", _name(c))) == want, timeout=wait)


@tool("Send a WhatsApp message to someone. Opens their chat with the message typed in, reads back exactly who and "
      "what, and sends only after the user says yes. Works best for a saved contact or a phone number; for a new "
      "name it tries to find the chat and asks for the number if it can't. Use this to message/text/WhatsApp anyone.",
      {"contact": S("The person's name (e.g. 'Farhan') or phone number"),
       "message": S("The message, written the way the user would say it")}, ["contact", "message"])
def whatsapp_send(contact: str, message: str):
    contact = re.sub(r"(?i)'s\b", "", contact or "").strip()
    message = (message or "").strip()
    if not contact or not message:
        return "Tell me who to send it to and what to say."

    # Resolve a phone number: the text itself, or a saved contact. A number gives the reliable deep-link path.
    phone = _phone(contact)
    who = contact
    if not phone:
        row = find_contact(contact)
        if row:
            who, phone = row
    if phone:
        return _send_by_number(who, phone, message)
    # No number: try to find the chat by name (best effort), else ask for the number.
    return _send_by_name(contact, message)


def _ask_send(who: str, message: str) -> bool:
    if len(message) <= 140:
        question = f'Send "{message}" to {who} on WhatsApp?'
    else:
        start = re.sub(r"[*_]", "", message[:110]).strip()
        question = f'Send this {len(message):,}-character message to {who} on WhatsApp? It starts: "{start}..."'
    return ask_user(question) in ("yes", "always")


_LINK_MAX = 1500  # longer messages (URL-encoded) don't ride in the whatsapp:// link: links have a length limit


def _is_compose(c) -> bool:
    return _type(c) == "EditControl" and "type a message" in _name(c).lower()


def _head(message: str) -> str:
    """The first words of a long message: small enough for the link, distinctive enough to recognise."""
    head = message.strip()[:80]
    return head.rsplit(None, 1)[0] if len(message.strip()) > 80 and " " in head else head


def _paste_over(auto, win, head: str, message: str):
    """Wait until the link's first words are in the open chat's message box (proof that the right chat is open),
    then select them and paste the whole message over them. Returns the message box, or None if that didn't work
    (anything pasted is cleared again, so nothing half-done is left behind)."""
    want, box, end = _norm(head), None, time.time() + 10
    while time.time() < end:  # WhatsApp takes a moment to switch chats and fill in the link's text
        box = _find(win, _is_compose, timeout=1)
        v = _value(box) if box is not None else None
        if v and want and want in _norm(v):
            break
        time.sleep(0.4)
    else:
        return None
    if not _focus(win, box):
        return None
    auto.SendKeys("{Ctrl}a", waitTime=0.15)
    _paste(auto, message)
    typed = _value(box) or ""
    if _norm(message)[:40] in _norm(typed) and len(typed) >= 0.8 * len(message):
        return box
    _clear(auto, win, box)
    return None


def _send_by_number(who: str, phone: str, message: str) -> str:
    """Reliable path: the whatsapp:// link opens the exact chat with the message pre-typed and WhatsApp in front.
    A long message (like a report) goes in two steps: the link carries only its first words, then the whole message
    is pasted over them once they show up in that chat."""
    auto = _ua()
    with _wa_lock, auto.UIAutomationInitializerInThread():
        if not _ask_send(who, message):
            return f"{DECLINED} Okay, I won't send it."
        long_msg = len(quote(message)) > _LINK_MAX
        head = _head(message) if long_msg else message
        os.startfile("whatsapp://send?phone=" + phone + "&text=" + quote(head))  # opens + foregrounds WhatsApp
        win = _wa_window(auto, timeout=20)
        if win is None:
            return "Error: WhatsApp didn't open."
        compose = _find(win, _is_compose, timeout=12)
        if compose is None:
            if long_msg:
                return f"I opened {who}'s chat but couldn't find the message box, so I didn't send the message."
            return (f"I've opened WhatsApp with your message to {who} ready. Press Enter to send it "
                    "(I couldn't find the send button).")
        if long_msg:
            compose = _paste_over(auto, win, head, message)
            if compose is None:
                return (f"I opened {who}'s chat but couldn't put the whole message in, so I sent nothing. "
                        "Its first words may still be in the message box.")
        else:
            for _ in range(3):
                if _focus(win, compose):
                    break
                time.sleep(0.4)
        send = _find(win, lambda c: _type(c) == "ButtonControl" and _norm(_name(c)) == "send", timeout=3)
        try:
            if send is not None:
                send.GetInvokePattern().Invoke()
            else:
                auto.SendKeys("{Enter}", waitTime=0.2)
        except Exception:
            return f"The message to {who} is ready in WhatsApp. Press Enter to send it."
        for _ in range(12):
            time.sleep(0.3)
            v = _value(compose)
            if v is not None and not v.strip():
                return f"Sent to {who} on WhatsApp."
        return f"I pressed send for {who}. Have a quick look in WhatsApp to be sure it went."


_ROW_TAIL = re.compile(r"\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|Today|Yesterday|\d{1,2}:\d{2})", re.I)


def _chat_name(row_label: str) -> str:
    """A chat-list row reads '<chat name> <weekday/time> <message preview>'. Keep the chat name."""
    return _ROW_TAIL.split(row_label.strip(), 1)[0].strip()


def _visible_chats(win, contact: str) -> dict:
    """Open chats already in the list whose name matches. These need no typing: selecting the row opens the chat.
    Returns {chat name: row control}."""
    found = {}
    for c in _find_all(win, lambda c: _type(c) == "DataItemControl", limit=400):
        name = _chat_name(_name(c))
        if not name or not _matches(name, contact):
            continue
        try:
            if c.GetPattern(_ua().PatternId.SelectionItemPattern):  # the real, clickable row (not a sub-part)
                found.setdefault(name, c)
        except Exception:
            continue
    return found


def _open_row(win, row, chat_name: str) -> bool:
    """Open a chat-list row and confirm the chat that opened really is chat_name (its compose box is labelled
    'Type a message to <name>')."""
    for _ in range(2):
        try:
            row.GetSelectionItemPattern().Select()
        except Exception:
            if not _invoke(row):
                return False
        if _compose_for(win, chat_name, wait=4) is not None:
            return True
    return False


def _invoke(ctrl) -> bool:
    try:
        ctrl.GetInvokePattern().Invoke()  # like clicking it, without moving the mouse
        return True
    except Exception:
        return False


def _send_by_name(contact: str, message: str) -> str:
    auto = _ua()
    with _wa_lock, auto.UIAutomationInitializerInThread():
        win = _wa_window(auto)
        if win is None:
            from .system import _find_app, _installed_apps

            name = _find_app("WhatsApp")
            if not name:
                return "Error: WhatsApp Desktop doesn't seem to be installed."
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{_installed_apps()[name]}"])
            win = _wa_window(auto, timeout=20)
            if win is None:
                return "Error: WhatsApp didn't open."
        front = _bring_front(win)  # early: Windows only briefly lets a background app take the foreground

        # 1) the chat list on screen (recent chats): fast and reliable, nothing typed
        found, via_search = _visible_chats(win, contact), False
        search = None
        # 2) otherwise, WhatsApp's search (best effort: it only reacts to real typing)
        if not found and front:
            search = _find_search(win, timeout=4)
            if search is not None:
                for q in dict.fromkeys([contact] + ([contact.split()[0]] if len(contact.split()) > 1 else [])):
                    if not _focus(win, search):
                        break
                    auto.SendKeys("{Ctrl}a{Del}", waitTime=0.1)
                    auto.SendKeys(_plain(q), interval=0.03, waitTime=0.3)
                    found = _results(win, q, wait=2.5)
                    if found:
                        via_search = True
                        break
                if not found:
                    _clear(auto, win, search)
        if not found:
            return (f"I couldn't find {contact}'s chat in WhatsApp. If you tell me {contact}'s number once, "
                    "I'll remember it and can message them any time.")
        exact = [n for n in found if _norm(n) == _norm(contact)]
        chosen = exact[0] if len(exact) == 1 else (next(iter(found)) if len(found) == 1 and not exact else None)
        if chosen is None:
            if search is not None:
                _clear(auto, win, search)
            return f"I found more than one chat for {contact}: {', '.join(list(found)[:6])}. Which one?"
        if not _invoke(found[chosen]):
            return f"I found {chosen} but couldn't open the chat. Tell me their number and I'll remember it."
        if via_search and search is not None:
            _clear(auto, win, search)
        compose = _compose_for(win, chosen, wait=6)  # also proves the open chat really is `chosen`
        if compose is None:
            return f"I opened {chosen} but couldn't find the message box. Tell me their number and I'll remember it."
        if not _focus(win, compose):
            return "Error: I couldn't focus WhatsApp, so I didn't type anything."
        existing = _value(compose)
        if existing and existing.strip() and _norm(existing) != _norm(message):
            return f"There's already unsent text in {chosen}'s chat, so I left it alone. Clear it and ask me again."
        if existing and existing.strip():
            auto.SendKeys("{Ctrl}a{Del}", waitTime=0.1)
        _paste(auto, message)
        typed = _value(compose)
        if typed is not None and _norm(message)[:15] and _norm(message)[:15] not in _norm(typed):
            _clear(auto, win, compose)
            return "Error: the message didn't type correctly, so I cleared it and sent nothing."
        if not _ask_send(chosen, message):
            _clear(auto, win, compose)
            return f"{DECLINED} Not sent; I cleared it from {chosen}'s chat."
        if _compose_for(win, chosen, wait=1.0) is None:
            return f"{DECLINED} The open chat changed while I asked, so I didn't send it."
        send = _find(win, lambda c: _type(c) == "ButtonControl" and _norm(_name(c)) == "send", timeout=2)
        try:
            if send is not None:
                send.GetInvokePattern().Invoke()
            elif _focus(win, compose):
                auto.SendKeys("{Enter}", waitTime=0.2)
        except Exception:
            return f"The message to {chosen} is typed in WhatsApp. Press Enter to send it."
        for _ in range(12):
            time.sleep(0.3)
            v = _value(compose)
            if v is not None and not v.strip():
                _remember_number_hint(chosen)
                return f"Sent to {chosen} on WhatsApp."
        return f"I pressed send for {chosen}. Have a quick look in WhatsApp to be sure it went."


def _remember_number_hint(name):
    pass  # placeholder: names that worked could be cached later
