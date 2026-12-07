"""Daily job digest: at set times every day, search the web for new openings that match what the user wants and
send the best few to their phone (Telegram). It's also saved as a web page in tasks_output and opened on the laptop
screen, with clickable links ("show my job digest" opens the latest one again).

- An opening that was sent once is never sent again.
- Links come only from the search results (the AI picks and describes them, it can't make links up).
- Settings live in maggie.db. A digest missed while the laptop was off or asleep goes out when Maggie next runs that
  day; if the web search fails (no internet), it tries again in 30 minutes, up to three times.
"""
import ctypes
import os
import re
import sqlite3
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .. import config, notify
from ..registry import S, tool

MAX_PICKS = 6  # one place; with several places, 8
PICK_PROMPT = (
    "You pick job openings for one person from web search results. Reply with ONLY a JSON array, no other text. "
    'Each item: {"title": "...", "company": "...", "location": "...", "url": "...", "why": "one short line on why it '
    'fits"}. Rules: at most %d items, best first. Prefer specific openings (one role at one company). Add a job-board '
    "page that lists several openings only if there aren't enough specific ones, and at most 2 such pages. Skip "
    "articles, salary pages, courses, interview tips and anything not about hiring. Skip openings that clearly don't "
    "fit the person's experience (for example internships or fresher-only roles for someone experienced, or 10+ "
    "years for someone with 3). Copy url exactly from the results. Use only facts shown in the results (company or "
    'location "" if not shown). Never invent openings. If nothing fits, reply [].')
_lock = threading.Lock()
_busy = threading.Lock()  # one digest at a time
_speak = None


def _db():
    c = sqlite3.connect(config.DB_PATH, timeout=10)
    c.execute("PRAGMA busy_timeout=10000")
    c.execute("CREATE TABLE IF NOT EXISTS job_digest(id INTEGER PRIMARY KEY CHECK (id = 1), roles TEXT, "
              "location TEXT, experience TEXT, skills TEXT, at TEXT, enabled INTEGER, last_run TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS job_digest_seen(url TEXT PRIMARY KEY, title TEXT, sent TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS job_digest_items(sent TEXT, n INTEGER, title TEXT, company TEXT, "
              "location TEXT, url TEXT, why TEXT, PRIMARY KEY (sent, n))")  # each digest's numbered list
    return c


def digest_items(digests: int = 1) -> list[dict]:
    """The openings of the latest digest(s), newest digest first, each with its number ('n') in that digest."""
    with _lock, _db() as c:
        sent = [r[0] for r in c.execute("SELECT DISTINCT sent FROM job_digest_items ORDER BY sent DESC LIMIT ?",
                                        (digests,))]
        rows = c.execute(f"SELECT sent, n, title, company, location, url, why FROM job_digest_items WHERE sent IN "
                         f"({','.join('?' * len(sent))}) ORDER BY sent DESC, n", sent).fetchall() if sent else []
    return [dict(zip(("sent", "n", "title", "company", "location", "url", "why"), r)) for r in rows]


def _settings():
    with _lock, _db() as c:
        row = c.execute("SELECT roles, location, experience, skills, at, enabled, last_run FROM job_digest "
                        "WHERE id=1").fetchone()
    return dict(zip(("roles", "location", "experience", "skills", "at", "enabled", "last_run"), row)) if row else None


def _mark_run(day: str):
    with _lock, _db() as c:
        c.execute("UPDATE job_digest SET last_run=? WHERE id=1", (day,))


def _parse_time(text: str):
    """'9', '9am', '09:00', '9:30 pm', '21:15' -> 'HH:MM' (None if it isn't a time)."""
    m = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*([ap])?\.?\s*(?:m\.?)?\s*", (text or "").lower())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "p" and h < 12:
        h += 12
    if ap == "a" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else None


def _say_time(at: str) -> str:
    h, m = map(int, at.split(":"))
    return f"{h % 12 or 12}{':%02d' % m if m else ''} {'am' if h < 12 else 'pm'}"


def _key(url: str) -> str:
    """One opening behind different tracking links counts once."""
    u = urlsplit((url or "").strip())
    return (u.netloc.lower().removeprefix("www.") + u.path.rstrip("/")).lower()


