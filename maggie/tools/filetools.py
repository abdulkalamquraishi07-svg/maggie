"""File helpers: merge PDFs, turn photos into one PDF, make smaller copies of photos for uploading.

Files come from (in this order): the paths or names the user gave, a folder, or what's selected in the File Explorer
window in front. Only files inside the allowed folders are used. Results are always NEW files next to the first input;
originals are never changed, moved or deleted.
"""
import ctypes
import io
from pathlib import Path

from .. import config
from ..registry import S, tool
from .files import _safe, search_files

user32 = ctypes.WinDLL("user32")  # private copy
user32.GetForegroundWindow.restype = ctypes.c_void_p

PDF = {".pdf"}
PHOTOS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
MAX_FILES = 60
_FOLDER_ALIASES = {"photos": "pictures", "pics": "pictures", "images": "pictures", "download": "downloads"}
_LIST = {"type": "array", "items": {"type": "string"},
         "description": "Exact file paths (or file names) in the order to use. Leave empty to use the files selected "
                        "in File Explorer."}
_FOLDER = S("Optional: a folder whose files to use, all of them in name order (e.g. 'Downloads' or a full path).")


# ---------------------------------------------------------------- which files

def _explorer_selection() -> list[str]:
    """Paths of the items selected in the File Explorer window in front ([] if Explorer isn't in front)."""
    import pythoncom
    import win32com.client

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return []
    n = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, n + 1)
    title = buf.value.lower()
    pythoncom.CoInitialize()
    try:
        tabs = []  # Windows 11 Explorer: every tab of a window is listed separately, with the same window handle
        for w in win32com.client.Dispatch("Shell.Application").Windows():
            try:
                if int(w.HWND) != int(hwnd):
                    continue
                picked = [item.Path for item in w.Document.SelectedItems()]
                if picked:
                    tabs.append((Path(w.Document.Folder.Self.Path).name.lower(), picked))
            except Exception:
                continue
        if len(tabs) > 1:  # several tabs have a selection: the one on screen is named in the window title
            tabs = [t for t in tabs if t[0] and t[0] in title] or tabs[:0]
        return tabs[0][1] if len(tabs) == 1 else []
    finally:
        pythoncom.CoUninitialize()


def _by_name(name: str, exts: set, kind: str):
    """A file named by the user: an exact path, or a search of the allowed folders. Returns (path, problem)."""
    p = Path(name).expanduser()
    if p.is_absolute():
        return (_safe(str(p)), "") if p.is_file() else (None, f"I couldn't find {p.name}.")
    found = search_files(name_contains=name, file_type=kind)
    hits = [Path(h["path"]) for h in found.get("results", [])] if isinstance(found, dict) else []
    hits = [h for h in hits if h.suffix.lower() in exts]
    exact = [h for h in hits if h.name.lower() == name.lower() or h.stem.lower() == Path(name).stem.lower()]
    if len(exact) == 1 or len(hits) == 1:
        return (exact or hits)[0], ""
    if not hits:
        return None, f"I couldn't find a file called {name}."
    return None, f"I found several files for '{name}': {', '.join(h.name for h in hits[:5])}. Which one?"


def _in_folder(folder: str, exts: set):
    p = Path(folder).expanduser()
    if not p.is_absolute():
        want = _FOLDER_ALIASES.get(folder.strip().lower(), folder.strip().lower())
        hits = [r for r in config.ALLOWED_DIRS if r.name.lower() == want]
        hits += [r / folder.strip() for r in config.ALLOWED_DIRS if (r / folder.strip()).is_dir()]
        if not hits:
            return [], f"I couldn't find a folder called {folder}. Tell me its full path."
        p = hits[0]
    p = _safe(str(p))
    if not p.is_dir():
        return [], f"{p} isn't a folder."
    return sorted((f for f in p.iterdir() if f.is_file() and f.suffix.lower() in exts), key=lambda f: f.name.lower()), ""


def _gather(files, folder: str, exts: set, kind: str, what: str):
    """The files to work on, in order, all inside the allowed folders. Returns (paths, problem)."""
    if isinstance(files, str):
        files = [files] if files.strip() else []
    paths, skipped = [], []
    if files:
        for f in files:
            p, problem = _by_name(str(f).strip(), exts, kind)
            if problem:
                return [], problem
            paths.append(p)
    elif folder and folder.strip():
        paths, problem = _in_folder(folder, exts)
        if problem:
            return [], problem
    else:
        picked = [Path(f) for f in _explorer_selection()]
        if not picked:
            return [], (f"Select the {what} in File Explorer first, then ask me again. Or tell me their names or the "
                        "folder they're in.")
        for f in picked:
            if f.is_file() and f.suffix.lower() in exts:
                paths.append(_safe(str(f)))
            else:
                skipped.append(f.name)
    paths = list(dict.fromkeys(p.resolve() for p in paths))  # no duplicates, order kept
    wrong = [p.name for p in paths if p.suffix.lower() not in exts]
    if wrong:
        return [], f"These aren't {what}: {', '.join(wrong[:5])}."
    if not paths:
        return [], f"None of those are {what}" + (f" ({', '.join(skipped[:5])})." if skipped else ".")
    if len(paths) > MAX_FILES:
        return [], f"That's {len(paths)} files; I can do up to {MAX_FILES} at a time."
    return paths, ""


