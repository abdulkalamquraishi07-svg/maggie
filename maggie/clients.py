"""AI providers Maggie can use: Groq, NVIDIA and Google Gemini (and OpenAI, if a paid key is set), all through
OpenAI-compatible APIs. JOBS below sets which models each kind of work tries first.

Each provider has its own free limits, so when one is used up she moves to the next. A model that hit its
daily limit is skipped until it resets, so no time is wasted retrying it. One account per provider, as their
terms require.
"""
import re
import threading
import time

from openai import OpenAI

from . import config


class Route:
    """One model at one provider (with one key)."""

    def __init__(self, provider: str, client: OpenAI, model: str, label: str = ""):
        self.provider, self.client, self.model, self.label = provider, client, model, label
        self.blocked_until = 0.0  # set after a daily limit or a model error

    @property
    def name(self):
        return f"{self.provider}{self.label}:{self.model}"

    def extra(self) -> dict:
        """Provider-specific options: keep 'thinking' short so replies come fast."""
        if "inkling" in self.model:  # Inkling ignores Nemotron's switch below (it thought for up to 16 s with it)
            return {"reasoning_effort": "minimal"}
        if self.provider == "nvidia":  # Nemotron: no thinking, straight to the answer (0.7 s instead of 1.4 s)
            return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
        if "gpt-oss" in self.model:
            return {"reasoning_effort": "low"}
        if self.provider == "gemini":
            return {"reasoning_effort": "low"}
        if "qwen" in self.model:
            return {"reasoning_effort": "none"}  # Qwen on Groq: no thinking, straight to the answer
        return {}


def _build_routes() -> list[Route]:
    routes = []
    # max_retries=0: the brain handles rate limits itself by moving to the next route
    groqs = [OpenAI(api_key=k, base_url="https://api.groq.com/openai/v1", max_retries=0, timeout=25)
             for k in config.GROQ_API_KEYS]
    # best model on every key first, then the backup model on every key
    for m in [config.LLM_MODEL] + config.LLM_FALLBACK_MODELS:
        for i, g in enumerate(groqs):
            routes.append(Route("groq", g, m, f"#{i + 1}" if len(groqs) > 1 else ""))
    if config.GEMINI_API_KEY:
        gem = OpenAI(api_key=config.GEMINI_API_KEY,
                     base_url="https://generativelanguage.googleapis.com/v1beta/openai/", max_retries=0, timeout=25)
        for m in config.GEMINI_MODELS:
            routes.append(Route("gemini", gem, m))
    if config.NVIDIA_API_KEY:  # limited by requests (40 a minute), not tokens: takes requests too big for Groq
        nv = OpenAI(api_key=config.NVIDIA_API_KEY, base_url="https://integrate.api.nvidia.com/v1", max_retries=0,
                    timeout=25)
        for m in config.NVIDIA_MODELS:
            routes.append(Route("nvidia", nv, m))
    if config.OPENAI_API_KEY:
        routes.append(Route("openai", OpenAI(api_key=config.OPENAI_API_KEY, max_retries=0, timeout=25), "gpt-4o-mini"))
    return routes


ROUTES = _build_routes()
_lock = threading.Lock()


def _build_vision() -> list[Route]:
    """NVIDIA models that can look at pictures. Kept out of ROUTES: they're only for describe_screen."""
    if not config.NVIDIA_API_KEY:
        return []
    # Usually answers in 1 to 2 s, but its first request after a quiet spell took 40 s in testing: allow 60
    nv = OpenAI(api_key=config.NVIDIA_API_KEY, base_url="https://integrate.api.nvidia.com/v1", max_retries=0,
                timeout=60)
    return [Route("nvidia", nv, m) for m in config.NVIDIA_VISION_MODELS]


VISION_BACKUPS = _build_vision()


def vision_routes() -> list[Route]:
    """Models that can look at a picture, free right now: Gemini first, then NVIDIA's Nemotron Super VL."""
    now = time.time()
    with _lock:
        return [r for r in ROUTES if r.provider == "gemini" and r.blocked_until <= now] + \
               [r for r in VISION_BACKUPS if r.blocked_until <= now]


