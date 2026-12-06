"""Floating click-through Xbox Kinect-style hand cursor overlay for Windows.

Uses a native Win32 per-pixel alpha layered window (UpdateLayeredWindow + ULW_ALPHA)
backed by a Pillow supersampled RGBA -> premultiplied 32-bit BGRA DIB section.
This completely eliminates Tkinter -transparentcolor GDI black-render bugs over
DirectX games and renders razor-sharp, glowing anti-aliased icons at 30+ FPS
without ever stealing focus or intercepting clicks/keys.
"""

from __future__ import annotations

import ctypes
import math
from ctypes import wintypes
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw

from .menu_gestures import get_target_rect

RING_SIZE = 104
_SS = 2  # 2x supersampling for crisp anti-aliased rings & icons

# Win32 constants
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

BI_RGB = 0
DIB_RGB_COLORS = 0
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
ULW_ALPHA = 0x00000002

ERROR_CLASS_ALREADY_EXISTS = 1410

_CLASS_NAME = "DirectKinectAlphaCursorOverlay"
_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t

_user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
_user32.RegisterClassExW.restype = wintypes.ATOM

_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND

_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.DestroyWindow.restype = wintypes.BOOL

_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL

_user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL

_user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
    wintypes.HDC, ctypes.POINTER(_POINT), wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
]
_user32.UpdateLayeredWindow.restype = wintypes.BOOL

_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL

_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP

_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL

_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# Keep callback reference alive for process lifetime
_WNDPROC_REF = _WNDPROC_TYPE(_wnd_proc)
_CLASS_REGISTERED = False


def _ensure_window_class() -> int:
    global _CLASS_REGISTERED
    hinst = _kernel32.GetModuleHandleW(None)
    if not _CLASS_REGISTERED:
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = _WNDPROC_REF
        wc.hInstance = hinst
        wc.lpszClassName = _CLASS_NAME
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if atom != 0 or ctypes.get_last_error() == ERROR_CLASS_ALREADY_EXISTS:
            _CLASS_REGISTERED = True
    return hinst


# -----------------------------------------------------------------------------
# Pure Pillow Anti-Aliased Xbox Kinect + Just Dance Cursor Renderer
# -----------------------------------------------------------------------------

def _star_points(cx: float, cy: float, r_outer: float, r_inner: float) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = r_outer if i % 2 == 0 else r_inner
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _draw_xbox_hand(draw: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill: tuple[int, int, int, int]) -> None:
    """Draw a clean, unmistakable Xbox Kinect-style bright open hand silhouette."""
    # Palm rounded rectangle
    draw.rounded_rectangle(
        [cx - 11.5 * s, cy - 1.5 * s, cx + 11.5 * s, cy + 16.5 * s],
        radius=7.5 * s,
        fill=fill,
    )
    # 4 upright fingers (index, middle, ring, pinky)
    fingers = [
        (cx - 8.4 * s, cy - 15.0 * s, cx - 3.6 * s, cy + 2.5 * s),
        (cx - 2.6 * s, cy - 18.5 * s, cx + 2.4 * s, cy + 2.5 * s),
        (cx + 3.4 * s, cy - 16.0 * s, cx + 8.2 * s, cy + 2.5 * s),
        (cx + 8.9 * s, cy - 10.5 * s, cx + 13.0 * s, cy + 4.5 * s),
    ]
    for x0, y0, x1, y1 in fingers:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=2.4 * s, fill=fill)

    # Angled thumb on the left side
    thumb_poly = [
        (cx - 10.0 * s, cy + 11.5 * s),
        (cx - 18.2 * s, cy + 1.5 * s),
        (cx - 14.5 * s, cy - 2.2 * s),
        (cx - 7.5 * s, cy + 4.5 * s),
    ]
    draw.polygon(thumb_poly, fill=fill)
    # Round thumb tip
    draw.ellipse([cx - 18.5 * s, cy - 2.3 * s, cx - 13.8 * s, cy + 2.4 * s], fill=fill)


