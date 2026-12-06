"""Floating click-through Xbox Kinect-style hand cursor ring overlay for Windows.

Renders a lightweight 96x96 transparent topmost ring over the active game window
without ever stealing focus or intercepting clicks/keys.
"""

from __future__ import annotations

import ctypes
import tkinter as tk

from .menu_gestures import get_target_rect

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

TRANSPARENT_KEY = "#010101"
RING_SIZE = 96

ZONE_ICONS = {
    "LEFT": "◀",
    "RIGHT": "▶",
    "UP": "▲",
    "DOWN": "▼",
    "SELECT": "★",
    "BACK": "⌫",
}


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
        # Also apply to parent frame handle if Tk wrapped it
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
        # Inset slightly from screen edges so the 96px ring is always fully visible
        pad = RING_SIZE // 2 + 8
        px = int(left + pad + max(0.0, min(1.0, norm_x)) * max(1, w - 2 * pad)) - RING_SIZE // 2
        py = int(top + pad + max(0.0, min(1.0, norm_y)) * max(1, h - 2 * pad)) - RING_SIZE // 2

        if not self._visible:
            self._win.deiconify()
            self._win.attributes("-topmost", True)
            self._visible = True
            # Re-assert click-through after deiconify
            try:
                _apply_clickthrough(self._win.winfo_id())
            except Exception:
                pass

        self._win.geometry(f"{RING_SIZE}x{RING_SIZE}+{px}+{py}")

        c = self._canvas
        c.delete("all")

        # Deep plum core disc + Just Dance neon border
        ring_col = "#FF2E88" if zone == "SELECT" else ("#FF4D6D" if zone == "BACK" else "#00E0FF")
        c.create_oval(16, 16, 80, 80, fill="#1E0C38", outline=ring_col, width=4)

        # Megastar Gold radial dwell / hold fill arc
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

        icon = ZONE_ICONS.get(zone, "●")
        c.create_text(
            RING_SIZE // 2,
            RING_SIZE // 2,
            text=icon,
            fill="#FFFFFF",
            font=("Segoe UI", 22, "bold"),
        )

    def destroy(self) -> None:
        try:
            self._win.destroy()
        except Exception:
            pass