# ---------------------------------------------------------------- the digest

_LEVELS = ("fresher", "entry level", "entry-level", "internship", "intern", "junior", "senior", "lead", "principal")
_REMOTE = ("remote", "work from home", "wfh", "anywhere")


def _places(s) -> list[str]:
    return [p.strip() for p in re.split(r",|/|;|\band\b", s["location"] or "") if p.strip()][:6]


def _queries(s) -> list[str]:
    """One search per role in each place (with one place, also LinkedIn and Naukri directly). Years of experience
    aren't searched for, because postings write '3-5 years' in many ways; the AI checks the fit when it picks. A level
    word such as 'fresher' or 'senior' is searched for."""
    exp = (s["experience"] or "").lower()
    level = next((w for w in _LEVELS if re.search(rf"\b{w}\b", exp)), "")
    roles = [r.strip() for r in s["roles"].split(",") if r.strip()][:3]
    places = _places(s)
    where = lambda role, place: f"remote {role}" if place.lower() in _REMOTE else f"{role} {place}"
    out = [f"{level} {where(role, place)} jobs".strip() for place in places for role in roles]
    if len(places) == 1:
        out += [f"{where(role, places[0])} {site}" for role in roles for site in ("site:linkedin.com/jobs",
                                                                              "site:naukri.com")]
    return out[:12]


# Search engines reached through the ddgs library. Which ones answer changes from day to day (from this laptop in
# Nov 2026: Yahoo, Bing and Google did; DuckDuckGo, Brave and Mojeek returned nothing), so each is tried in turn,
# starting with the one that worked last time.
BACKENDS = ["yahoo", "bing", "google", "duckduckgo", "brave"]
_SEARCH_HOSTS = ("bing.com", "yahoo.com", "google.com", "duckduckgo.com", "brave.com", "mojeek.com")


SEARCH_SECONDS = 180  # the whole search part of one digest


def _web(query: str, deadline: float) -> list[dict]:
    """Results for one search, from the past week if possible. Engines answer one query and not the next, so up to
    four tries (three engines for the past week, then the best one for any date), then this query is skipped."""
    from ddgs import DDGS

    for backend, timelimit in [(b, "w") for b in BACKENDS[:3]] + [(BACKENDS[0], None)]:
        if time.time() > deadline:
            break
        try:
            hits = DDGS(timeout=8).text(query, region="in-en", timelimit=timelimit, max_results=10,
                                        backend=backend) or []
        except Exception:
            hits = []
        if hits:
            BACKENDS.remove(backend)
            BACKENDS.insert(0, backend)  # try this one first next time
            return hits
    return []


def _search(s) -> list[dict]:
    per_query, deadline, queries = [], time.time() + SEARCH_SECONDS, _queries(s)
    for n, q in enumerate(queries):
        if time.time() > deadline:
            print(f"(job digest: search time used up after {n} of {len(queries)} searches)", flush=True)
            break
        hits = _web(q, deadline)
        if not hits:
            print(f"(job digest: no search engine answered {q!r})", flush=True)
        keep = []
        for h in hits:
            url = (h.get("href") or "").strip()
            host = urlsplit(url).netloc.lower().removeprefix("www.")
            if url.startswith("http") and not host.endswith(_SEARCH_HOSTS):  # not the engine's own ads and redirects
                keep.append({"title": (h.get("title") or "")[:150], "url": url, "snippet": (h.get("body") or "")[:220]})
        per_query.append(keep)
        time.sleep(1.5)  # gentle on the search engine
    # Take results in turns from each search, so every city and role is in the part the AI reads.
    results, seen = [], set()
    for i in range(max(map(len, per_query), default=0)):
        for keep in per_query:
            if i < len(keep) and _key(keep[i]["url"]) not in seen:
                seen.add(_key(keep[i]["url"]))
                results.append(keep[i])
    return results


def _unsent(results: list[dict]) -> list[dict]:
    with _lock, _db() as c:
        sent = {r[0] for r in c.execute("SELECT url FROM job_digest_seen")}
    return [r for r in results if _key(r["url"]) not in sent]