def render_cursor_rgba(zone: str, progress: float, size: int = RING_SIZE) -> Image.Image:
    """Render a crisp, glowing RGBA Xbox-Kinect cursor ring image."""
    ss = _SS
    w = size * ss
    cx = cy = w * 0.5
    s = (size / 104.0) * ss

    img = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")

    z = (zone or "").upper()
    prog = max(0.0, min(1.0, float(progress)))

    # Palette per state
    if z in ("SELECT", "LOCKED"):
        ring_rgb = (255, 46, 136)      # Just Dance Hot Pink
        glow_rgb = (255, 92, 170)
    elif z == "BACK":
        ring_rgb = (255, 77, 109)      # Coral Red
        glow_rgb = (255, 110, 136)
    elif z == "SEEK":
        ring_rgb = (0, 255, 170)       # Neon Mint (auto-seeking highlight)
        glow_rgb = (80, 255, 200)
    else:
        ring_rgb = (0, 224, 255)       # Electric Cyan
        glow_rgb = (64, 236, 255)

    # Soft multi-ring outer neon glow (true per-pixel alpha!)
    for extra_r, alpha in ((44.0, 38), (40.5, 78)):
        r = extra_r * s
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*glow_rgb, alpha))

    # Translucent deep Just Dance plum stage disc
    r_disc = 35.5 * s
    draw.ellipse(
        [cx - r_disc, cy - r_disc, cx + r_disc, cy + r_disc],
        fill=(34, 13, 66, 218),
        outline=(*ring_rgb, 255),
        width=max(2, int(round(4.0 * s))),
    )

    # Subtle bright white inner rim so the ring always pops over dark AND light scenes
    r_inner = 31.2 * s
    draw.ellipse(
        [cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner],
        outline=(255, 255, 255, 115),
        width=max(1, int(round(1.5 * s))),
    )

    # Megastar Gold radial hold / dwell progress arc around the outside of the ring
    if prog > 0.03:
        r_arc = 43.0 * s
        bbox = [cx - r_arc, cy - r_arc, cx + r_arc, cy + r_arc]
        start_deg = -90.0
        end_deg = start_deg + 359.5 * prog
        draw.arc(
            bbox,
            start=start_deg,
            end=end_deg,
            fill=(255, 212, 38, 255),  # Megastar Gold
            width=max(3, int(round(6.5 * s))),
        )
        # Bright gold highlight cap at the leading edge
        rad = math.radians(end_deg)
        tip_x = cx + (r_arc - 3.2 * s) * math.cos(rad)
        tip_y = cy + (r_arc - 3.2 * s) * math.sin(rad)
        tr = 3.6 * s
        draw.ellipse([tip_x - tr, tip_y - tr, tip_x + tr, tip_y + tr], fill=(255, 248, 200, 255))

    # Crisp center icon (pure bright white / gold, NEVER dark!)
    white = (255, 255, 255, 255)
    halo = (*ring_rgb, 140)

    if z == "RIGHT":
        pts = [(cx - 11 * s, cy - 14 * s), (cx + 16 * s, cy), (cx - 11 * s, cy + 14 * s)]
        draw.polygon(pts, fill=white, outline=halo)
    elif z == "LEFT":
        pts = [(cx + 11 * s, cy - 14 * s), (cx - 16 * s, cy), (cx + 11 * s, cy + 14 * s)]
        draw.polygon(pts, fill=white, outline=halo)
    elif z == "UP":
        pts = [(cx, cy - 16 * s), (cx + 14 * s, cy + 11 * s), (cx - 14 * s, cy + 11 * s)]
        draw.polygon(pts, fill=white, outline=halo)
    elif z == "DOWN":
        pts = [(cx, cy + 16 * s), (cx + 14 * s, cy - 11 * s), (cx - 14 * s, cy - 11 * s)]
        draw.polygon(pts, fill=white, outline=halo)
    elif z == "BACK":
        pts = [
            (cx - 17 * s, cy),
            (cx - 3 * s, cy - 13 * s),
            (cx - 3 * s, cy - 5.5 * s),
            (cx + 16 * s, cy - 5.5 * s),
            (cx + 16 * s, cy + 5.5 * s),
            (cx - 3 * s, cy + 5.5 * s),
            (cx - 3 * s, cy + 13 * s),
        ]
        draw.polygon(pts, fill=white, outline=halo)
    elif z in ("SELECT", "LOCKED") and prog >= 0.15:
        # Bright Megastar Gold & White 5-point star while dwell-clicking!
        draw.polygon(_star_points(cx, cy, 19.5 * s, 9.0 * s), fill=(255, 255, 255, 255))
        draw.polygon(_star_points(cx, cy, 16.0 * s, 7.2 * s), fill=(255, 212, 38, 255))
    else:
        # Authentic bright white Xbox Kinect open hand icon!
        _draw_xbox_hand(draw, cx, cy, s, white)

    return img.resize((size, size), Image.Resampling.LANCZOS)


