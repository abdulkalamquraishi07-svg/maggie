"""MCP (Model Context Protocol) client: plugs ready-made tool servers into Maggie.

Servers are listed in mcp_servers.json. At startup each one is launched in the background over stdio, its tools
are listed, and every tool is registered as a normal Maggie tool, so the brain, the permission questions and
the tool router treat them like built-in ones.

MCP's Python library is async; Maggie is threaded. All MCP work runs on one asyncio loop in a background thread,
and tool calls from Maggie's threads are handed to that loop.
"""
import asyncio
import json
import re
import sys
import threading
from pathlib import Path

from . import config, permissions, tool_router
from .registry import TOOLS

CONFIG_PATH = config.ROOT / "mcp_servers.json"
LOG_PATH = config.ROOT / "mcp.log"
CALL_TIMEOUT = 60  # seconds per tool call
_KEEP = {"type", "description", "enum", "properties", "required", "items", "minimum", "maximum"}


class _Manager:
    def __init__(self):
        self.loop = None
        self.sessions = {}  # server name -> ClientSession
        self.ready = threading.Event()
        self._stop = None
        self.status = {}  # server name -> "starting" | "ready (n tools)" | "failed: ..."

    # ------------------------------------------------------------ startup

    def start(self):
        servers = _load_config()
        if not servers:
            self.ready.set()
            return
        threading.Thread(target=self._thread, args=(servers,), daemon=True, name="mcp").start()

    def _thread(self, servers):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._stop = asyncio.Event()
        for name, cfg in servers.items():
            self.status[name] = "starting"
            self.loop.create_task(self._run_server(name, cfg))
        self.loop.call_later(90, self.ready.set)  # don't let a slow server hold up "ready" forever
        self.loop.run_forever()

    async def _run_server(self, name, cfg):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=_expand(cfg["command"]), args=[_expand(a) for a in cfg.get("args", [])],
            env={**_base_env(), **{k: _expand(v) for k, v in cfg.get("env", {}).items()}}, cwd=str(config.ROOT))
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as errlog:
                async with stdio_client(params, errlog=errlog) as (read, write):
                    async with ClientSession(read, write) as session:
                        await asyncio.wait_for(session.initialize(), 120)
                        listed = await session.list_tools()
                        self.sessions[name] = session
                        n = self._register(name, cfg, getattr(listed, "tools", []) or [])
                        self.status[name] = f"ready ({n} tools)"
                        print(f"(MCP: {name} connected, {n} tools)", flush=True)
                        self._check_ready()
                        await self._stop.wait()
        except Exception as e:
            self.status[name] = f"failed: {type(e).__name__}: {str(e)[:150]}"
            print(f"(MCP: {name} failed to start: {self.status[name]})", flush=True)
        finally:
            self.sessions.pop(name, None)
            self._check_ready()

    def _check_ready(self):
        if all(s != "starting" for s in self.status.values()):
            self.ready.set()

    # ------------------------------------------------------------ tools

    def _register(self, server, cfg, tools) -> int:
        allow = set(cfg.get("tools") or [])
        confirm_always = set(cfg.get("confirm") or [])
        rename = cfg.get("rename") or {}
        fixed = cfg.get("fixed_args") or {}
        risky = cfg.get("confirm_click_words") or []
        names = []
        for t in tools:
            original = t.name
            if allow and original not in allow:
                continue
            name = re.sub(r"[^A-Za-z0-9_]", "_", rename.get(original, original))[:60]
            if name in TOOLS and not TOOLS[name].get("mcp"):
                name = f"{server}_{name}"[:60]  # never replace a built-in tool
            schema = _clean_schema(getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {})
            for k in fixed.get(original, {}):  # set by config, so the AI doesn't choose them
                schema["properties"].pop(k, None)
                schema["required"] = [r for r in schema.get("required", []) if r != k]
            desc = (t.description or original).strip().split("\n\n")[0][:400]
            TOOLS[name] = {
                "fn": self._caller(server, original, fixed.get(original, {})),
                "confirm": _confirm_rule(original, desc, confirm_always, risky),
                "schema": {"type": "function", "function": {"name": name, "description": desc, "parameters": schema}},
                "mcp": server,
                "max_chars": int(cfg.get("max_chars", 4000)),
            }
            permissions.TOOL_CATEGORY[name] = cfg.get("permission", "screen")  # unknown -> sensitive
            names.append(name)
        tool_router.register_group(f"mcp_{server}", names, cfg.get("keywords") or [])
        return len(names)

    def _caller(self, server, tool, fixed_args=None):
        def call(**args):
            session = self.sessions.get(server)
            if session is None:
                return f"Error: the {server} service isn't running right now."
            args = {**(args or {}), **(fixed_args or {})}
            fut = asyncio.run_coroutine_threadsafe(session.call_tool(tool, args), self.loop)
            try:
                res = fut.result(CALL_TIMEOUT)
            except TimeoutError:
                fut.cancel()
                return f"Error: {tool} took too long."
            return _result_text(res)
        return call


