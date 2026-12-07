import os
import socket
import threading
import time

from openai import RateLimitError

from . import command_cache, config, permissions, wake
from .audio import record_until_silence
from .brain import Brain, is_poetry_request
from . import speech
from .speech import say, speak, speaker, stop_speaking, transcribe
from .tools.planner import start_reminder_loop

YES = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "go ahead", "do it", "send it", "allow", "fine",
    "हाँ", "हां", "हा", "हौ", "जी", "ठीक है", "कर दो", "भेज दो", "बिल्कुल", "haan", "han", "haa", "ji", "theek hai",
    "hau", "kar do", "chalega",
}
ALWAYS = {"always", "every time", "dont ask", "don't ask", "never ask", "permanently", "forever",
          "hamesha", "humesha", "हमेशा", "mat poocho", "मत पूछो"}
NO = {"no", "nope", "nah", "don't", "dont", "do not", "deny", "cancel", "stop", "not now", "never",
      "nahi", "nahin", "na", "mat", "nakko", "नहीं", "ना", "मत", "नक्को", "रहने दो", "rehne do"}
STOP = {
    "stop", "stop it", "stop talking", "enough", "quiet", "be quiet", "shut up", "cancel", "never mind",
    "nevermind", "bas", "ruko", "chup", "बस", "रुको", "रुक जाओ", "चुप", "चुप हो जाओ", "बस करो",
}
MEDIA_TOOLS = {"play_music", "open_path", "media_control"}  # after these, something may be playing out loud
QUIT = {"quit", "exit", "goodbye", "good bye", "bye maggie", "quit maggie", "close maggie"}  # not "shut down": that's the laptop


def _has(words: str, phrases) -> bool:
    padded = f" {words} "
    return any((f" {p} " in padded) if p.isascii() else (p in words) for p in phrases)


def parse_answer(answer: str, allow_always: bool) -> str:
    """'always', 'yes' or 'no' from a spoken answer. Anything unclear counts as no."""
    words = _clean_words(answer).replace(",", " ").replace(".", " ")
    if allow_always and _has(words, ALWAYS) and not _has(words, {"no", "nahi", "नहीं"}):
        return "always"
    if _has(words, NO) and not _has(words, {"no problem", "why not"}):
        return "no"
    return "yes" if _has(words, YES) else "no"

ui = None  # FloatingUI, set in main()
_timing: dict[str, float] = {}  # for the "(time: ...)" lines in the log


def _state(s):
    if ui:
        ui.set_state(s)


def _clean_words(text: str) -> str:
    return text.lower().strip(" .!?,।")


def listen(wait_seconds: float = 6, retry_if_unclear: bool = False, settle: bool = True,
           strict: bool = False) -> str:
    """Record and transcribe. With retry_if_unclear, she says so and listens once more when the audio
    had sound but no clear words (instead of silently giving up)."""
    text = _listen_once(wait_seconds, settle, strict)
    if not text and retry_if_unclear and speech.last_unclear[0]:
        speak("Sorry, I didn't catch that. Could you say it again?")
        text = _listen_once(wait_seconds, True)
    return text


def _listen_once(wait_seconds: float, settle: bool = True, strict: bool = False) -> str:
    speech.last_unclear[0] = False
    if settle:
        time.sleep(0.15)  # let her own voice fade so it isn't recorded
    _state("listening")
    wav = record_until_silence(start_timeout=wait_seconds)
    _state("idle")
    if not wav:
        return ""
    _state("thinking")
    _timing["heard"] = time.time()
    try:
        text = transcribe(wav, strict=strict)
        _timing["transcribed"] = time.time()
        print(f"(time: speech-to-text {_timing['transcribed'] - _timing['heard']:.1f}s)", flush=True)
        return text
    except Exception as e:
        print("transcription error:", e, flush=True)
        speak("Sorry, I couldn't hear that properly.")
        return ""
    finally:
        _state("idle")


def voice_confirm(question: str, allow_always: bool = False) -> str:
    """Ask out loud; returns 'yes', 'always' or 'no'. If she can't hear an answer, she asks once more."""
    for attempt in range(2):
        speak(question if attempt == 0 else "Sorry, I didn't catch that. Yes or no?")
        heard = listen()
        if heard:
            result = parse_answer(heard, allow_always)
            print(f"You (answer): {heard!r} -> {result}", flush=True)
            return result
    return "no"


def interrupt(brain):
    brain.cancel.set()
    stop_speaking()