class FloatingCursorOverlay:
    """Native Win32 per-pixel alpha click-through Xbox Kinect hand cursor overlay."""

    def __init__(self, master=None) -> None:  # master kept for drop-in compatibility
        self._size = RING_SIZE
        self._hwnd: Optional[int] = None
        self._mem_dc: Optional[int] = None
        self._hbmp: Optional[int] = None
        self._old_bmp: Optional[int] = None
        self._bits_ptr = ctypes.c_void_p(0)
        self._visible = False
        self._last_render_key: Optional[tuple[str, int]] = None
        self._create_native_window()

    def _create_native_window(self) -> None:
        hinst = _ensure_window_class()
        ex_style = (
            WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_TOPMOST
            | WS_EX_NOACTIVATE
            | WS_EX_TOOLWINDOW
        )
        hwnd = _user32.CreateWindowExW(
            ex_style,
            _CLASS_NAME,
            "DirectKinectCursor",
            WS_POPUP,
            0,
            0,
            self._size,
            self._size,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return
        self._hwnd = hwnd

        scr_dc = _user32.GetDC(None)
        mem_dc = _gdi32.CreateCompatibleDC(scr_dc)
        if scr_dc:
            _user32.ReleaseDC(None, scr_dc)
        if not mem_dc:
            return
        self._mem_dc = mem_dc

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._size
        bmi.bmiHeader.biHeight = -self._size  # Top-down 32-bit BGRA DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p(0)
        hbmp = _gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits.value:
            return
        self._hbmp = hbmp
        self._bits_ptr = bits
        self._old_bmp = _gdi32.SelectObject(mem_dc, hbmp)

    def _upload_image(self, img: Image.Image) -> None:
        if not self._bits_ptr.value:
            return
        rgba = np.asarray(img, dtype=np.uint16)
        alpha = rgba[:, :, 3]
        bgra = np.empty((self._size, self._size, 4), dtype=np.uint8)
        # Premultiplied alpha required by Win32 ULW_ALPHA / AC_SRC_ALPHA
        bgra[:, :, 0] = ((rgba[:, :, 2] * alpha + 127) // 255).astype(np.uint8)  # B
        bgra[:, :, 1] = ((rgba[:, :, 1] * alpha + 127) // 255).astype(np.uint8)  # G
        bgra[:, :, 2] = ((rgba[:, :, 0] * alpha + 127) // 255).astype(np.uint8)  # R
        bgra[:, :, 3] = alpha.astype(np.uint8)                                   # A
        ctypes.memmove(self._bits_ptr.value, bgra.ctypes.data, bgra.nbytes)

    def hide(self) -> None:
        if self._visible and self._hwnd:
            _user32.ShowWindow(self._hwnd, SW_HIDE)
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
        if not self._hwnd or not self._mem_dc or not self._bits_ptr.value:
            return
        if not visible:
            self.hide()
            return

        left, top, w, h = get_target_rect(use_foreground_rect)
        pad = self._size // 2 + 8
        px = int(left + pad + max(0.0, min(1.0, norm_x)) * max(1, w - 2 * pad)) - self._size // 2
        py = int(top + pad + max(0.0, min(1.0, norm_y)) * max(1, h - 2 * pad)) - self._size // 2

        prog_bucket = int(round(max(0.0, min(1.0, float(progress))) * 60))
        render_key = ((zone or "").upper(), prog_bucket)
        if render_key != self._last_render_key:
            img = render_cursor_rgba(zone, progress, size=self._size)
            self._upload_image(img)
            self._last_render_key = render_key

        pt_dst = _POINT(px, py)
        sz = _SIZE(self._size, self._size)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        _user32.UpdateLayeredWindow(
            self._hwnd,
            None,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self._mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )

        if not self._visible:
            _user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            _user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            self._visible = True

    def destroy(self) -> None:
        self.hide()
        if self._mem_dc and self._old_bmp:
            _gdi32.SelectObject(self._mem_dc, self._old_bmp)
            self._old_bmp = None
        if self._hbmp:
            _gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
        if self._mem_dc:
            _gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        if self._hwnd:
            _user32.DestroyWindow(self._hwnd)
            self._hwnd = None