# Which models each kind of job tries first. An entry is a model name or a whole provider ("gemini"). Models a job
# doesn't list come after, in the usual order, so no job runs out of backups. Every model has its own free daily
# allowance, so giving jobs different first choices keeps the best model free for live voice.
ULTRA = "nvidia/nemotron-3-ultra-550b-a55b"  # NVIDIA: slower to start (about 3 s) but no per-minute token limit
INKLING = "thinkingmachines/inkling-2-mini"  # NVIDIA too: a much smaller model that starts talking in about 1 s
JOBS = {
    # voice, phone and typed requests: Groq's best first. Requests too big for Groq or arriving while its per-minute
    # allowance is used up go to NVIDIA: Inkling 2 Mini first because it starts talking sooner, then Nemotron 3 Ultra.
    # Background work below keeps Ultra first: it's far bigger and knows more facts.
    "voice": ["openai/gpt-oss-120b", INKLING, ULTRA, "qwen/qwen3.8-27b", "openai/gpt-oss-20b", "gemini"],
    "poetry": ["qwen/qwen3.8-27b", ULTRA, "openai/gpt-oss-120b"],  # shayari and poems: no tools needed
    "plan": ["openai/gpt-oss-20b", ULTRA, "qwen/qwen3.8-27b", "gemini", "openai/gpt-oss-120b"],  # a task's checklist
    # Research steps list tools as text; gpt-oss then tries a real tool call, which Groq rejects ("Tool choice is
    # none, but model called a tool"), so the gpt-oss models go last here. Background work goes to NVIDIA first,
    # keeping Groq's allowance for live voice.
    "task": [ULTRA, "qwen/qwen3.8-27b", "gemini", "openai/gpt-oss-20b", "openai/gpt-oss-120b"],
    "report": [ULTRA, "gemini-3.8-flash", "openai/gpt-oss-120b"],  # the write-up that finishes a background task
    "digest": [ULTRA, "qwen/qwen3.8-27b", "openai/gpt-oss-20b", "gemini", "openai/gpt-oss-120b"],  # daily job picks
    # a job application kit: careful writing from the resume; the user is waiting, so the fast strong model first
    "apply": ["openai/gpt-oss-120b", ULTRA, "gemini-3.8-flash", "qwen/qwen3.8-27b", "gemini", "openai/gpt-oss-20b"],
    # the public assistant talking to strangers (see ONLY: their chats never go anywhere but Groq)
    "public": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
    # LinkedIn post drafts (picking the story, writing and rewriting): careful writing in the user's voice
    "post": ["openai/gpt-oss-120b", ULTRA, "gemini-3.8-flash", "qwen/qwen3.8-27b", "gemini", "openai/gpt-oss-20b"],
}
# Jobs that may only use some providers. Visitors to the public assistant are strangers: the owner chose to keep
# their messages on Groq (Gemini's free tier lets Google use what it's sent; NVIDIA's free tier isn't for public use).
ONLY = {"public": {"groq"}}
BACKGROUND_JOBS = {"plan", "task", "report", "digest", "apply", "post"}  # not a spoken reply: allow slow answers


def _rank(route: Route, prefs: list[str]) -> int:
    return next((i for i, p in enumerate(prefs) if p in (route.model, route.provider)), len(prefs))


def available(job: str = "voice") -> list[Route]:
    """Models free right now, in the order this job prefers them (a model on several keys: key 1 first)."""
    now = time.time()
    prefs = JOBS.get(job, JOBS["voice"])
    allowed = ONLY.get(job)
    with _lock:
        free = [r for r in ROUTES if r.blocked_until <= now and (allowed is None or r.provider in allowed)]
    return sorted(free, key=lambda r: _rank(r, prefs))  # stable sort: equal ranks keep the usual order


def limit_kind(err) -> str:
    """Which limit a rate-limit error is about, when the message says so: 'day' (Groq "tokens per day (TPD)",
    Gemini "...PerDay...") or 'minute' (Groq "input tokens per minute (ITPM)"). '' if it doesn't say."""
    text = re.sub(r"[\s_]", "", str(err).lower())
    return "day" if "perday" in text else "minute" if "perminute" in text else ""