def run_turn(brain, text: str) -> str:
    """Answer one voice command. Returns "done", "interrupted" (wake word / hotkey: she listens again)
    or "stopped" (the user said stop: she goes back to waiting)."""
    if ui:
        ui.show("you", text)
    _state("thinking")
    _voice_stop.clear()
    worker = threading.Thread(target=_respond, args=(brain, text, voice_confirm), daemon=True)
    worker.start()
    # While she works and talks, keep listening for the wake word / hotkey (and the stop listener) so the
    # user can cut in.
    woke = wake.wait_for_wake(
        stop_when=lambda: _voice_stop.is_set() or (not worker.is_alive() and not speaker.busy()),
        on_stop_word=_on_stop_word)
    result = "done"
    if _voice_stop.is_set():
        interrupt(brain)
        result = "stopped"
    elif woke:
        print("(interrupted)", flush=True)
        interrupt(brain)
        result = "interrupted"
    if result != "done":
        worker.join(timeout=5)
    _state("idle")
    return result


_voice_stop = threading.Event()  # set by the stop-word listener


def _usage_for_meter():
    from . import usage

    s = usage.summary()
    lines = [f"AI left today: {s['percent_left']}%"]
    for r in s["routes"]:
        unit = "k tokens" if r["kind"] == "tokens" else " requests"
        div = 1000 if r["kind"] == "tokens" else 1
        lines.append(f"{r['route'].split(':')[0]} {r['route'].split(':')[-1].replace('openai/', '')}: "
                     f"{r['left'] // div}{unit} left of {r['limit'] // div}")
    return s["percent_left"], "\n".join(lines)


def _on_stop_word():
    """Called by the wake listener when it hears "stop / ruko / bas / chup" while Maggie is busy."""
    _voice_stop.set()


def _respond(brain, text, confirm):
    started = time.time()
    first = []

    def timed(s, **kw):
        if not first:
            first.append(time.time())
            print(f"(time: AI reply ready {first[0] - started:.1f}s after the request)", flush=True)
        say(s, **kw)

    try:
        if is_poetry_request(text):  # recite slowly, with a pause after every line (misra)
            def out(s):
                lines = [l.strip(" ,") for l in s.replace("\r", "").split("\n") if l.strip(" ,")]
                for i, line in enumerate(lines):
                    timed(line, speed=config.POETRY_SPEED, pause=0.9 if i == len(lines) - 1 else 0.5)
        else:
            out = timed
        brain.respond_stream(text, out, confirm=confirm)
    except RateLimitError as e:
        from .brain import groq_wait_seconds, is_daily_limit

        wait = groq_wait_seconds(e) or 0
        print(f"error: AI rate limit ({'daily' if is_daily_limit(e) else 'per minute'}), wait {wait:.0f}s", flush=True)
        if is_daily_limit(e):
            mins = max(1, round(wait / 60))
            say(f"I've used up the free AI limit for now. Please try again in about {mins} minute{'s' if mins > 1 else ''}.")
        else:
            say("I'm a bit busy right now. Give me a few seconds and ask again.")
    except Exception as e:
        print("error:", e, flush=True)
        say("Sorry, something went wrong.")


def typed_command(brain, text: str):
    """Command typed into the floating box: same brain, confirmations as a dialog."""
    print(f"(typed) You: {text}", flush=True)  # typed requests weren't in the log, which hid what changed settings
    speech.prepare_voice()

    def work():
        _respond(brain, text, ui.ask)
    threading.Thread(target=work, daemon=True).start()


def voice_loop(brain):
    while True:
        _state("idle")
        wake.wait_for_wake()
        speech.prepare_voice()  # move the voice to the graphics card while the user is still talking
        if speaker.busy():  # woke her while she was talking (e.g. a typed reply): stop first
            interrupt(brain)
        if config.WAKE_REPLY == "yes":
            speak("Yes?")
        else:
            speech.chime()  # quicker than saying "Yes?": she starts listening straight away
        text = listen(retry_if_unclear=True, settle=config.WAKE_REPLY == "yes")
        # Conversation mode: keep listening for follow-ups until FOLLOWUP_SECONDS of silence.
        while text:
            print("You:", text, flush=True)
            words = _clean_words(text)
            if words in STOP:
                interrupt(brain)
                break
            if words in QUIT:
                speak("Goodbye.")
                quit_maggie()
                return
            outcome = run_turn(brain, text)
            if outcome == "stopped":
                print("(stopped by voice)", flush=True)
                break  # back to waiting for the wake word
            if outcome == "interrupted":
                text = listen(retry_if_unclear=True)  # listen straight away for the new request
                continue
            if brain.last_tools & MEDIA_TOOLS:
                break  # music or a video is playing: don't record it as the user's next sentence
            # Follow-up: the user may be talking to someone else or a video may be playing, so only clear
            # speech counts, and unclear sound just ends the conversation quietly.
            text = listen(wait_seconds=config.FOLLOWUP_SECONDS, strict=True)
        print("(back to waiting)", flush=True)


