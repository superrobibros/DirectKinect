"""Floating click-through Xbox Kinect-style hand cursor ring overlay for Windows.

Renders a lightweight 96x96 transparent topmost ring over the active game window
without ever stealing focus or intercepting clicks/keys. Uses pure vector polygons
(never font glyphs) so icons stay bright crisp white on transparent layered windows.
"""

from __future__ import annotations

import ctypes
import math
import tkinter as tk

from .menu_gestures import get_target_rect

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

TRANSPARENT_KEY = "#010101"
RING_SIZE = 96


def _apply_clickthrough(hwnd: int) -> None:
    try:
        user32 = ctypes.windll.user32
        get_wl = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_wl = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        style = get_wl(hwnd, GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        set_wl(hwnd, GWL_EXSTYLE, style)
    except Exception:
        pass


def _star_points(cx: float, cy: float, r_outer: float, r_inner: float) -> list[float]:
    pts: list[float] = []
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = r_outer if i % 2 == 0 else r_inner
        pts.extend([cx + r * math.cos(ang), cy + r * math.sin(ang)])
    return pts


class FloatingCursorOverlay:
    """Click-through Just Dance neon cursor ring that tracks the dancer's outstretched hand."""

    def __init__(self, master: tk.Misc) -> None:
        self._win = tk.Toplevel(master)
        self._win.overrideredirect(True)
        self._win.attributes("-topmost", True)
        self._win.attributes("-transparentcolor", TRANSPARENT_KEY)
        self._win.configure(bg=TRANSPARENT_KEY)
        self._win.geometry(f"{RING_SIZE}x{RING_SIZE}+0+0")

        self._canvas = tk.Canvas(
            self._win,
            width=RING_SIZE,
            height=RING_SIZE,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack()

        self._win.update_idletasks()
        hwnd = self._win.winfo_id()
        _apply_clickthrough(hwnd)
        try:
            parent_hwnd = ctypes.windll.user32.GetParent(hwnd)
            if parent_hwnd:
                _apply_clickthrough(parent_hwnd)
        except Exception:
            pass

        self._visible = False
        self._win.withdraw()

    def hide(self) -> None:
        if self._visible:
            self._win.withdraw()
            self._visible = False

    def _draw_center_icon(self, c: tk.Canvas, zone: str) -> None:
        cx = cy = RING_SIZE // 2
        if zone == "RIGHT":
            c.create_polygon(cx - 10, cy - 13, cx + 15, cy, cx - 10, cy + 13, fill="#FFFFFF", outline="#00E0FF", width=1)
        elif zone == "LEFT":
            c.create_polygon(cx + 10, cy - 13, cx - 15, cy, cx + 10, cy + 13, fill="#FFFFFF", outline="#00E0FF", width=1)
        elif zone == "UP":
            c.create_polygon(cx, cy - 15, cx + 13, cy + 10, cx - 13, cy + 10, fill="#FFFFFF", outline="#00E0FF", width=1)
        elif zone == "DOWN":
            c.create_polygon(cx, cy + 15, cx + 13, cy - 10, cx - 13, cy - 10, fill="#FFFFFF", outline="#00E0FF", width=1)
        elif zone == "SELECT":
            # Bright Megastar Gold & White 5-point star
            c.create_polygon(_star_points(cx, cy, 16, 7), fill="#FFD426", outline="#FFFFFF", width=2)
        elif zone == "BACK":
            # Crisp white left-pointing return arrow
            c.create_polygon(
                cx - 16, cy,
                cx - 3, cy - 12,
                cx - 3, cy - 5,
                cx + 15, cy - 5,
                cx + 15, cy + 5,
                cx - 3, cy + 5,
                cx - 3, cy + 12,
                fill="#FFFFFF",
                outline="",
            )
        else:
            c.create_oval(cx - 7, cy - 7, cx + 7, cy + 7, fill="#FFFFFF", outline="")

    def update_ring(
        self,
        visible: bool,
        norm_x: float,
        norm_y: float,
        zone: str,
        progress: float,
        use_foreground_rect: bool = True,
    ) -> None:
        if not visible:
            self.hide()
            return

        left, top, w, h = get_target_rect(use_foreground_rect)
        pad = RING_SIZE // 2 + 8
        px = int(left + pad + max(0.0, min(1.0, norm_x)) * max(1, w - 2 * pad)) - RING_SIZE // 2
        py = int(top + pad + max(0.0, min(1.0, norm_y)) * max(1, h - 2 * pad)) - RING_SIZE // 2

        if not self._visible:
            self._win.deiconify()
            self._win.attributes("-topmost", True)
            self._visible = True
            try:
                _apply_clickthrough(self._win.winfo_id())
            except Exception:
                pass

        self._win.geometry(f"{RING_SIZE}x{RING_SIZE}+{px}+{py}")

        c = self._canvas
        c.delete("all")

        # Deep violet stage disc + vibrant Just Dance neon ring
        ring_col = "#FF2E88" if zone == "SELECT" else ("#FF4D6D" if zone == "BACK" else "#00E0FF")
        c.create_oval(16, 16, 80, 80, fill="#240E45", outline=ring_col, width=4)

        # Megastar Gold radial hold/dwell fill arc
        prog = max(0.0, min(1.0, float(progress)))
        if prog > 0.03:
            extent = -int(359 * prog)
            c.create_arc(
                8, 8, 88, 88,
                start=90,
                extent=extent,
                style=tk.ARC,
                outline="#FFD426",
                width=7,
            )

        self._draw_center_icon(c, zone)

    def destroy(self) -> None:
        try:
            self._win.destroy()
        except Exception:
            pass
