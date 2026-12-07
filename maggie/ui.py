"""Maggie's floating assistant: a small animated robot that lives on your screen.

- She floats, blinks, follows your mouse with her eyes and glows in the colour of her state:
  violet idle, green listening (sound rings), amber thinking (orbiting dots), blue speaking (moving mouth).
- Her replies pop up in a speech bubble next to her.
- Click: open the chat box. Double-click: talk by voice. Drag: move her. Right-click: menu.

Drawn with Pillow and shown in a per-pixel-alpha (layered) window, so edges and glow are smooth.
"""
import ctypes
import json
import math
import queue
import random
import textwrap
import threading
import time
import tkinter as tk
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import ROOT

STATE_FILE = ROOT / "ui_state.json"  # where the user last left her on screen

# ---------------------------------------------------------------- Windows layered-window plumbing

try:  # sharp rendering on scaled displays
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")  # private copies: settings here can't affect other libraries
GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TOOLWINDOW, ULW_ALPHA = -20, 0x80000, 0x80, 2

user32.GetDC.restype = ctypes.c_void_p
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetParent.restype = ctypes.c_void_p
user32.GetParent.argtypes = [ctypes.c_void_p]
user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
user32.UpdateLayeredWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                       wintypes.DWORD]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateDIBSection.restype = ctypes.c_void_p
gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                   ctypes.c_void_p, wintypes.DWORD]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]


class _BLEND(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _BMI(ctypes.Structure):
    _fields_ = [("h", _BIH), ("colors", wintypes.DWORD * 3)]


class LayeredWindow:
    """A borderless, always-on-top Tk window whose pixels come from an RGBA Pillow image."""

    def __init__(self, root, w, h, x, y):
        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.geometry(f"{w}x{h}+{x}+{y}")
        self.top.update_idletasks()
        self.top.update()
        self.hwnd = user32.GetParent(self.top.winfo_id())
        ex = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED | WS_EX_TOOLWINDOW)
        self.x, self.y, self.w, self.h = x, y, w, h
        self.visible = True

    def move(self, x, y):
        self.x, self.y = int(x), int(y)

    def show(self, img: Image.Image, opacity: float = 1.0):
        w, h = img.size
        if (w, h) != (self.w, self.h):
            self.w, self.h = w, h
            self.top.geometry(f"{w}x{h}+{self.x}+{self.y}")
        if not self.visible:
            self.top.deiconify()
            self.visible = True
        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        bgra = np.empty((h, w, 4), dtype=np.uint8)
        bgra[..., 0] = (a[..., 2] * alpha[..., 0] // 255)  # premultiplied blue
        bgra[..., 1] = (a[..., 1] * alpha[..., 0] // 255)
        bgra[..., 2] = (a[..., 0] * alpha[..., 0] // 255)
        bgra[..., 3] = a[..., 3]
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = _BMI()
        bmi.h.biSize, bmi.h.biWidth, bmi.h.biHeight = ctypes.sizeof(_BIH), w, -h
        bmi.h.biPlanes, bmi.h.biBitCount = 1, 32
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        ctypes.memmove(bits, bgra.tobytes(), w * h * 4)
        old = gdi32.SelectObject(mem, hbmp)
        blend = _BLEND(0, 0, max(0, min(255, int(255 * opacity))), 1)
        user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(self.x, self.y)),
                                   ctypes.byref(wintypes.SIZE(w, h)), mem, ctypes.byref(wintypes.POINT(0, 0)),
                                   0, ctypes.byref(blend), ULW_ALPHA)
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)

    def hide(self):
        if self.visible:
            self.top.withdraw()
            self.visible = False


# ---------------------------------------------------------------- look

STATE_COLORS = {
    "idle": (139, 92, 246),       # violet
    "listening": (34, 197, 94),   # green
    "thinking": (245, 158, 11),   # amber
    "speaking": (56, 189, 248),   # sky blue
}
SS = 2  # supersampling for smooth edges
LEVELS = 12  # pre-rendered brightness steps for glow and shadow