def _most(s) -> int:
    """How many openings one digest may hold: more when the user looks in several places."""
    return MAX_PICKS if len(_places(s)) <= 1 else 8


def _profile(s) -> str:
    return (f"{s['roles']} in {s['location']}" + (f"; experience: {s['experience']}" if s["experience"] else "")
            + (f"; skills: {s['skills']}" if s["skills"] else ""))


def _pick(s, results: list[dict]) -> list[dict]:
    from ..tasks import _complete, _json

    most = _most(s)
    listing = "\n".join(f"[{i + 1}] {r['title']} | {r['url']} | {r['snippet']}" for i, r in enumerate(results[:40]))
    out = _complete([{"role": "system", "content": PICK_PROMPT % most},
                     {"role": "user", "content": f"Looking for: {_profile(s)}\n\nSearch results:\n{listing}"}],
                    job="digest", temperature=0.2, max_tokens=1500)
    items = _json(out)
    by_key, picks = {_key(r["url"]): r for r in results}, []
    for it in items if isinstance(items, list) else []:
        r = by_key.get(_key(str(it.get("url", "")))) if isinstance(it, dict) else None
        if not r or any(p["url"] == r["url"] for p in picks):
            continue  # only links that really were in the search results, each once
        picks.append({"title": str(it.get("title") or r["title"]).strip()[:120],
                      "company": str(it.get("company") or "").strip()[:80],
                      "location": str(it.get("location") or "").strip()[:60],
                      "why": str(it.get("why") or "").strip()[:160], "url": r["url"]})
        if len(picks) >= most:
            break
    return picks


PAGES = config.ROOT / "tasks_output"  # where each digest is saved as a web page
_CSS = """
body{font-family:"Segoe UI",system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 20px;background:#f6f5fb;
color:#1e1b4b}
h1{font-size:26px;margin:0 0 4px}h1 span{font-size:15px;font-weight:400;color:#6b6790;margin-left:8px}
.who{color:#6b6790;margin:0 0 22px}
ol{list-style:none;padding:0;margin:0;counter-reset:n}
li{background:#fff;border:1px solid #e4e1f5;border-radius:12px;padding:14px 18px 14px 58px;margin:0 0 12px;
position:relative;counter-increment:n}
li::before{content:counter(n);position:absolute;left:16px;top:14px;width:28px;height:28px;border-radius:50%;
background:#ede9fe;color:#5b21b6;font-weight:600;text-align:center;line-height:28px}
.t{font-size:18px;font-weight:600;color:#5b21b6;text-decoration:none}.t:hover{text-decoration:underline}
.m{color:#374151;margin:4px 0}.w{color:#4b5563;margin:4px 0 6px}
.u{font-size:13px;color:#2563eb;word-break:break-all}
.none,.foot{color:#6b6790}.foot{font-size:13px;margin-top:24px}
.h{font-size:12px;color:#9ca3af;margin-top:6px}
"""


def _html(s, picks: list[dict], day: datetime) -> str:
    """The digest as a web page for the laptop screen, with clickable links. Everything shown comes from web search
    results, so it's all escaped and the page can't run scripts."""
    from html import escape as e

    who = e(f"{s['roles']} · {s['location']}" + (f" · {s['experience']}" if s["experience"] else ""))
    items = []
    for i, p in enumerate(picks, 1):
        url = p["url"] if p["url"].startswith(("https://", "http://")) else ""
        link = f'href="{e(url, quote=True)}" target="_blank" rel="noopener noreferrer"'
        meta = " · ".join(e(x) for x in (p["company"], p["location"]) if x)
        items.append(f'<li><a class="t" {link}>{e(p["title"])}</a>' + (f'<div class="m">{meta}</div>' if meta else "")
                     + (f'<div class="w">{e(p["why"])}</div>' if p["why"] else "") + f'<a class="u" {link}>{e(url)}</a>'
                     + f'<div class="h">Say “help me apply to number {i}”</div></li>')
    body = f'<ol>{"".join(items)}</ol>' if items else '<p class="none">No new openings today.</p>'
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>Job digest {day:%d %b %Y}</title><style>{_CSS}</style></head><body>"
            f"<h1>💼 Job digest<span>{day:%A %d %B %Y, %I:%M %p}</span></h1><p class=\"who\">{who}</p>{body}"
            '<p class="foot">From Maggie. Say "show my job digest" to open the latest one again, or "stop my job '
            'digest" to turn it off.</p></body></html>')