def block(route: Route, seconds: float, why: str):
    with _lock:
        route.blocked_until = time.time() + seconds
        route.why = why
    mins = seconds / 60
    print(f"({route.name} paused for {mins:.0f} min: {why})" if mins >= 1 else f"({route.name} paused: {why})",
          flush=True)


def status() -> list[str]:
    now = time.time()
    return [f"{r.name}: " + ("ready" if r.blocked_until <= now else f"paused {int(r.blocked_until - now)}s")
            for r in ROUTES]


# Speech-to-text uses Groq's Whisper (its own free limit, separate from the chat models), on every key in turn.
stt_clients = [OpenAI(api_key=k, base_url="https://api.groq.com/openai/v1", max_retries=1, timeout=30)
               for k in config.GROQ_API_KEYS] or [OpenAI(api_key="missing-key", base_url="https://api.groq.com/openai/v1")]
_stt_next = [0]


def transcribe_with_fallback(**kwargs):
    """Whisper on the first Groq key that isn't rate limited."""
    from openai import RateLimitError

    last = None
    for n in range(len(stt_clients)):
        i = (_stt_next[0] + n) % len(stt_clients)
        try:
            r = stt_clients[i].audio.transcriptions.create(**kwargs)
            _stt_next[0] = i
            return r
        except RateLimitError as e:
            print(f"(speech-to-text key #{i + 1} rate limited, trying the next)", flush=True)
            last = e
    raise last


class AllModelsBusy(Exception):
    """Every model is paused on its daily limit; retry later (used by the durable task worker)."""


def complete(messages, temperature=0.3, max_tokens=1200, job: str = "voice") -> str:
    """One plain text reply from the first model that isn't rate limited, tried in the order `job` prefers (JOBS).
    No streaming, no tool-calling API, so it works the same on Groq, Gemini and OpenAI and is easy to persist. Used by
    the background task worker. Raises AllModelsBusy if only daily-limited models remain, RateLimitError if a
    per-minute wait is needed."""
    from openai import (APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, BadRequestError,
                        InternalServerError, NotFoundError, PermissionDeniedError, RateLimitError)

    from . import usage

    last, empty = None, False
    timeout = 90 if job in BACKGROUND_JOBS else 25  # a long report can take a while; a voice reply can't
    for route in available(job):
        try:
            r = route.client.with_options(timeout=timeout).chat.completions.create(
                model=route.model, messages=messages, temperature=temperature, max_tokens=max_tokens, **route.extra())
            tokens = getattr(getattr(r, "usage", None), "total_tokens", 0) or len(str(messages)) // 4 + max_tokens
            usage.record(route.name, tokens)
            text = r.choices[0].message.content or ""
            if not text.strip():  # a failed reply (e.g. it only thought), not an answer: give the next model a go
                empty = True
                print(f"({route.name} sent an empty reply, trying the next model)", flush=True)
                continue
            return text
        except RateLimitError as e:
            last = e
            usage.calibrate_from_error(route.name, str(e))
            if limit_kind(e) == "day":
                block(route, 900, "daily limit")
        except BadRequestError as e:  # about this one request, not the model: don't take the model away for long
            last = e
            if "tool" in str(e).lower():  # e.g. gpt-oss calling a tool in a plain-text request: just try the next
                print(f"({route.name} reply rejected, trying the next model: {str(e)[:120]})", flush=True)
            else:
                block(route, 120, f"request rejected: {str(e)[:120]}")
        except (NotFoundError, AuthenticationError, PermissionDeniedError) as e:
            block(route, 1800, f"{type(e).__name__}")
            last = e
        except (APIConnectionError, APITimeoutError, InternalServerError) as e:
            last = e
            print(f"({route.name} unreachable: {type(e).__name__}, trying the next model)", flush=True)
        except APIStatusError as e:  # 413: bigger than this model's per-minute allowance; another model may take it
            last = e
            if e.status_code == 410:  # the provider retired this model (NVIDIA does this often)
                block(route, 7 * 86400, "retired by the provider")
                continue
            if e.status_code != 413:
                raise
            print(f"({route.name}: request too big for its per-minute limit, trying the next model)", flush=True)
    if empty:
        return ""  # every model that answered sent nothing: the caller handles that, as it always has
    if last is not None and available(job):
        raise last  # a model is free but erroring right now; the caller waits and retries
    raise AllModelsBusy()