def _result_text(res) -> str:
    parts = []
    for c in getattr(res, "content", None) or []:
        text = getattr(c, "text", None)
        if text:
            parts.append(text)
        elif getattr(c, "type", "") == "image":
            parts.append("[image]")
    out = "\n".join(parts).strip() or "Done."
    return ("Error: " + out) if getattr(res, "isError", False) or getattr(res, "is_error", False) else out


def _confirm_rule(tool, desc, always, risky_words):
    if tool in always:
        return lambda **a: f"In the browser, {tool.replace('browser_', '').replace('_', ' ')} " + \
            f"{_short(a)}? Should I go ahead?"
    if tool == "browser_click" and risky_words:
        rx = re.compile(r"\b(" + "|".join(re.escape(w) for w in risky_words) + r")\b", re.I)

        def ask(**a):
            target = str(a.get("element") or a.get("ref") or "")
            return f"Click '{target[:80]}' in the browser? That might buy, send or change something." \
                if rx.search(target) else None
        return ask
    return None


def _short(args: dict) -> str:
    bits = [str(v) for k, v in args.items() if k not in ("ref", "element") and v not in (None, "")]
    text = ", ".join(bits)[:100]
    target = args.get("element")
    return (f"'{text}' into {target}" if text and target else f"'{text}'" if text else str(target or "")).strip()


def _clean_schema(s):
    """Keep only JSON-schema parts every provider accepts (Gemini rejects $schema, additionalProperties...)."""
    if not isinstance(s, dict):
        return {"type": "object", "properties": {}}
    out = {}
    for k, v in s.items():
        if k not in _KEEP:
            continue
        if k == "type" and isinstance(v, list):
            v = next((t for t in v if t != "null"), "string")
        elif k == "properties" and isinstance(v, dict):
            v = {pk: _clean_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            v = _clean_schema(v)
        out[k] = v
    if "type" not in out:
        out["type"] = "object" if "properties" in out else "string"
    if out["type"] == "object":
        out.setdefault("properties", {})
        if "required" in out:
            out["required"] = [r for r in out["required"] if r in out["properties"]]
    return out


def _expand(v: str) -> str:
    return str(v).replace("{python}", sys.executable).replace("{root}", str(config.ROOT))


def _base_env() -> dict:
    import os

    keep = ("PATH", "SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "HOMEDRIVE",
            "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "COMSPEC", "PATHEXT", "USERNAME",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "SYSTEMDRIVE")
    # Only what servers need to run: Maggie's API keys in the environment are not passed on.
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def _load_config() -> dict:
    try:
        data = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as e:
        print(f"(MCP: mcp_servers.json has a mistake and was ignored: {e})", flush=True)
        return {}
    return {n: c for n, c in (data.get("servers") or {}).items() if c.get("enabled", True) and c.get("command")}


manager = _Manager()


def start():
    manager.start()


def status() -> dict:
    return dict(manager.status)