def _mix(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def _font(size, hindi=False):
    for path in ((r"C:\Windows\Fonts\Nirmala.ttc",) if hindi else ()) + (r"C:\Windows\Fonts\segoeui.ttf",):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


class Robot:
    """Draws one animation frame of the little assistant."""

    def __init__(self, size):
        self.size = size  # window size in screen pixels
        self.S = size * SS
        self.R = int(self.S * 0.25)  # head radius
        self.body = self._make_body()
        self.glows = {k: self._levels(self._make_glow(c)) for k, c in STATE_COLORS.items()}
        self.shadows = self._levels(np.asarray(self._make_shadow()).copy())
        self.next_blink = time.time() + random.uniform(2, 5)
        self.blink_until = 0.0
        self.look = np.array([0.0, 0.0])

    @staticmethod
    def _levels(arr):
        """Pre-render the layer at several opacities so frames don't recompute it."""
        out = []
        for i in range(LEVELS + 1):
            a = arr.copy()
            a[..., 3] = (a[..., 3].astype(np.float32) * i / LEVELS).astype(np.uint8)
            out.append(Image.fromarray(a, "RGBA"))
        return out

    @staticmethod
    def _pick(levels, k):
        return levels[int(round(max(0.0, min(1.0, k)) * LEVELS))]

    def _make_body(self):
        R = self.R
        d = 2 * R
        yy, xx = np.mgrid[0:d, 0:d].astype(np.float32) + 0.5
        dist = np.hypot(xx - R, yy - R)
        alpha = np.clip(R - dist, 0, 1) * 255  # anti-aliased edge
        hx, hy = R * 0.62, R * 0.55  # highlight towards upper-left
        light = np.clip(1 - np.hypot(xx - hx, yy - hy) / (R * 1.9), 0, 1)
        edge = np.clip(dist / R, 0, 1) ** 3
        top, bottom = np.array([255, 255, 255]), np.array([196, 181, 253])
        rgb = bottom * (1 - light[..., None]) + top * light[..., None]
        rgb = rgb * (1 - 0.18 * edge[..., None])
        img = np.dstack([np.clip(rgb, 0, 255), alpha]).astype(np.uint8)
        return Image.fromarray(img, "RGBA")

    def _make_glow(self, color):
        S, R = self.S, self.R
        layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse((S / 2 - R * 1.25, S * 0.47 - R * 1.25, S / 2 + R * 1.25, S * 0.47 + R * 1.25),
                                      fill=color + (200,))
        layer = layer.filter(ImageFilter.GaussianBlur(R * 0.45))
        return np.asarray(layer).copy()

    def _make_shadow(self):
        S, R = self.S, self.R
        layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse((S / 2 - R * 0.8, S * 0.86 - R * 0.14, S / 2 + R * 0.8, S * 0.86 + R * 0.14),
                                      fill=(20, 10, 40, 110))
        return layer.filter(ImageFilter.GaussianBlur(R * 0.12))

    def frame(self, state, t, cursor_vec, hovered, speaking_level):
        S, R = self.S, self.R
        color = STATE_COLORS.get(state, STATE_COLORS["idle"])
        bob = math.sin(t * 2.2) * R * 0.09
        cx, cy = S / 2, S * 0.47 + bob
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

        # soft aura, breathing
        pulse = {"idle": 0.35, "listening": 0.6, "thinking": 0.5, "speaking": 0.55}.get(state, 0.35)
        pulse += 0.15 * math.sin(t * (5 if state != "idle" else 2.4)) + (0.15 if hovered else 0)
        img.alpha_composite(self._pick(self.glows.get(state, self.glows["idle"]), pulse), (0, int(bob)))

        # shadow on the "floor", lighter when she floats higher
        img.alpha_composite(self._pick(self.shadows, 0.85 - bob / R))

        d = ImageDraw.Draw(img)

        # listening: sound rings
        if state == "listening":
            for k in range(3):
                ph = (t * 0.9 + k / 3) % 1
                rr = R * (1.05 + ph * 0.75)
                d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=color + (int(200 * (1 - ph)),),
                          width=max(2, int(R * 0.05)))

        # antenna with glowing tip, wobbling a little
        wob = math.sin(t * 3.1) * R * 0.08
        ax, ay = cx + wob, cy - R * 1.42
        d.line((cx, cy - R * 0.9, ax, ay), fill=(167, 139, 250, 255), width=max(2, int(R * 0.07)))
        tip_r = R * (0.14 + 0.03 * math.sin(t * 6))
        d.ellipse((ax - tip_r * 2, ay - tip_r * 2, ax + tip_r * 2, ay + tip_r * 2), fill=color + (70,))
        d.ellipse((ax - tip_r, ay - tip_r, ax + tip_r, ay + tip_r), fill=_mix(color, (255, 255, 255), 0.35) + (255,))

        # side "ear" pods
        for sx in (-1, 1):
            ex = cx + sx * R * 0.98
            d.rounded_rectangle((ex - R * 0.14, cy - R * 0.32, ex + R * 0.14, cy + R * 0.32), radius=R * 0.12,
                                fill=_mix(color, (60, 40, 120), 0.35) + (255,))

        # head
        img.alpha_composite(self.body, (int(cx - R), int(cy - R)))
        d = ImageDraw.Draw(img)
        d.ellipse((cx - R, cy - R, cx + R, cy + R), outline=color + (150,), width=max(2, int(R * 0.04)))

        # face screen
        vx0, vy0, vx1, vy1 = cx - R * 0.7, cy - R * 0.44, cx + R * 0.7, cy + R * 0.5
        d.rounded_rectangle((vx0, vy0, vx1, vy1), radius=R * 0.3, fill=(30, 22, 64, 245))
        d.rounded_rectangle((vx0 + R * 0.05, vy0 + R * 0.04, vx1 - R * 0.05, vy0 + R * 0.12), radius=R * 0.05,
                            fill=(255, 255, 255, 28))  # glass reflection

        # eyes follow the cursor
        target = np.clip(np.array(cursor_vec, dtype=float), -1, 1)
        if state == "thinking":
            target = np.array([0.6 * math.sin(t * 1.3), -0.9])
        self.look += (target - self.look) * 0.18
        lx, ly = self.look * np.array([R * 0.13, R * 0.08])
        now = time.time()
        if now > self.next_blink:
            self.blink_until = now + 0.14
            self.next_blink = now + random.uniform(2.5, 6)
        blinking = now < self.blink_until
        eye_c = _mix(color, (255, 255, 255), 0.45)
        ew = R * (0.12 if state != "listening" else 0.145)
        eh = R * (0.16 if state != "listening" else 0.2)
        happy = hovered and state == "idle"
        for sx in (-1, 1):
            ex, ey = cx + sx * R * 0.3 + lx, cy - R * 0.1 + ly
            d.ellipse((ex - ew * 1.8, ey - eh * 1.4, ex + ew * 1.8, ey + eh * 1.4), fill=eye_c + (40,))  # eye glow
            if blinking:
                d.line((ex - ew, ey, ex + ew, ey), fill=eye_c + (255,), width=max(2, int(R * 0.06)))
            elif happy:
                d.arc((ex - ew, ey - eh * 0.6, ex + ew, ey + eh), 200, 340, fill=eye_c + (255,),
                      width=max(2, int(R * 0.07)))
            else:
                d.rounded_rectangle((ex - ew, ey - eh, ex + ew, ey + eh), radius=ew, fill=eye_c + (255,))
                d.ellipse((ex - ew * 0.15, ey - eh * 0.7, ex + ew * 0.5, ey - eh * 0.15), fill=(255, 255, 255, 230))

        # mouth
        my = cy + R * 0.3
        mc = eye_c + (255,)
        if state == "speaking":
            n, bw = 5, R * 0.065
            for i in range(n):
                hgt = R * (0.03 + 0.09 * speaking_level * abs(math.sin(t * 13 + i * 1.7)))
                bx = cx + (i - (n - 1) / 2) * bw * 1.9
                d.rounded_rectangle((bx - bw / 2, my - hgt, bx + bw / 2, my + hgt), radius=bw / 2, fill=mc)
        elif state == "listening":
            r = R * 0.06
            d.ellipse((cx - r, my - r, cx + r, my + r), outline=mc, width=max(2, int(R * 0.04)))
        elif state == "thinking":
            d.line((cx - R * 0.1, my, cx + R * 0.1, my), fill=mc, width=max(2, int(R * 0.05)))
        else:
            d.arc((cx - R * 0.14, my - R * 0.12, cx + R * 0.14, my + R * 0.06), 20, 160, fill=mc,
                  width=max(2, int(R * 0.05)))

        # blush
        for sx in (-1, 1):
            bx, by = cx + sx * R * 0.55, cy + R * 0.55
            d.ellipse((bx - R * 0.12, by - R * 0.06, bx + R * 0.12, by + R * 0.06), fill=(244, 114, 182, 110))

        # thinking: orbiting dots
        if state == "thinking":
            for k in range(3):
                a = t * 3 + k * 2 * math.pi / 3
                ox, oy = cx + math.cos(a) * R * 1.3, cy + math.sin(a) * R * 0.45 - R * 0.1
                rr = R * (0.07 + 0.03 * (1 + math.sin(a)) / 2)
                if math.sin(a) < 0:  # behind the head looks dimmer
                    d.ellipse((ox - rr, oy - rr, ox + rr, oy + rr), fill=color + (110,))
                else:
                    d.ellipse((ox - rr * 1.2, oy - rr * 1.2, ox + rr * 1.2, oy + rr * 1.2), fill=color + (255,))

        return img.resize((self.size, self.size), Image.LANCZOS)