_user32 = ctypes.WinDLL("user32")  # private copy
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_uint]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]


def _raise(title_start, wait: float = 10.0) -> bool:
    """Put the browser window showing the page on top of the other windows, without taking the keyboard away from
    whatever the user is typing in. (Windows doesn't let a background app switch the active window anyway.)
    title_start: how the window title begins, or a function that says whether a title is the one."""
    from .pc import _windows

    match = title_start if callable(title_start) else (lambda t: t.startswith(title_start))
    end = time.time() + wait
    while time.time() < end:
        for hwnd, title in _windows():
            if match(title):
                if _user32.IsIconic(hwnd):
                    _user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: un-minimise without activating
                flags = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
                _user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)  # on top of everything...
                _user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, flags)  # ...then a normal window again
                return True
        time.sleep(0.5)
    return False


def open_page(page, title_start: str = "") -> bool:
    """Open a page in the browser and bring it to the front of the screen. title_start: how the page's <title>
    begins (the browser window's title does too); for a digest page it's worked out from the file name."""
    try:
        os.startfile(str(page))  # the browser that opens .html files
    except OSError as e:
        print(f"(couldn't open {Path(page).name}: {e})", flush=True)
        return False
    if not title_start:
        try:
            title_start = f"Job digest {datetime.strptime(Path(page).name[:13], '%Y%m%d_%H%M'):%d %b %Y}"
        except ValueError:
            return True
    threading.Thread(target=_raise, args=(title_start,), daemon=True).start()
    return True


_open = open_page


def _message(s, picks: list[dict], day: datetime) -> str:
    who = f"{s['roles']} · {s['location']}" + (f" · {s['experience']}" if s["experience"] else "")
    head = f"💼 Job digest, {day:%a %d %b}: "
    if not picks:
        return head + f"no new openings found today ({who}). I'll look again tomorrow."
    lines = [head + f"{len(picks)} new opening{'s' if len(picks) != 1 else ''}", f"({who})", ""]
    for i, p in enumerate(picks, 1):
        lines.append(f"{i}. {p['title']}" + (f" at {p['company']}" if p["company"] else "")
                     + (f" ({p['location']})" if p["location"] else ""))
        if p["why"]:
            lines.append(f"   {p['why']}")
        lines += [f"   {p['url']}", ""]
    lines.append('Say "help me apply to number 2" and I\'ll prepare the application. "Stop my job digest" turns '
                 'this off.')
    return "\n".join(lines)


def run_digest(spoken: bool = False) -> int:
    """Search, pick and send one digest now. Returns how many openings were sent. Raises if the web search
    found nothing at all (usually no internet), so the daily loop can try again later."""
    s = _settings()
    if not s:
        raise RuntimeError("no job digest is set up")
    if not _busy.acquire(blocking=False):
        return -1  # one is already being made
    try:
        results = _search(s)
        if not results:
            raise RuntimeError("the web search returned nothing")
        fresh = _unsent(results)
        picks = _pick(s, fresh) if fresh else []
        day = datetime.now()
        msg = _message(s, picks, day)
        notify.send(msg)
        PAGES.mkdir(exist_ok=True)
        page = PAGES / f"{day:%Y%m%d_%H%M} job digest.html"
        page.write_text(_html(s, picks, day), encoding="utf-8")
        with _lock, _db() as c:
            c.executemany("INSERT OR IGNORE INTO job_digest_seen VALUES (?, ?, ?)",
                          [(_key(p["url"]), p["title"], day.isoformat(timespec="seconds")) for p in picks])
            c.executemany("INSERT OR REPLACE INTO job_digest_items VALUES (?, ?, ?, ?, ?, ?, ?)",
                          [(day.isoformat(timespec="minutes"), i, p["title"], p["company"], p["location"], p["url"],
                            p["why"]) for i, p in enumerate(picks, 1)])
        opened = bool(picks) and _open(page)  # put it on the laptop screen
        print(f"(job digest: {len(results)} results, {len(fresh)} new, sent {len(picks)})", flush=True)
        if _speak and (picks or spoken):
            it = "it" if len(picks) == 1 else "them"
            done = ([f"sent {it} to your phone"] if notify.available() else []) + \
                   ([f"opened {it} on your screen"] if opened else []) or [f"saved {it} in the tasks output folder"]
            _speak(f"Your job digest is ready: {len(picks)} new opening{'s' if len(picks) != 1 else ''}. "
                   f"I've {' and '.join(done)}." if picks else "I looked for new openings, but there's nothing new today.")
        return len(picks)
    finally:
        _busy.release()