def quit_maggie():
    stop_speaking()
    if ui:
        ui.quit()
    threading.Timer(1.0, lambda: os._exit(0)).start()


def _single_instance():
    """Exit if another Maggie is already running (e.g. started at login and by hand)."""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 47653))
    except OSError:
        print("Maggie is already running.", flush=True)
        raise SystemExit(0)
    return s  # keep a reference so the port stays bound


def _warm_up():
    from .speech import _audio_chunks, _load_xtts

    issues = config.problems()
    for issue in issues:
        print("SETUP PROBLEM:", issue, flush=True)
    try:
        _load_xtts()
        for phrase in ("Yes?", "Okay.", "Goodbye.", "Sorry, I didn't catch that. Yes or no?",
                       "Sorry, I didn't catch that. Could you say it again?", "Okay, I won't do that.",
                       "One moment."):
            for _ in _audio_chunks(phrase, lambda: True):  # pre-make common phrases so they're instant
                pass
    except Exception as e:
        print("voice failed to load:", e, flush=True)
    speak("I'm ready." if not issues else "I'm running, but something needs setting up. Check the log.")


def main():
    global ui
    _lock = _single_instance()  # noqa: F841
    # Import torch once here, before the background threads start: two threads importing it at the same
    # moment leaves it half-loaded ("partially initialized module 'torch'") and breaks the wake word.
    import torch  # noqa: F401
    brain = Brain(voice_confirm)
    threading.Thread(target=_warm_up, daemon=True).start()
    start_reminder_loop(speak)
    wake.warm_up()
    from . import mcp_client, telegram_bot
    from .tools import docs, timers

    mcp_client.start()  # MCP tool servers (mcp_servers.json) connect in the background
    timers.start_loop(speak)  # timers and alarms
    from .tools import jobdigest

    jobdigest.start_loop(speak)  # the daily job digest, if one is set up
    from .tools import linkedin

    linkedin.start_loop(speak)  # the daily LinkedIn post draft, if set up
    docs.start_background()  # keep the "ask your documents" index up to date (gently, in the background)
    # Phone control, if TELEGRAM_BOT_TOKEN is set. Phone requests get their own brain (own conversation, own stop,
    # own queue): what the laptop mic hears never mixes into a phone chat, the wake word can't cut off a phone reply,
    # and neither one waits for the other.
    telegram_bot.start(Brain(lambda question, allow_always=False: "no"))
    from . import receptionist

    receptionist.start()  # the owner's public assistant (a separate bot with no tools), if PUBLIC_BOT_TOKEN is set
    from . import tasks

    tasks.start_worker(speak)  # long background jobs (research/compare/report); resumes any left by a restart
    from .tools.system import warm_up_apps

    warm_up_apps()  # read the Start menu in the background so "open WhatsApp" is instant

    if config.SHOW_ICON:
        from .ui import FloatingUI

        ui = FloatingUI(
            on_command=lambda t: typed_command(brain, t),
            on_talk=wake.trigger,
            on_stop=lambda: interrupt(brain),
            on_clear_cache=command_cache.clear,
            on_quit=quit_maggie,
            is_speaking=speaker.busy,
            on_reset_permissions=permissions.reset,
            get_usage=_usage_for_meter,
        )
        speaker.on_text = lambda t: ui.show("maggie", t)

    def _first_audio():
        if "heard" in _timing:
            print(f"(time: TOTAL {time.time() - _timing.pop('heard'):.1f}s from you finishing to her first word)",
                  flush=True)
    speaker.on_first_audio = _first_audio
    from .audio import warm_up as _warm_vad

    _warm_vad()  # load the speech detector now, not on the first command

    print(f"Maggie is running. Activate: {wake.mode()}" + (" or click the icon." if ui else "."), flush=True)
    if ui:
        threading.Thread(target=voice_loop, args=(brain,), daemon=True).start()
        ui.run()  # Tk must run on the main thread
        quit_maggie()
    else:
        voice_loop(brain)


if __name__ == "__main__":
    main()