def _render_meter(pct: int, color, size: int) -> Image.Image:
    """Small '⚡ 82%' pill with a fill bar, drawn under Maggie."""
    w, h = int(size * 0.56) * SS, int(size * 0.15) * SS
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = h // 2
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=(24, 20, 52, 225), outline=color + (230,), width=SS)
    fill_w = max(h, int((w - 4 * SS) * max(0, min(pct, 100)) / 100))
    d.rounded_rectangle((2 * SS, 2 * SS, 2 * SS + fill_w, h - 1 - 2 * SS), radius=r - 2 * SS, fill=color + (90,))
    font = _font(int(h * 0.62))
    text = f"AI {pct}%"  # (the ⚡ emoji isn't in Segoe UI)
    tw = font.getlength(text)
    d.text(((w - tw) / 2, h * 0.14), text, font=font, fill=(237, 233, 254, 255))
    return img.resize((w // SS, h // SS), Image.LANCZOS)


def render_bubble(text, color, scale):
    """Speech bubble image with a tail pointing right (towards Maggie)."""
    hindi = any("\u0900" <= ch <= "\u097f" for ch in text)
    fs = int(14 * scale) * 2
    font = _font(fs, hindi)
    lines = []
    for para in text.split("\n"):
        lines += textwrap.wrap(para, width=34) or [""]
    lines = lines[:6]
    if len(lines) == 6:
        lines[-1] = lines[-1][:30] + "…"
    pad, tail = int(12 * scale) * 2, int(10 * scale) * 2
    line_h = int(fs * 1.35)
    tw = max(int(font.getlength(l)) for l in lines)
    w, h = tw + pad * 2 + tail, line_h * len(lines) + pad * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bx1 = w - tail
    d.rounded_rectangle((2, 2, bx1, h - 2), radius=pad, fill=(24, 20, 52, 238), outline=color + (220,), width=3)
    ty = h * 0.62
    d.polygon([(bx1 - 2, ty - tail * 0.7), (w - 2, ty + tail * 0.2), (bx1 - 2, ty + tail * 0.5)],
              fill=(24, 20, 52, 238))
    d.line([(bx1 - 1, ty - tail * 0.7), (w - 2, ty + tail * 0.2), (bx1 - 1, ty + tail * 0.5)],
           fill=color + (220,), width=3)
    y = pad
    for l in lines:
        d.text((pad, y), l, font=font, fill=(237, 233, 254, 255))
        y += line_h
    return img.resize((w // 2, h // 2), Image.LANCZOS)


# ---------------------------------------------------------------- the app window

class FloatingUI:
    def __init__(self, on_command, on_talk, on_stop, on_clear_cache, on_quit, is_speaking,
                 on_reset_permissions=lambda: None, get_usage=None):
        self.get_usage = get_usage  # () -> (percent left, detail text) for the AI token meter
        self._meter = (None, "")
        self._meter_img = None
        self._meter_next = 0.0
        self.on_command, self.on_talk, self.on_stop = on_command, on_talk, on_stop
        self.on_clear_cache, self.on_quit, self.is_speaking = on_clear_cache, on_quit, is_speaking
        self.on_reset_permissions = on_reset_permissions
        self._calls: queue.Queue = queue.Queue()
        self._state = "idle"
        self._t0 = time.time()
        self._hovered = False
        self._speak_level = 0.0
        self._bubble_until = 0.0
        self._bubble_text = ""

        self.root = tk.Tk()
        self.root.withdraw()
        self.scale = self.root.winfo_fpixels("1i") / 96
        self.size = int(110 * self.scale)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()

        self.robot = Robot(self.size)
        x, y = self._load_position(sw, sh)
        self.win = LayeredWindow(self.root, self.size, self.size, x, y)
        self.bubble = LayeredWindow(self.root, 10, 10, 0, 0)
        self.bubble.hide()

        t = self.win.top
        t.bind("<ButtonPress-1>", self._press)
        t.bind("<B1-Motion>", self._drag)
        t.bind("<ButtonRelease-1>", self._release)
        t.bind("<Double-Button-1>", lambda e: self._talk())
        t.bind("<Button-3>", self._menu)
        t.bind("<Enter>", lambda e: self._set_hover(True))
        t.bind("<Leave>", lambda e: self._set_hover(False))
        self.bubble.top.bind("<Button-1>", lambda e: self._open_panel())

        self.menu = tk.Menu(self.root, tearoff=0, bg="#1e1b4b", fg="#ede9fe", activebackground="#7c3aed",
                            activeforeground="white", bd=0, font=("Segoe UI", 10))
        self.menu.add_command(label="🎙  Talk to Maggie", command=self._talk)
        self.menu.add_command(label="💬  Type a command", command=self._open_panel)
        self.menu.add_command(label="⏹  Stop speaking", command=self.on_stop)
        self.menu.add_separator()
        self.menu.add_command(label="🧹  Clear command cache", command=self._clear_cache)
        self.menu.add_command(label="🔒  Reset permissions", command=self._reset_permissions)
        self.menu.add_command(label="✕  Quit Maggie", command=self.on_quit)

        self._build_panel()
        self._drag_start = None
        self._moved = False
        self._click_job = None
        self.root.after(30, self._tick)

    # ---------------------------------------------------------- thread-safe API (call from any thread)

    def set_state(self, state: str):
        self._calls.put(lambda: setattr(self, "_state", state))

    def show(self, who: str, text: str):
        self._calls.put(lambda: self._append(who, text))

    def ask(self, question: str, allow_always: bool = False) -> str:
        """Permission / confirmation dialog for typed commands. Returns 'yes', 'always' or 'no'."""
        done, answer = threading.Event(), ["no"]
        self._calls.put(lambda: self._dialog(question, allow_always, answer, done))
        done.wait()
        return answer[0]

    def _dialog(self, question, allow_always, answer, done):
        bg, card, fg = "#141127", "#1e1b4b", "#ede9fe"
        d = tk.Toplevel(self.root)
        d.overrideredirect(True)
        d.attributes("-topmost", True)
        d.configure(bg="#8b5cf6")
        box = tk.Frame(d, bg=bg, padx=16, pady=14)
        box.pack(padx=1, pady=1)
        tk.Label(box, text="✦ Maggie asks", fg="#c4b5fd", bg=bg, font=("Segoe UI Semibold", 10)).pack(anchor="w")
        tk.Label(box, text=question, fg=fg, bg=bg, font=("Segoe UI", 10), wraplength=320, justify="left").pack(
            anchor="w", pady=(6, 12))
        row = tk.Frame(box, bg=bg)
        row.pack(anchor="e")

        def choose(v):
            answer[0] = v
            d.destroy()
            done.set()

        buttons = [("Don't allow", "no", card)]
        if allow_always:
            buttons.append(("Always allow", "always", card))
        buttons.append(("Allow once" if allow_always else "Yes", "yes", "#7c3aed"))
        for label, value, color in buttons:
            b = tk.Label(row, text=label, bg=color, fg="white", font=("Segoe UI", 10), padx=12, pady=5, cursor="hand2")
            b.pack(side="left", padx=(6, 0))
            b.bind("<Button-1>", lambda e, v=value: choose(v))
        d.bind("<Escape>", lambda e: choose("no"))
        d.update_idletasks()
        x = max(0, self.win.x - d.winfo_reqwidth() - 10)
        y = max(0, self.win.y - d.winfo_reqheight() // 3)
        d.geometry(f"+{x}+{y}")
        d.focus_force()
        d.grab_set()

    def quit(self):
        self._calls.put(self.root.destroy)

    def run(self):
        self.root.mainloop()

    # ---------------------------------------------------------- chat panel

    def _build_panel(self):
        bg, card, fg, accent = "#141127", "#1e1b4b", "#ede9fe", "#8b5cf6"
        self.panel = tk.Toplevel(self.root)
        self.panel.overrideredirect(True)
        self.panel.attributes("-topmost", True)
        self.panel.attributes("-alpha", 0.97)
        self.panel.configure(bg=accent)
        self.panel.withdraw()
        outer = tk.Frame(self.panel, bg=bg, padx=12, pady=10)
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(outer, bg=bg)
        head.pack(fill="x")
        tk.Label(head, text="✦ Maggie", fg="#c4b5fd", bg=bg, font=("Segoe UI Semibold", 11)).pack(side="left")
        self.status = tk.Label(head, text="● idle", fg="#a78bfa", bg=bg, font=("Segoe UI", 9))
        self.status.pack(side="left", padx=8)
        self.meter_label = tk.Label(head, text="", fg="#a7f3d0", bg=bg, font=("Segoe UI", 9), cursor="hand2")
        self.meter_label.pack(side="left", padx=4)
        self.meter_label.bind("<Button-1>", lambda e: self._append("maggie", self._meter[1] or "Counting..."))
        close = tk.Label(head, text="✕", fg="#a78bfa", bg=bg, font=("Segoe UI", 11), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._close_panel())
        head.bind("<ButtonPress-1>", self._panel_press)
        head.bind("<B1-Motion>", self._panel_drag)

        self.log = tk.Text(outer, height=9, width=44, wrap="word", relief="flat", bg=card, fg=fg,
                           font=("Segoe UI", 10), state="disabled", padx=8, pady=6, bd=0, highlightthickness=0)
        self.log.pack(fill="both", expand=True, pady=(8, 8))
        self.log.tag_configure("you", foreground="#86efac", spacing3=4)
        self.log.tag_configure("maggie", foreground="#c4b5fd", spacing3=4)

        row = tk.Frame(outer, bg=card, padx=6, pady=4)
        row.pack(fill="x")
        self.entry = tk.Entry(row, font=("Segoe UI", 11), relief="flat", bg=card, fg="white",
                              insertbackground="white", bd=0)
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.entry.bind("<Return>", self._send)
        self.entry.bind("<Escape>", lambda e: self._close_panel())
        mic = tk.Label(row, text="🎙", bg=card, fg="#c4b5fd", font=("Segoe UI Emoji", 12), cursor="hand2")
        mic.pack(side="left", padx=(6, 2))
        mic.bind("<Button-1>", lambda e: self._talk())
        send = tk.Label(row, text="➤", bg=accent, fg="white", font=("Segoe UI", 11, "bold"), padx=10, pady=2,
                        cursor="hand2")
        send.pack(side="left", padx=(4, 0))
        send.bind("<Button-1>", self._send)
        tk.Label(outer, text="Enter to send · double-click Maggie to talk · drag to move", fg="#6d5fa8", bg=bg,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))

    def _panel_press(self, e):
        self._pdrag = (e.x_root, e.y_root, self.panel.winfo_x(), self.panel.winfo_y())

    def _panel_drag(self, e):
        x0, y0, wx, wy = self._pdrag
        self.panel.geometry(f"+{wx + e.x_root - x0}+{wy + e.y_root - y0}")

    def _place_panel(self):
        self.panel.update_idletasks()
        w, h = self.panel.winfo_reqwidth(), self.panel.winfo_reqheight()
        x = max(0, self.win.x - w - int(6 * self.scale))
        y = max(0, min(self.win.y + self.size - h, self.root.winfo_screenheight() - h - 50))
        self.panel.geometry(f"+{x}+{y}")

    def _open_panel(self):
        self.bubble.hide()
        self._bubble_until = 0
        self._place_panel()
        self.panel.deiconify()
        self.panel.lift()
        self.entry.focus_force()

    def _close_panel(self):
        self.panel.withdraw()

    def _append(self, who, text):
        self.log.configure(state="normal")
        self.log.insert("end", ("You  " if who == "you" else "Maggie  ") + text + "\n", who)
        self.log.see("end")
        self.log.configure(state="disabled")
        if who == "maggie" and not self.panel.winfo_viewable():
            self._bubble_text = text
            self._bubble_until = time.time() + max(3.5, len(text) * 0.07)
            self._draw_bubble()

    def _send(self, e=None):
        text = self.entry.get().strip()
        if text:
            self.entry.delete(0, "end")
            self._append("you", text)
            self.on_command(text)

    def _reset_permissions(self):
        self.on_reset_permissions()
        self._append("maggie", "Permissions reset. I'll ask again before using your files, screen or email.")

    def _clear_cache(self):
        n = self.on_clear_cache()
        self._append("maggie", f"Cleared {n} cached command{'s' if n != 1 else ''}.")

    def _talk(self):
        if self._click_job:
            self.root.after_cancel(self._click_job)
            self._click_job = None
        self.on_talk()

    # ---------------------------------------------------------- bubble

    def _draw_bubble(self):
        color = STATE_COLORS.get(self._display_state(), STATE_COLORS["idle"])
        img = render_bubble(self._bubble_text, color, self.scale)
        bx = self.win.x - img.width + int(self.size * 0.12)
        by = self.win.y + int(self.size * 0.42) - int(img.height * 0.62)
        self.bubble.move(max(0, bx), max(0, by))
        self._bubble_img = img

    # ---------------------------------------------------------- mouse on Maggie

    def _set_hover(self, v):
        self._hovered = v
        if v and self._meter[1] and time.time() > self._bubble_until and not self.panel.winfo_viewable():
            self._bubble_text = self._meter[1]  # hovering shows how much AI is left today
            self._bubble_until = time.time() + 3.5
            self._draw_bubble()

    # ---------------------------------------------------------- AI token meter

    def _update_meter(self):
        if not self.get_usage or time.time() < self._meter_next:
            return
        self._meter_next = time.time() + 20
        try:
            pct, detail = self.get_usage()
        except Exception as e:
            print("token meter error:", e, flush=True)
            return
        if pct == self._meter[0] and detail == self._meter[1]:
            return
        self._meter = (pct, detail)
        color = (34, 197, 94) if pct >= 50 else (245, 158, 11) if pct >= 20 else (239, 68, 68)
        self._meter_img = _render_meter(pct, color, self.size)
        self.meter_label.configure(text=f"⚡ {pct}% AI left", fg="#%02x%02x%02x" % color)

    def _press(self, e):
        self._drag_start = (e.x_root, e.y_root, self.win.x, self.win.y)
        self._moved = False

    def _drag(self, e):
        if not self._drag_start:
            return
        x0, y0, wx, wy = self._drag_start
        dx, dy = e.x_root - x0, e.y_root - y0
        if abs(dx) + abs(dy) > 4:
            self._moved = True
        self.win.move(wx + dx, wy + dy)
        self.win.top.geometry(f"+{self.win.x}+{self.win.y}")
        if self.panel.winfo_viewable():
            self._place_panel()
        if self._bubble_until > time.time():
            self._draw_bubble()

    def _release(self, e):
        if not self._moved:  # a click: wait a moment in case it becomes a double-click
            self._click_job = self.root.after(260, self._single_click)
        else:
            self._save_position()
        self._drag_start = None

    # ---------------------------------------------------------- remember where the user put her

    def _load_position(self, sw, sh):
        default = (sw - self.size - int(8 * self.scale), int(sh * 0.5))
        try:
            pos = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            x, y = int(pos["x"]), int(pos["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return default
        # keep her on screen even if the display changed
        return min(max(0, x), sw - self.size), min(max(0, y), sh - self.size)

    def _save_position(self):
        try:
            STATE_FILE.write_text(json.dumps({"x": self.win.x, "y": self.win.y}), encoding="utf-8")
        except OSError:
            pass

    def _single_click(self):
        self._click_job = None
        self._close_panel() if self.panel.winfo_viewable() else self._open_panel()

    def _menu(self, e):
        self.menu.tk_popup(e.x_root, e.y_root)

    # ---------------------------------------------------------- animation loop

    def _display_state(self):
        return "speaking" if self.is_speaking() and self._state != "listening" else self._state

    def _tick(self):
        try:
            try:
                while True:
                    self._calls.get_nowait()()
            except queue.Empty:
                pass

            state = self._display_state()
            target = 1.0 if state == "speaking" else 0.0
            self._speak_level += (target - self._speak_level) * 0.25

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            cx, cy = self.win.x + self.size / 2, self.win.y + self.size / 2
            vec = ((pt.x - cx) / (self.size * 2.5), (pt.y - cy) / (self.size * 2.5))

            self._update_meter()
            frame = self.robot.frame(state, time.time() - self._t0, vec, self._hovered, self._speak_level)
            if self._meter_img is not None:
                frame.alpha_composite(self._meter_img, ((self.size - self._meter_img.width) // 2,
                                                        self.size - self._meter_img.height - 1))
            self.win.show(frame)
            now = time.time()
            if now < self._bubble_until and not self.panel.winfo_viewable():
                left = self._bubble_until - now
                self.bubble.show(self._bubble_img, opacity=min(1.0, left / 0.4))
            else:
                self.bubble.hide()
            self.status.configure(text=f"● {state}", fg="#%02x%02x%02x" % STATE_COLORS.get(state, (167, 139, 250)))
        except tk.TclError:
            return  # the window is being destroyed: stop the loop
        except Exception:
            import traceback
            traceback.print_exc()  # one bad frame must not kill the animation forever
        self.root.after(50, self._tick)  # ~20 frames per second