def _due(at: str, now: datetime):
    """Today's most recent send time that has passed, as 'YYYY-MM-DD HH:MM' (None before today's first one).
    Only today's: a digest missed last night isn't sent first thing in the morning."""
    passed = [t for t in (at or "").split(",") if t and t <= now.strftime("%H:%M")]
    return f"{now:%Y-%m-%d} {max(passed)}" if passed else None


def _pending(s, now: datetime):
    """The send time that's due and hasn't gone out yet, or None. A laptop that slept through several send times
    gets one digest, not one for each."""
    if not s or not s["enabled"]:
        return None
    due = _due(s["at"], now)
    return due if due and (s["last_run"] or "") < due else None


def start_loop(speak=None):
    """Checks once a minute whether a digest is due."""
    global _speak
    _speak = speak

    def loop():
        retry_at, tries = 0.0, 0
        while True:
            time.sleep(60)
            try:
                due = _pending(_settings(), datetime.now())
                if not due or time.time() < retry_at:
                    continue
                try:
                    if run_digest() >= 0:
                        _mark_run(due)
                    tries = 0
                except Exception as e:
                    tries += 1
                    print(f"(job digest failed, attempt {tries} of 3: {e})", flush=True)
                    if tries >= 3:
                        _mark_run(due)  # give up on this one; the next send time goes out as usual
                        tries = 0
                    else:
                        retry_at = time.time() + 1800
            except Exception as e:
                print("job digest loop error:", e, flush=True)

    threading.Thread(target=loop, daemon=True, name="job-digest").start()


# ---------------------------------------------------------------- tools

def _parse_times(text: str):
    """'12 pm and 10 pm', '9am, 6pm', '21:30' -> ['12:00', '22:00'] (None if any part isn't a time). At most 4."""
    parts = [p for p in re.split(r",|&|\+|\band\b|\baur\b", (text or "").lower()) if p.strip()]
    times = [_parse_time(p) for p in parts]
    return sorted(set(times))[:4] if times and None not in times else None


def _say_times(at: str) -> str:
    said = [_say_time(t) for t in (at or "").split(",") if t]
    return said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]


def _next_time(at: str, now: datetime) -> str:
    later = [t for t in at.split(",") if t > now.strftime("%H:%M")]
    return _say_time(later[0]) if later else f"{_say_time(at.split(',')[0])} tomorrow"


@tool("Set up or change the DAILY job digest: at set times every day Maggie searches the web for new job openings "
      "that match and sends the best few to the user's phone and screen. Use for 'send me AI engineer jobs in "
      "Hyderabad every morning' or 'send my job digest at 12 pm and 10 pm'. To change only some settings (e.g. the "
      "time), leave the others empty: they stay as they are. For a new digest, ask for the job title and the city "
      "(or remote) if the user didn't say.",
      {"roles": S("Job titles, comma-separated, e.g. 'AI engineer, ML engineer'. Empty = keep the current ones."),
       "location": S("City or cities, comma-separated, or 'remote', e.g. 'Hyderabad, Pune'. Empty = keep."),
       "experience": S("Optional, e.g. 'fresher' or '2 years'. Empty = keep."),
       "skills": S("Optional key skills, e.g. 'Python, LLMs, SQL'. Empty = keep."),
       "send_at": S("Time or times to send it each day, e.g. '9 am' or '12 pm and 10 pm'. Empty = keep (new: 9 am).")})
