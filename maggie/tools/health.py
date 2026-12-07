"""Laptop health: battery, memory, disk, CPU, graphics card and what's using them."""
import subprocess
import time

import psutil

from ..registry import tool

_GB = 1024 ** 3


def _gpu():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                           creationflags=0x08000000)
        name, util, used, total, temp = [x.strip() for x in r.stdout.strip().split(",")]
        return {"name": name, "busy_percent": int(util), "memory_used_mb": int(used), "memory_total_mb": int(total),
                "temperature_c": int(temp)}
    except Exception:
        return None


def _top(by: str, n: int = 5):
    procs = {}
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            name = (p.info["name"] or "?").removesuffix(".exe")
            if name.lower() in ("system idle process", "system", "registry", "memory compression"):
                continue
            entry = procs.setdefault(name, {"name": name, "ram_mb": 0, "cpu_percent": 0.0, "_p": []})
            entry["ram_mb"] += (p.info["memory_info"].rss if p.info["memory_info"] else 0) // (1024 * 1024)
            entry["_p"].append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if by == "cpu":
        for e in procs.values():
            for p in e["_p"]:
                try:
                    p.cpu_percent(None)
                except psutil.Error:
                    pass
        time.sleep(1.0)
        cores = psutil.cpu_count() or 1
        for e in procs.values():
            for p in e["_p"]:
                try:
                    e["cpu_percent"] += p.cpu_percent(None) / cores
                except psutil.Error:
                    pass
    for e in procs.values():
        e.pop("_p")
        e["cpu_percent"] = round(e["cpu_percent"], 1)
    key = "cpu_percent" if by == "cpu" else "ram_mb"
    return sorted(procs.values(), key=lambda e: e[key], reverse=True)[:n]


@tool("Check the laptop's health: battery, charging, memory, disk space, CPU, graphics card, and which apps use "
      "the most memory and CPU. Use for 'how's my battery', 'why is my laptop slow', 'how much space is left'.")
def laptop_health():
    vm = psutil.virtual_memory()
    out = {
        "cpu_busy_percent": psutil.cpu_percent(interval=0.5),
        "memory": {"used_percent": vm.percent, "free_gb": round(vm.available / _GB, 1), "total_gb": round(vm.total / _GB, 1)},
        "disks": [],
        "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
    }
    bat = psutil.sensors_battery()
    if bat:
        mins = None if bat.secsleft in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else bat.secsleft // 60
        out["battery"] = {"percent": round(bat.percent), "charging": bool(bat.power_plugged), "minutes_left": mins}
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
            out["disks"].append({"drive": part.mountpoint, "free_gb": round(u.free / _GB), "total_gb": round(u.total / _GB),
                                 "used_percent": round(u.percent)})
        except OSError:
            continue
    gpu = _gpu()
    if gpu:
        out["graphics_card"] = gpu
    out["top_memory_apps"] = _top("ram")
    out["top_cpu_apps"] = _top("cpu")
    return out


@tool("How much of today's free AI allowance is left (Groq tokens and Gemini requests, last 24 hours). "
      "Use for 'how many tokens are left', 'will I run out today'.")
def ai_usage():
    from .. import usage

    s = usage.summary()
    return {"percent_left_overall": s["percent_left"], "groq_tokens_left": s["tokens_left"],
            "groq_tokens_daily_limit": s["tokens_limit"], "gemini_requests_left": s["gemini_requests_left"],
            "gemini_requests_daily_limit": s["gemini_requests_limit"],
            "note": "Counted by Maggie over the last 24 hours; each model on each key has its own allowance."}
