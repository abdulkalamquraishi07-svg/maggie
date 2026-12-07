import os
import time
from pathlib import Path

from .. import config
from ..registry import S, tool

MAX_READ = 6000
SEARCH_SECONDS = 20
FILE_TYPES = {
    "video": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".3gp"},
    "audio": {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".wma"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic"},
    "document": {".pdf", ".doc", ".docx", ".txt", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".odt", ".rtf"},
    "archive": {".zip", ".rar", ".7z", ".tar", ".gz"},
}
# Never walk into these (system files, huge caches, our own virtualenv).
SKIP_DIRS = {
    "windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
    "appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "site-packages", "recovery", "msocache",
}


def _safe(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    if not any(p == r or r in p.parents for r in config.ALLOWED_DIRS):
        allowed = ", ".join(str(r) for r in config.ALLOWED_DIRS)
        raise PermissionError(f"That location is outside the folders I'm allowed to use: {allowed}")
    return p


def _roots(path: str):
    return [_safe(path)] if path and path.strip() else list(config.ALLOWED_DIRS)


@tool("List the folders Maggie is allowed to search and open.")
def allowed_folders():
    return [str(r) for r in config.ALLOWED_DIRS if r.exists()]


@tool("List files and folders in a directory.", {"path": S("Directory path")}, ["path"])
def list_directory(path: str):
    p = _safe(path)
    return sorted(e.name + ("/" if e.is_dir() else "") for e in p.iterdir())[:100]


@tool("Find files by part of their name and/or by type, e.g. all videos (movies), songs, photos or documents. "
      "Leave path empty to search every allowed folder, including the D drive.",
      {"name_contains": S("Part of the file name, e.g. 'avengers'. Empty to match any name."),
       "file_type": {"type": "string", "enum": ["any", "video", "audio", "image", "document", "archive"],
                     "description": "Kind of file. Movies are 'video'."},
       "path": S("Optional folder to search in. Empty = all allowed folders."),
       "min_size_mb": {"type": "integer", "description": "Skip smaller files. Use 100 for movies, 0 otherwise."}})
def search_files(name_contains: str = "", file_type: str = "any", path: str = "", min_size_mb: int = 0):
    needle = (name_contains or "").lower().strip()
    exts = FILE_TYPES.get(file_type or "any")
    if not needle and not exts:
        return "Tell me part of the file name or the kind of file to look for."
    min_bytes = max(0, int(min_size_mb or 0)) * 1_000_000
    hits, seen, deadline = [], set(), time.time() + SEARCH_SECONDS
    for root in _roots(path):
        if not root.exists():
            continue
        for dirpath, dirnames, names in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for n in names:
                low = n.lower()
                if exts and os.path.splitext(low)[1] not in exts:
                    continue
                if needle and needle not in low:
                    continue
                full = os.path.join(dirpath, n)
                if full.lower() in seen:
                    continue
                seen.add(full.lower())
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                if size < min_bytes:
                    continue
                hits.append({"name": n, "path": full, "size_mb": round(size / 1e6)})
            if time.time() > deadline or len(hits) >= 500:
                note = "Search stopped early; there may be more."
                break
        else:
            continue
        break
    else:
        note = ""
    if not hits:
        return "No matching files found in the allowed folders."
    hits.sort(key=lambda h: h["size_mb"], reverse=True)  # biggest first: real movies before short clips
    out = {"total_found": len(hits), "results": hits[:30]}
    if note:
        out["note"] = note
    return out


@tool("Find FOLDERS by name, e.g. 'open the ANA folder' or 'where is my projects folder'. Exact name matches "
      "come first. Then open one with open_path.",
      {"name": S("The folder name, e.g. 'ANA'")}, ["name"])
def find_folder(name: str):
    want = (name or "").lower().strip().strip("/\\")
    if not want:
        return "Tell me the folder's name."
    exact, partial, deadline = [], [], time.time() + SEARCH_SECONDS
    for root in config.ALLOWED_DIRS:
        if not root.exists():
            continue
        for dirpath, dirnames, _ in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for d in dirnames:
                low = d.lower()
                if low == want:
                    exact.append(os.path.join(dirpath, d))
                elif want in low and len(partial) < 50:
                    partial.append(os.path.join(dirpath, d))
            if time.time() > deadline or len(exact) >= 20:
                break
    found = (exact + partial)[:15]
    if not found:
        return f"No folder called {name} in the allowed folders."
    return {"exact_matches": len(exact), "folders": found}


@tool("Read a text file (first few thousand characters).", {"path": S("File path")}, ["path"])
def read_text_file(path: str):
    return _safe(path).read_text(encoding="utf-8", errors="replace")[:MAX_READ]


@tool("Create a new text file. Will not overwrite existing files. Asks the user to confirm.",
      {"path": S("New file path"), "content": S("File content")}, ["path", "content"],
      confirm="Create the file {path}?")
def create_text_file(path: str, content: str):
    p = _safe(path)
    if p.exists():
        return "That file already exists; I won't overwrite it."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"Created {p}."


@tool("Open a file or folder with its default app, e.g. play a movie or open a folder.", {"path": S("Path")}, ["path"])
def open_path(path: str):
    p = _safe(path)
    if not p.exists():
        return "I couldn't find that file."
    os.startfile(p)
    return f"Opened {p.name}."