def set_job_digest(roles: str = "", location: str = "", experience: str = "", skills: str = "", send_at: str = ""):
    old, now = _settings() or {}, datetime.now()
    roles = (roles or "").strip() or old.get("roles") or ""
    location = (location or "").strip() or old.get("location") or ""
    if not roles or not location:
        return "Tell me which job and which city (or remote)."
    times = _parse_times(send_at) if (send_at or "").strip() else (old.get("at") or "09:00").split(",")
    if not times:
        return "Tell me the time like '9 am', '21:30' or '12 pm and 10 pm'."
    at = ",".join(times)
    last = old.get("last_run")
    if last and last[:10] == f"{now:%Y-%m-%d}":
        last = max(last, _due(at, now) or last)  # one already went out today: times that passed count as done
    with _lock, _db() as c:
        c.execute("INSERT INTO job_digest(id, roles, location, experience, skills, at, enabled, last_run) "
                  "VALUES (1, ?, ?, ?, ?, ?, 1, ?) ON CONFLICT(id) DO UPDATE SET roles=excluded.roles, "
                  "location=excluded.location, experience=excluded.experience, skills=excluded.skills, "
                  "at=excluded.at, enabled=1, last_run=excluded.last_run",
                  (roles, location, (experience or "").strip() or old.get("experience") or "",
                   (skills or "").strip() or old.get("skills") or "", at, last))
    s = _settings()
    where = "to your phone and show them on your screen" if notify.available() else "to your screen"
    first = ("The first one is coming in a couple of minutes." if _pending(s, now) else
             f"The next one comes at {_next_time(at, now)}. Say 'job digest now' to get a list right away.")
    return f"Done. Every day at {_say_times(at)} I'll send new {roles} openings in {location} {where}. {first}"


@tool("Make a NEW job digest right now: search for new openings, send them to the user's phone and open them on the "
      "laptop screen (takes a minute or two, in the background). To see the latest digest again, use show_job_digest.")
def job_digest_now():
    if not _settings():
        return "There's no job digest set up yet. Tell me the job title and city, and when to send it."
    if _busy.locked():
        return "I'm already putting one together; it'll arrive in a minute or two."

    def work():
        try:
            due = _due(_settings()["at"], datetime.now())
            if run_digest(spoken=True) >= 0 and due:
                _mark_run(due)  # counts as the send time that just passed; later ones still go out
        except Exception as e:
            print(f"(job digest failed: {e})", flush=True)
            notify.send("⚠️ The job digest couldn't search the web just now. Try again in a bit.")
            if _speak:
                _speak("Sorry, I couldn't search for jobs just now. Is the internet working?")

    threading.Thread(target=work, daemon=True, name="job-digest-now").start()
    return "Searching for new openings now. In a minute or two they'll be on your screen" + \
        (" and your phone." if notify.available() else ".")


@tool("Show the daily job digest settings: what it looks for, when it's sent, and when it last went out.")
def job_digest_status():
    s = _settings()
    if not s:
        return "No job digest is set up."
    with _lock, _db() as c:
        sent = c.execute("SELECT COUNT(*) FROM job_digest_seen").fetchone()[0]
    return {"on": bool(s["enabled"]), "looking_for": _profile(s), "sent_daily_at": _say_times(s["at"]),
            "last_sent": s["last_run"] or "not yet", "openings_sent_so_far": sent}


@tool("Show the latest job digest on the laptop screen: opens it in the browser with a clickable link to each opening.")
def show_job_digest():
    pages = sorted(PAGES.glob("* job digest.html")) if PAGES.exists() else []
    if not pages:
        return "There's no job digest yet. " + ("Say 'job digest now' to make one." if _settings() else
                                                 "Tell me the job title and city to set one up.")
    if not _open(pages[-1]):
        return "Error: I couldn't open the job digest page."
    try:
        when = datetime.strptime(pages[-1].name[:13], "%Y%m%d_%H%M")
        return f"Opened the job digest from {when:%d %B at %I:%M %p} on your screen."
    except ValueError:
        return "Opened the latest job digest on your screen."


@tool("Turn off the daily job digest.")
def stop_job_digest():
    if not _settings():
        return "There's no job digest set up."
    with _lock, _db() as c:
        c.execute("UPDATE job_digest SET enabled=0 WHERE id=1")
    return "Okay, I've turned off the daily job digest."