def _new_file(folder: Path, name: str, ext: str) -> Path:
    """folder/name.ext, or 'name (2).ext' and so on if that exists: never overwrite anything."""
    stem = "".join(ch for ch in (Path(name).stem if name else "") if ch not in '<>:"/\\|?*').strip() or "file"
    out, n = folder / f"{stem}{ext}", 2
    while out.exists():
        out, n = folder / f"{stem} ({n}){ext}", n + 1
    return out


def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


def _rgb(img):
    """A photo upright (as the camera meant it) and in plain RGB; see-through parts become white."""
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


# ---------------------------------------------------------------- the tools

@tool("Merge several PDF files into ONE new PDF, in the given order. The originals are kept unchanged and the new "
      "file is saved next to the first one. For 'merge these PDFs' leave files empty: the files selected in File "
      "Explorer are used.",
      {"files": _LIST, "folder": _FOLDER, "output_name": S("Optional name for the new PDF, e.g. 'Application'")})
def merge_pdfs(files: list = None, folder: str = "", output_name: str = ""):
    from pypdf import PdfReader, PdfWriter

    paths, problem = _gather(files, folder, PDF, "document", "PDFs")
    if problem:
        return problem
    if len(paths) < 2:
        return "I need at least two PDFs to merge."
    writer, locked = PdfWriter(), []
    for p in paths:
        reader = PdfReader(str(p))
        if reader.is_encrypted and not reader.decrypt(""):
            locked.append(p.name)
            continue
        writer.append(reader)
    if locked:
        return f"I couldn't merge: {', '.join(locked)} {'is' if len(locked) == 1 else 'are'} password-protected."
    out = _new_file(paths[0].parent, output_name or f"{paths[0].stem} merged", ".pdf")
    with open(out, "wb") as fh:
        writer.write(fh)
    return (f"Merged {len(paths)} PDFs ({len(writer.pages)} pages) into {out.name}, saved in {out.parent}. "
            f"Size {_size(out.stat().st_size)}.")


@tool("Turn photos into ONE new PDF, one photo per page in the given order (e.g. scanned pages or documents for a "
      "form). The photos are kept unchanged; the PDF is saved next to the first one. For 'make a PDF of these photos' "
      "leave files empty: the files selected in File Explorer are used.",
      {"files": _LIST, "folder": _FOLDER, "output_name": S("Optional name for the new PDF")})
def photos_to_pdf(files: list = None, folder: str = "", output_name: str = ""):
    from PIL import Image

    paths, problem = _gather(files, folder, PHOTOS, "image", "photos")
    if problem:
        return problem
    pages = []
    for p in paths:
        with Image.open(p) as img:
            page = _rgb(img)
        w, h = page.size
        fit = min(1.0, (2339 / max(w, h)), (1654 / min(w, h)))  # about A4 at 200 dpi: sharp, not huge
        if fit < 1:
            page = page.resize((max(1, int(w * fit)), max(1, int(h * fit))), Image.LANCZOS)
        pages.append(page)
    out = _new_file(paths[0].parent, output_name or f"{paths[0].stem} photos", ".pdf")
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=200.0, quality=85)
    return f"Made {out.name} with {len(pages)} page{'s' if len(pages) != 1 else ''}, saved in {out.parent}. " \
           f"Size {_size(out.stat().st_size)}."


@tool("Make SMALLER copies of photos, e.g. for a form or upload limit ('under 200 KB'). Each copy is saved as "
      "<name>_small.jpg next to the original; the originals are kept unchanged. For 'shrink these photos' leave files "
      "empty: the files selected in File Explorer are used.",
      {"files": _LIST, "folder": _FOLDER,
       "max_kb": {"type": "integer", "description": "Largest size allowed for each photo, in KB. Default 500."},
       "max_side": {"type": "integer", "description": "Optional: longest side in pixels, e.g. 1200. 0 = any."}})
def shrink_photos(files: list = None, folder: str = "", max_kb: int = 500, max_side: int = 0):
    from PIL import Image

    paths, problem = _gather(files, folder, PHOTOS, "image", "photos")
    if problem:
        return problem
    limit = max(5, int(max_kb or 500)) * 1000
    done, failed = [], []
    for p in paths:
        with Image.open(p) as img:
            img = _rgb(img)
        side = min(max(img.size), int(max_side) if max_side and int(max_side) > 0 else 2400)
        data = None
        while data is None:
            scale = side / max(img.size)
            im = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS) \
                if scale < 1 else img
            for q in (88, 80, 72, 64, 56, 48, 40, 32):
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=q, optimize=True)
                if buf.tell() <= limit:
                    data = buf.getvalue()
                    break
            if data is None:
                if side <= 200:
                    break
                side = max(200, int(side * 0.8))
        if data is None:
            failed.append(p.name)
            continue
        out = _new_file(p.parent, f"{p.stem}_small", ".jpg")
        out.write_bytes(data)
        done.append(f"{out.name} ({_size(p.stat().st_size)} to {_size(len(data))})")
    if not done:
        return f"I couldn't get {', '.join(failed[:5])} under {max_kb} KB."
    msg = (f"Made {len(done)} smaller cop{'ies' if len(done) != 1 else 'y'}, each under {max_kb} KB, saved next to the "
           f"originals: " + "; ".join(done[:6]) + ("; ..." if len(done) > 6 else "") + ".")
    return msg + (f" Couldn't shrink {', '.join(failed[:5])} enough." if failed else "")
