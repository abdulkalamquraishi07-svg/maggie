"""Talk to Maggie from your phone through a Telegram bot (free).

Setup: create a bot with @BotFather, put its token in .env as TELEGRAM_BOT_TOKEN and restart Maggie. Send the
bot any message: it replies with your Telegram user id. Put that in .env as TELEGRAM_ALLOWED_USERS and restart.
Only those users can control Maggie; everyone else is ignored.

Text and voice messages work. Questions like "Shut down the laptop?" arrive with Yes / Always / No buttons;
typing (or saying) yes or no works too, and sending something else counts as a no. Phone requests are answered
one at a time, in the order they were sent. Reminders, alarms, timers and finished background tasks (with the
whole report) are also sent to your phone.
"""
import os
import queue
import re
import threading
import time
from pathlib import Path

import httpx

from . import config, notify

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ALLOWED = {int(x) for x in os.getenv("TELEGRAM_ALLOWED_USERS", "").replace(" ", "").split(",") if x.isdigit()}
API = f"https://api.telegram.org/bot{TOKEN}"
ASK_TIMEOUT = 120  # seconds to wait for a Yes/No answer
MAX_TEXT = 3900  # Telegram allows 4096 characters per message; longer text is sent in several parts

_pending = {}  # question message id -> {"event", "answer", "chat", "always", "id", "text"}
_pending_lock = threading.Lock()
_requests: queue.Queue = queue.Queue()  # (chat id, text) waiting to be answered, oldest first


def enabled() -> bool:
    return bool(TOKEN)


def _call(method: str, http_timeout: float = 20, **params):
    # http_timeout is the HTTP request timeout; Telegram's own long-poll "timeout" rides along in **params
    r = httpx.post(f"{API}/{method}", json=params, timeout=http_timeout)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description', r.status_code)}")
    return data["result"]


def _chunks(text: str) -> list[str]:
    """Split long text at paragraph, line or word breaks so each part fits in one Telegram message."""
    text = (text or "").strip() or "…"
    parts = []
    while len(text) > MAX_TEXT:
        cut = text.rfind("\n\n", 0, MAX_TEXT)
        if cut < MAX_TEXT // 2:
            cut = text.rfind("\n", 0, MAX_TEXT)
        if cut < MAX_TEXT // 2:
            cut = text.rfind(" ", 0, MAX_TEXT)
        if cut <= 0:
            cut = MAX_TEXT
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    parts.append(text)
    return parts


