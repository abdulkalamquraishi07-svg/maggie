"""How much of the free AI allowance is left today.

Groq's free tier limits tokens per day for each model on each key (200,000 for the gpt-oss models), and Gemini's
limits requests per day. Groq doesn't report what's left of the day, so Maggie counts it herself: the real token
count of every reply over the last 24 hours, corrected whenever a limit error states the exact usage.
Limits can be changed in .env, e.g. USAGE_LIMIT_GPT_OSS_120B=200000 or USAGE_LIMIT_GEMINI_3_5_FLASH_LITE=500.
"""
import os
import re
import sqlite3
import threading
import time

from . import config

_lock = threading.Lock()
DAY = 24 * 3600

# Free-tier daily limits (checked against Groq's own limit errors; Gemini from its free-tier page). Override in .env.
DEFAULT_LIMITS = {
    "openai/gpt-oss-120b": ("tokens", 200_000),
    "openai/gpt-oss-20b": ("tokens", 200_000),
    "qwen/qwen3.8-27b": ("tokens", 200_000),
    "gemini-3.5-flash-lite": ("requests", 500),
    "gemini-3.1-flash-lite": ("requests", 500),
    "gemini-3.8-flash": ("requests", 20),
}


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS ai_usage(ts REAL, route TEXT, tokens INTEGER, requests INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS ai_usage_seen(route TEXT PRIMARY KEY, ts REAL, used INTEGER, lim INTEGER)")
    return c


def limit_for(model: str):
    env = "USAGE_LIMIT_" + re.sub(r"[^A-Z0-9]", "_", model.split("/")[-1].upper())
    kind, default = DEFAULT_LIMITS.get(model, ("tokens" if "gemini" not in model else "requests",
                                               200_000 if "gemini" not in model else 250))
    try:
        return kind, int(os.getenv(env, default))
    except ValueError:
        return kind, default


def record(route: str, tokens: int):
    with _lock, _db() as c:
        c.execute("INSERT INTO ai_usage VALUES (?, ?, ?, 1)", (time.time(), route, max(0, int(tokens))))
        c.execute("DELETE FROM ai_usage WHERE ts < ?", (time.time() - 2 * DAY,))


def calibrate_from_error(route: str, err_text: str):
    """Groq's limit errors say e.g. 'tokens per day (TPD): Limit 200000, Used 198806': trust those numbers."""
    m = re.search(r"per day \((TPD|RPD)\): Limit (\d+), Used (\d+)", err_text)
    if m:
        with _lock, _db() as c:
            c.execute("INSERT OR REPLACE INTO ai_usage_seen VALUES (?, ?, ?, ?)",
                      (route, time.time(), int(m.group(3)), int(m.group(2))))


def summary() -> dict:
    """Per route: used, limit, left (last 24 h) and an overall 'percent left'."""
    from . import clients

    now = time.time()
    with _lock, _db() as c:
        rows = dict((r, (t or 0, q or 0)) for r, t, q in c.execute(
            "SELECT route, SUM(tokens), SUM(requests) FROM ai_usage WHERE ts > ? GROUP BY route", (now - DAY,)))
        seen = {r: (ts, used, lim) for r, ts, used, lim in c.execute("SELECT * FROM ai_usage_seen")}
        since = {}
        for r, (ts, _, _) in seen.items():
            since[r] = c.execute("SELECT SUM(tokens) FROM ai_usage WHERE route=? AND ts > ?", (r, ts)).fetchone()[0] or 0
    routes, tok_left, tok_lim, req_left, req_lim = [], 0, 0, 0, 0
    for route in clients.ROUTES:
        if route.provider == "nvidia":
            continue  # no daily allowance to run out of, only 40 requests a minute
        kind, lim = limit_for(route.model)
        tokens, requests = rows.get(route.name, (0, 0))
        used = tokens if kind == "tokens" else requests
        if route.name in seen and now - seen[route.name][0] < DAY:  # a recent exact figure from Groq
            ts, s_used, s_lim = seen[route.name]
            lim = s_lim or lim
            used = max(used, s_used + since.get(route.name, 0))
        if route.blocked_until > now and "daily" in getattr(route, "why", "daily"):
            used = max(used, lim)  # paused for its daily limit: nothing left
        left = max(0, lim - used)
        routes.append({"route": route.name, "kind": kind, "used": used, "limit": lim, "left": left,
                       "percent_left": round(100 * left / lim) if lim else 0})
        if kind == "tokens":
            tok_left, tok_lim = tok_left + left, tok_lim + lim
        else:
            req_left, req_lim = req_left + left, req_lim + lim
    pct = round(100 * tok_left / tok_lim) if tok_lim else (round(100 * req_left / req_lim) if req_lim else 0)
    return {"percent_left": pct, "tokens_left": tok_left, "tokens_limit": tok_lim,
            "gemini_requests_left": req_left, "gemini_requests_limit": req_lim, "routes": routes}


def short_text() -> str:
    s = summary()
    lines = [f"AI left today: {s['percent_left']}%"]
    if s["tokens_limit"]:
        lines.append(f"Groq: {s['tokens_left'] // 1000}k of {s['tokens_limit'] // 1000}k tokens")
    if s["gemini_requests_limit"]:
        lines.append(f"Gemini: {s['gemini_requests_left']} of {s['gemini_requests_limit']} requests")
    return "\n".join(lines)