def send(chat_id: int, text: str, buttons=None):
    """Send a message (in several parts if it's long; buttons go on the last). Returns the last message sent."""
    parts = _chunks(text)
    msg = None
    for i, part in enumerate(parts):
        params = {"chat_id": chat_id, "text": part}
        if buttons and i == len(parts) - 1:
            params["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        msg = _call("sendMessage", **params)
    return msg


def _notify_all(text: str):
    for uid in ALLOWED:
        send(uid, text)


def send_photo(chat_id: int, data: bytes, caption: str = "", filename: str = "screenshot.png"):
    """Send a picture. Telegram takes photos up to 10 MB with sensible proportions; anything it won't show as a photo
    goes as a file instead (which also keeps the full quality)."""
    last = None
    for method, field in (("sendPhoto", "photo"), ("sendDocument", "document")):
        try:
            r = httpx.post(f"{API}/{method}", data={"chat_id": str(chat_id), "caption": caption[:1000]},
                           files={field: (filename, data)}, timeout=90)
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            last = str(e)
            continue
        if body.get("ok"):
            return body["result"]
        last = body.get("description", r.status_code)
    raise RuntimeError(f"Telegram didn't take the picture: {last}")


def send_document(chat_id: int, path, caption: str = ""):
    """Send a file (a PDF, a PowerPoint file, ...) as it is. Bots can send files up to 50 MB."""
    p = Path(path)
    with open(p, "rb") as f:
        r = httpx.post(f"{API}/sendDocument", data={"chat_id": str(chat_id), "caption": caption[:1000]},
                       files={"document": (p.name, f)}, timeout=120)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if not body.get("ok"):
        raise RuntimeError(f"Telegram didn't take the file: {body.get('description', r.status_code)}")
    return body["result"]


def _photo_all(data: bytes, caption: str, filename: str):
    for uid in ALLOWED:
        send_photo(uid, data, caption, filename)


# ---------------------------------------------------------------- yes / no questions

_LABELS = {"yes": "✅ Yes", "always": "♾️ Always", "no": "❌ No"}
_TYPED = {  # short replies that answer an open question, typed or said in a voice note
    "yes": {"yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "send", "send it", "do it", "go ahead",
            "yes please", "yes send", "yes send it", "haan", "han", "haa", "ji", "haan ji", "ji haan", "kar do",
            "bhej do", "theek hai", "thik hai", "hau", "हाँ", "हां", "जी", "ठीक है", "भेज दो", "कर दो", "✅", "👍"},
    "always": {"always", "hamesha", "हमेशा", "♾️"},
    "no": {"no", "n", "nope", "nah", "don't", "dont", "cancel", "stop", "nahi", "nahin", "na", "mat", "mat karo",
           "rehne do", "nako", "nakko", "नहीं", "ना", "मत", "रहने दो", "❌", "👎"},
}


def _typed_answer(text: str):
    t = re.sub(r"\s+", " ", re.sub(r"[\s.!?,।]+$", "", (text or "").strip().lower()))
    return next((answer for answer, words in _TYPED.items() if t in words), None)


def _mark(q, label: str):
    """Show the answer under the question (editing the text also removes its buttons)."""
    try:
        _call("editMessageText", chat_id=q["chat"], message_id=q["id"], text=f"{q['text']}\n→ {label}")
    except Exception:
        pass


def _answer(q, answer: str):
    if answer == "always" and not q["always"]:
        answer = "yes"
    q["answer"] = answer if answer in _LABELS else "no"
    q["event"].set()
    _mark(q, _LABELS[q["answer"]])


def _open_question(chat_id):
    with _pending_lock:
        waiting = [q for q in _pending.values() if q["chat"] == chat_id and not q["event"].is_set()]
    return waiting[-1] if waiting else None


def _ask(chat_id):
    """Confirmation questions for a phone request: buttons on the phone (typing yes or no works too)."""
    def ask(question: str, allow_always: bool = False) -> str:
        buttons = [("✅ Yes", "yes")] + ([("♾️ Always", "always")] if allow_always else []) + [("❌ No", "no")]
        text = "❓ " + question
        msg = send(chat_id, text, buttons)
        q = {"event": threading.Event(), "answer": "no", "chat": chat_id, "always": allow_always,
             "id": msg["message_id"], "text": msg.get("text") or text}
        with _pending_lock:
            _pending[q["id"]] = q
        answered = q["event"].wait(ASK_TIMEOUT)
        with _pending_lock:
            _pending.pop(q["id"], None)
        if not answered:
            _mark(q, "⌛ No answer")
            send(chat_id, "No answer, so I didn't do it.")
            return "no"
        return q["answer"]
    return ask


# ---------------------------------------------------------------- answering

def _handle(brain, chat_id: int, text: str):
    try:
        _call("sendChatAction", chat_id=chat_id, action="typing")
    except Exception:
        pass
    said = []
    try:
        brain.respond_stream(f"(sent from my phone) {text}", said.append, confirm=_ask(chat_id))
        reply = " ".join(said).strip() or "Done."
    except Exception as e:
        from openai import RateLimitError

        reply = "I'm a bit busy right now. Try again in a minute." if isinstance(e, RateLimitError) else \
            "Sorry, something went wrong."
        print("telegram request error:", e, flush=True)
    print(f"(telegram) Maggie: {reply[:300]}", flush=True)  # so the log shows what the phone was told
    send(chat_id, reply)
    if config.TELEGRAM_SPEAK:
        from .speech import say

        say(reply)


def _worker(brain):
    """Answers phone requests one at a time, oldest first."""
    while True:
        chat_id, text = _requests.get()
        try:
            _handle(brain, chat_id, text)
        except Exception as e:
            print("telegram request error:", e, flush=True)


def _voice_to_text(file_id: str) -> str:
    info = _call("getFile", file_id=file_id)
    audio = httpx.get(f"https://api.telegram.org/file/bot{TOKEN}/{info['file_path']}", timeout=60).content
    from .speech import transcribe

    return transcribe(audio, filename="voice.ogg")


def _on_update(brain, u: dict):
    if "callback_query" in u:
        cq = u["callback_query"]
        if cq["from"]["id"] in ALLOWED and str(cq.get("data") or "").startswith("lip:"):  # a LinkedIn draft button
            from .tools import linkedin

            try:
                note = linkedin.on_button(cq)
            except Exception as e:
                print("linkedin button error:", e, flush=True)
                note = "Sorry, that didn't work. Try again."
            _call("answerCallbackQuery", callback_query_id=cq["id"], text=note[:190])
            return
        if cq["from"]["id"] in ALLOWED and str(cq.get("data") or "").startswith("rcp:"):  # a public-assistant card
            from . import receptionist

            try:
                note = receptionist.on_owner_action(cq)
            except Exception as e:
                print("public assistant button error:", e, flush=True)
                note = "Sorry, that didn't work. Try again."
            _call("answerCallbackQuery", callback_query_id=cq["id"], text=note[:190])
            return
        if cq["from"]["id"] in ALLOWED:
            with _pending_lock:
                q = _pending.get(cq["message"]["message_id"])
            if q and not q["event"].is_set():
                _answer(q, cq.get("data", "no"))
        _call("answerCallbackQuery", callback_query_id=cq["id"])
        return
    msg = u.get("message") or {}
    user, chat = msg.get("from", {}), msg.get("chat", {})
    if not user or chat.get("type") != "private":
        return  # private chats only
    uid = user["id"]
    if uid not in ALLOWED:
        print(f"(telegram: message from user {uid} ({user.get('first_name', '')}), not in TELEGRAM_ALLOWED_USERS)",
              flush=True)
        if not ALLOWED:  # first-time setup: tell the owner their id
            send(chat["id"], f"Hi! Your Telegram user id is {uid}. Put it in Maggie's .env as "
                             f"TELEGRAM_ALLOWED_USERS={uid} and restart Maggie.")
        return
    text = (msg.get("text") or "").strip()
    reply_to = (msg.get("reply_to_message") or {}).get("message_id")
    if reply_to and text and not text.startswith("/"):
        from . import receptionist

        if receptionist.is_linked(chat["id"], reply_to):  # an answer for someone who used the public assistant
            try:
                send(chat["id"], receptionist.on_owner_reply(chat["id"], reply_to, text))
            except Exception as e:
                print("public assistant reply error:", e, flush=True)
                send(chat["id"], "Sorry, I couldn't send that. Try again.")
            return
        from .tools import linkedin

        if linkedin.is_draft_msg(chat["id"], reply_to):  # changes to a LinkedIn draft ("make it shorter")
            try:
                send(chat["id"], linkedin.on_reply(chat["id"], reply_to, text))
            except Exception as e:
                print("linkedin reply error:", e, flush=True)
                send(chat["id"], "Sorry, I couldn't do that. Try again.")
            return
    if text in ("/start", "/help"):
        send(chat["id"], "Hi, it's Maggie. Send me a message or a voice note, like 'what's on my calendar today' "
                         "or 'play some music on the laptop'. /stop stops whatever I'm doing.")
        return
    if text == "/stop":
        while True:  # forget requests still waiting their turn
            try:
                _requests.get_nowait()
            except queue.Empty:
                break
        q = _open_question(chat["id"])
        if q:
            _answer(q, "no")
        brain.cancel.set()
        from .speech import stop_speaking

        stop_speaking()
        send(chat["id"], "Stopped.")
        return
    if not text and (msg.get("voice") or msg.get("audio")):
        f = msg.get("voice") or msg.get("audio")
        try:
            text = _voice_to_text(f["file_id"])
        except Exception as e:
            print("telegram voice error:", e, flush=True)
        if not text:
            send(chat["id"], "Sorry, I couldn't hear that voice note.")
            return
        send(chat["id"], f"🎙️ “{text}”")
    if not text:
        send(chat["id"], "I can read text and voice messages for now.")
        return
    q = _open_question(chat["id"])
    if q:
        typed = _typed_answer(text)
        if typed:  # "yes" / "no" answers the open question, same as tapping its button
            print(f"(telegram) You (answer): {text!r} -> {typed}", flush=True)
            _answer(q, typed)
            return
        _answer(q, "no")  # a new request instead: the open question counts as a no, then this one is answered
    print(f"(telegram) You: {text}", flush=True)
    _requests.put((chat["id"], text))


def start(brain):
    if not enabled():
        return
    threading.Thread(target=_worker, args=(brain,), daemon=True, name="telegram-requests").start()

    def loop():
        offset, errors = None, 0
        try:
            me = _call("getMe")
            print(f"(telegram: connected as @{me.get('username')}"
                  + ("" if ALLOWED else "; send it a message to get your user id") + ")", flush=True)
        except Exception as e:
            print("telegram: couldn't connect:", e, flush=True)
        if ALLOWED:
            notify.add_sink(_notify_all)
            notify.add_photo_sink(_photo_all)
        while True:
            try:
                params = {"timeout": 30, "allowed_updates": ["message", "callback_query"]}
                if offset:
                    params["offset"] = offset
                for u in _call("getUpdates", http_timeout=40, **params):
                    offset = u["update_id"] + 1
                    try:
                        _on_update(brain, u)
                    except Exception as e:
                        print("telegram update error:", e, flush=True)
                errors = 0
            except Exception as e:
                errors += 1
                if errors in (1, 10):
                    print("telegram polling problem (will keep retrying):", str(e)[:150], flush=True)
                time.sleep(min(60, 2 * errors))

    threading.Thread(target=loop, daemon=True, name="telegram").start()
