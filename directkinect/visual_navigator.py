"""Visual-guided keyboard auto-navigation ("Smart Point") for keyboard-only games.

How the hack works (zero game memory injection — pure screen-diff + SendInput!):
1. When you point your hand cursor at any button/tile `(tx, ty)` in a keyboard-only
   game menu (such as Legacy Lab / Just Dance), this module captures tiny 160x90
   frames of the active game window via Win32 PrintWindow (PW_RENDERFULLCONTENT)
   with automatic BitBlt fallback.
2. It tracks a rolling idle-noise map so animated backgrounds and song preview
   videos are automatically subtracted out.
3. Each time it sends a single arrow key (`Left`/`Right`/`Up`/`Down`), it diffs
   the before/after frames to locate the exact screen coordinates `(sel_x, sel_y)`
   and grid step size `(step_x, step_y)` of the game's moving highlight!
4. Closed-loop visual servoing keeps stepping toward your cursor (with edge,
   wrap-around, overshoot, and carousel detection so it never oscillates) until
   the game's highlight lands directly under your hand -> LOCKED -> Dwell Enter!
"""

from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

import cv2
import numpy as np

from .menu_gestures import (
    VK_DOWN,
    VK_LEFT,
    VK_RIGHT,
    VK_UP,
    is_legacylab_foreground,
    send_game_key,
)

CAP_W = 160
CAP_H = 90

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
HALFTONE = 4
BI_RGB = 0
DIB_RGB_COLORS = 0

DIR_TO_VK = {
    "LEFT": VK_LEFT,
    "RIGHT": VK_RIGHT,
    "UP": VK_UP,
    "DOWN": VK_DOWN,
}
OPPOSITE_DIR = {
    "LEFT": "RIGHT",
    "RIGHT": "LEFT",
    "UP": "DOWN",
    "DOWN": "UP",
}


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


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.PrintWindow.restype = wintypes.BOOL
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.SetStretchBltMode.restype = ctypes.c_int
_gdi32.StretchBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.DWORD,
]
_gdi32.StretchBlt.restype = wintypes.BOOL


# -----------------------------------------------------------------------------
# Fast Win32 Game Window Downscaled Capture (160x90 RGB)
# -----------------------------------------------------------------------------

def _read_dib_downscale(src_dc: int, sx: int, sy: int, sw: int, sh: int) -> Optional[np.ndarray]:
    """StretchBlt (sx, sy, sw, sh) from src_dc into a tiny CAP_W x CAP_H RGB array."""
    if sw < 64 or sh < 64:
        return None
    dst_dc = _gdi32.CreateCompatibleDC(src_dc)
    if not dst_dc:
        return None
    hbmp = None
    old = None
    try:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = CAP_W
        bmi.bmiHeader.biHeight = -CAP_H
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits = ctypes.c_void_p(0)
        hbmp = _gdi32.CreateDIBSection(
            dst_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits.value:
            return None
        old = _gdi32.SelectObject(dst_dc, hbmp)
        _gdi32.SetStretchBltMode(dst_dc, HALFTONE)
        ok = _gdi32.StretchBlt(dst_dc, 0, 0, CAP_W, CAP_H, src_dc, sx, sy, sw, sh, SRCCOPY)
        if not ok:
            return None
        raw = (ctypes.c_ubyte * (CAP_W * CAP_H * 4)).from_address(bits.value)
        bgra = np.frombuffer(raw, dtype=np.uint8).reshape((CAP_H, CAP_W, 4))
        return bgra[:, :, [2, 1, 0]].copy()  # RGB uint8
    finally:
        if old:
            _gdi32.SelectObject(dst_dc, old)
        if hbmp:
            _gdi32.DeleteObject(hbmp)
        _gdi32.DeleteDC(dst_dc)


def capture_foreground_frame() -> tuple[Optional[np.ndarray], bool]:
    """Capture active window as (90, 160, 3) RGB uint8.

    Returns (frame, includes_overlay).
    Prefers PrintWindow(PW_RENDERFULLCONTENT) which works on DX11/UbiArt windows
    AND naturally excludes our topmost cursor overlay. Falls back to desktop BitBlt.
    """
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return None, False

    rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None, False
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w < 160 or h < 120:
        return None, False

    scr_dc = _user32.GetDC(None)
    if not scr_dc:
        return None, False

    try:
        # 1) Try PrintWindow (captures DX11/DWM cleanly without topmost cursor overlay)
        full_dc = _gdi32.CreateCompatibleDC(scr_dc)
        if full_dc:
            full_bmp = None
            full_old = None
            try:
                full_bmp = _gdi32.CreateCompatibleBitmap(scr_dc, w, h)
                if full_bmp:
                    full_old = _gdi32.SelectObject(full_dc, full_bmp)
                    if _user32.PrintWindow(hwnd, full_dc, PW_RENDERFULLCONTENT):
                        frame = _read_dib_downscale(full_dc, 0, 0, w, h)
                        if frame is not None and float(frame.std()) >= 2.0:
                            return frame, False
            finally:
                if full_old:
                    _gdi32.SelectObject(full_dc, full_old)
                if full_bmp:
                    _gdi32.DeleteObject(full_bmp)
                _gdi32.DeleteDC(full_dc)

        # 2) Fallback: Desktop DC BitBlt clipped to monitor bounds
        sw = max(1, int(_user32.GetSystemMetrics(0)))
        sh = max(1, int(_user32.GetSystemMetrics(1)))
        x0 = max(0, int(rect.left))
        y0 = max(0, int(rect.top))
        x1 = min(sw, int(rect.right))
        y1 = min(sh, int(rect.bottom))
        frame = _read_dib_downscale(scr_dc, x0, y0, x1 - x0, y1 - y0)
        if frame is not None and float(frame.std()) >= 2.0:
            return frame, True
    finally:
        _user32.ReleaseDC(None, scr_dc)

    return None, False


# -----------------------------------------------------------------------------
# Pure Visual Diff & Highlight Position Estimator (Fully Unit-Testable!)
# -----------------------------------------------------------------------------

@dataclass
class StepAnalysis:
    kind: str                  # "moved" | "edge" | "carousel"
    sel_x: float = 0.5         # 0..1 normalized highlight center X
    sel_y: float = 0.5         # 0..1 normalized highlight center Y
    sel_w: float = 0.14        # 0..1 normalized highlight width
    sel_h: float = 0.14        # 0..1 normalized highlight height
    step: float = 0.0          # 0..1 estimated tile spacing along moved axis
    wrapped: bool = False
    changed_frac: float = 0.0


def _luma_and_sat(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    f = rgb.astype(np.float32)
    luma = 0.299 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.114 * f[:, :, 2]
    sat = np.max(f, axis=2) - np.min(f, axis=2)
    return luma, sat


def analyze_step_diff(
    before: np.ndarray,
    after: np.ndarray,
    direction: str,
    idle_noise: Optional[np.ndarray] = None,
    cursor_xy: Optional[tuple[float, float]] = None,
) -> StepAnalysis:
    """Compare before/after frames across a single arrow press to find the NEW highlight."""
    h, w = before.shape[:2]
    diff_raw = np.max(
        np.abs(after.astype(np.float32) - before.astype(np.float32)),
        axis=2,
    )
    if idle_noise is not None and idle_noise.shape == diff_raw.shape:
        signal = np.clip(diff_raw - 1.8 * idle_noise - 11.0, 0.0, 255.0)
    else:
        signal = np.clip(diff_raw - 11.0, 0.0, 255.0)

    # Mask out our own floating cursor circle if desktop BitBlt fallback was used
    if cursor_xy is not None:
        cx_px = int(np.clip(cursor_xy[0] * w, 0, w - 1))
        cy_px = int(np.clip(cursor_xy[1] * h, 0, h - 1))
        rad = max(7, int(round(0.065 * max(w, h))))
        cv2.circle(signal, (cx_px, cy_px), rad, 0.0, -1)

    changed_mask = signal > 16.0
    changed_frac = float(changed_mask.mean())
    max_sig = float(signal.max())

    if changed_frac < 0.0022 or max_sig < 20.0:
        return StepAnalysis(kind="edge", changed_frac=changed_frac)

    # Wide full-band shift -> scrolling carousel or page transition
    if changed_frac > 0.36:
        return StepAnalysis(kind="carousel", changed_frac=changed_frac)

    # Isolate strong highlight-change blobs
    thresh = max(16.0, max_sig * 0.28)
    bw_mask = (signal >= thresh).astype(np.uint8)
    kernel = np.ones((3, 3), dtype=np.uint8)
    bw_mask = cv2.morphologyEx(bw_mask, cv2.MORPH_CLOSE, kernel)

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(bw_mask, connectivity=8)

    luma_b, sat_b = _luma_and_sat(before)
    luma_a, sat_a = _luma_and_sat(after)
    gain_map = (luma_a - luma_b) + 0.55 * (sat_a - sat_b)

    blobs: list[dict] = []
    for lbl in range(1, num_labels):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < 9:
            continue
        x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
        y0 = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])

        roi_mask = labels[y0 : y0 + bh, x0 : x0 + bw] == lbl
        roi_sig = signal[y0 : y0 + bh, x0 : x0 + bw] * roi_mask
        energy = float(roi_sig.sum())
        if energy <= 1.0:
            continue

        ys, xs = np.nonzero(roi_mask)
        weights = roi_sig[ys, xs]
        w_sum = float(weights.sum())
        cx = (x0 + float(np.dot(xs, weights)) / w_sum) / float(w)
        cy = (y0 + float(np.dot(ys, weights)) / w_sum) / float(h)
        gain = float(gain_map[y0 : y0 + bh, x0 : x0 + bw][roi_mask].mean())

        blobs.append({
            "cx": cx,
            "cy": cy,
            "x0": x0 / float(w),
            "y0": y0 / float(h),
            "bw": bw / float(w),
            "bh": bh / float(h),
            "x0_px": x0,
            "y0_px": y0,
            "bw_px": bw,
            "bh_px": bh,
            "energy": energy,
            "gain": gain,
            "lbl": lbl,
        })

    if not blobs:
        return StepAnalysis(kind="edge", changed_frac=changed_frac)

    blobs.sort(key=lambda b: b["energy"], reverse=True)

    # Movement unit vector in normalized screen coordinates
    ux, uy = {
        "RIGHT": (1.0, 0.0),
        "LEFT": (-1.0, 0.0),
        "DOWN": (0.0, 1.0),
        "UP": (0.0, -1.0),
    }[direction]

    # Case 1: Two strong separate blobs (old deselected tile + new selected tile)
    if len(blobs) >= 2 and blobs[1]["energy"] >= 0.16 * blobs[0]["energy"]:
        a, b = blobs[0], blobs[1]
        proj_a = a["cx"] * ux + a["cy"] * uy
        proj_b = b["cx"] * ux + b["cy"] * uy
        fwd, back = (a, b) if proj_a >= proj_b else (b, a)
        axis_span = abs(proj_a - proj_b)

        # Detect menu wrap-around (e.g., rightmost tile -> leftmost tile on RIGHT)
        wrapped = (back["gain"] > fwd["gain"] + 10.0) and (axis_span > 0.40)
        chosen = back if wrapped else fwd
        step = 0.0 if wrapped else float(np.clip(axis_span, 0.06, 0.45))

        return StepAnalysis(
            kind="moved",
            sel_x=chosen["cx"],
            sel_y=chosen["cy"],
            sel_w=float(np.clip(chosen["bw"], 0.06, 0.35)),
            sel_h=float(np.clip(chosen["bh"], 0.06, 0.35)),
            step=step,
            wrapped=wrapped,
            changed_frac=changed_frac,
        )

    # Case 2: Single dominant blob (either touching adjacent tiles OR single glow)
    b = blobs[0]
    horiz = direction in ("LEFT", "RIGHT")
    if horiz and b["bw"] >= 0.14 and b["bw"] > 1.25 * b["bh"]:
        # Adjacent horizontal tiles merged: split into left & right halves
        mid_x = b["x0_px"] + b["bw_px"] // 2
        left_mask = (labels[b["y0_px"] : b["y0_px"] + b["bh_px"], b["x0_px"] : mid_x] == b["lbl"])
        right_mask = (labels[b["y0_px"] : b["y0_px"] + b["bh_px"], mid_x : b["x0_px"] + b["bw_px"]] == b["lbl"])
        g_left = float(gain_map[b["y0_px"] : b["y0_px"] + b["bh_px"], b["x0_px"] : mid_x][left_mask].mean()) if left_mask.any() else 0.0
        g_right = float(gain_map[b["y0_px"] : b["y0_px"] + b["bh_px"], mid_x : b["x0_px"] + b["bw_px"]][right_mask].mean()) if right_mask.any() else 0.0
        pick_right = (direction == "RIGHT")
        if pick_right and g_left > g_right + 14.0:
            pick_right = False
        elif (not pick_right) and g_right > g_left + 14.0:
            pick_right = True
        sel_x = b["x0"] + (0.75 if pick_right else 0.25) * b["bw"]
        half_w = float(np.clip(b["bw"] * 0.5, 0.06, 0.35))
        return StepAnalysis(
            kind="moved",
            sel_x=sel_x,
            sel_y=b["cy"],
            sel_w=half_w,
            sel_h=float(np.clip(b["bh"], 0.06, 0.35)),
            step=half_w,
            changed_frac=changed_frac,
        )
    if (not horiz) and b["bh"] >= 0.14 and b["bh"] > 1.25 * b["bw"]:
        # Adjacent vertical tiles merged: split into top & bottom halves
        mid_y = b["y0_px"] + b["bh_px"] // 2
        top_mask = (labels[b["y0_px"] : mid_y, b["x0_px"] : b["x0_px"] + b["bw_px"]] == b["lbl"])
        bot_mask = (labels[mid_y : b["y0_px"] + b["bh_px"], b["x0_px"] : b["x0_px"] + b["bw_px"]] == b["lbl"])
        g_top = float(gain_map[b["y0_px"] : mid_y, b["x0_px"] : b["x0_px"] + b["bw_px"]][top_mask].mean()) if top_mask.any() else 0.0
        g_bot = float(gain_map[mid_y : b["y0_px"] + b["bh_px"], b["x0_px"] : b["x0_px"] + b["bw_px"]][bot_mask].mean()) if bot_mask.any() else 0.0
        pick_bot = (direction == "DOWN")
        if pick_bot and g_top > g_bot + 14.0:
            pick_bot = False
        elif (not pick_bot) and g_bot > g_top + 14.0:
            pick_bot = True
        sel_y = b["y0"] + (0.75 if pick_bot else 0.25) * b["bh"]
        half_h = float(np.clip(b["bh"] * 0.5, 0.06, 0.35))
        return StepAnalysis(
            kind="moved",
            sel_x=b["cx"],
            sel_y=sel_y,
            sel_w=float(np.clip(b["bw"], 0.06, 0.35)),
            sel_h=half_h,
            step=half_h,
            changed_frac=changed_frac,
        )

    # Compact single blob -> its centroid IS the active highlight!
    return StepAnalysis(
        kind="moved",
        sel_x=b["cx"],
        sel_y=b["cy"],
        sel_w=float(np.clip(b["bw"], 0.06, 0.35)),
        sel_h=float(np.clip(b["bh"], 0.06, 0.35)),
        step=0.0,
        changed_frac=changed_frac,
    )


# -----------------------------------------------------------------------------
# Asynchronous Closed-Loop Visual Target Seeker
# -----------------------------------------------------------------------------

@dataclass
class SeekerStatus:
    state: str = "IDLE"          # "IDLE" | "SEEKING" | "LOCKED" | "CAROUSEL" | "FALLBACK"
    last_step_dir: str = ""      # "LEFT" | "RIGHT" | "UP" | "DOWN" | ""
    sel_known: bool = False
    sel_x: float = 0.5
    sel_y: float = 0.5
    capture_ok: bool = True
    blocked_by_focus: bool = False


class VisualTargetSeeker:
    """Background closed-loop visual servoing engine that steers arrow keys to cursor."""

    STEP_SETTLE_SEC = 0.17       # Wait after keypress for game highlight animation
    HAND_SETTLE_SEC = 0.14       # Hand must slow down briefly before triggering seek
    MAX_STEPS_PER_TARGET = 12
    TARGET_MOVE_RESET_DIST = 0.065

    def __init__(
        self,
        key_sender: Optional[Callable[[int], None]] = None,
        frame_capturer: Optional[Callable[[], tuple[Optional[np.ndarray], bool]]] = None,
        focus_checker: Optional[Callable[[], bool]] = None,
        on_step_fired: Optional[Callable[[str], None]] = None,
        step_settle_sec: float = STEP_SETTLE_SEC,
        hand_settle_sec: float = HAND_SETTLE_SEC,
    ) -> None:
        self._send_key = key_sender or (lambda vk: send_game_key(vk, hold_sec=0.04))
        self._capture = frame_capturer or capture_foreground_frame
        self._is_focused = focus_checker or is_legacylab_foreground
        self._on_step_fired = on_step_fired
        self._step_settle_sec = step_settle_sec
        self._hand_settle_sec = hand_settle_sec

        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # Inputs pushed from pose loop
        self._active = False
        self._only_when_focused = True
        self._tx = 0.5
        self._ty = 0.5
        self._last_move_time = 0.0
        self._anchor_tx = 0.5
        self._anchor_ty = 0.5

        # Tracked highlight & layout state
        self._sel_known = False
        self._sel_x = 0.5
        self._sel_y = 0.5
        self._sel_w = 0.14
        self._sel_h = 0.14
        self._step_x = 0.16
        self._step_y = 0.16

        # Per-target servo state
        self._x_settled = False
        self._y_settled = False
        self._x_corrected = False
        self._y_corrected = False
        self._steps_for_target = 0
        self._carousel_until = 0.0
        self._capture_fail_streak = 0
        self._idle_noise: Optional[np.ndarray] = None
        self._prev_idle_frame: Optional[np.ndarray] = None

        self._status = SeekerStatus()

    def ensure_started(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="DirectKinectVisualSeeker")
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def notify_screen_changed(self) -> None:
        """Reset highlight tracking after Enter/Backspace or menu switch."""
        with self._lock:
            self._sel_known = False
            self._x_settled = False
            self._y_settled = False
            self._x_corrected = False
            self._y_corrected = False
            self._steps_for_target = 0
            self._carousel_until = 0.0
            self._idle_noise = None
            self._prev_idle_frame = None
            self._status.sel_known = False
            if self._status.state == "LOCKED":
                self._status.state = "IDLE"

    def set_target(
        self,
        active: bool,
        tx: float,
        ty: float,
        only_when_focused: bool = True,
        now: Optional[float] = None,
    ) -> SeekerStatus:
        """Update cursor target from the pose loop (non-blocking)."""
        t = time.monotonic() if now is None else now
        if active:
            self.ensure_started()

        with self._lock:
            self._active = active
            self._only_when_focused = only_when_focused
            if not active:
                self._status.state = "IDLE"
                self._status.last_step_dir = ""
                return SeekerStatus(**self._status.__dict__)

            moved = math.hypot(tx - self._anchor_tx, ty - self._anchor_ty)
            self._tx = tx
            self._ty = ty
            if moved > self.TARGET_MOVE_RESET_DIST:
                self._anchor_tx = tx
                self._anchor_ty = ty
                self._last_move_time = t
                self._x_settled = False
                self._y_settled = False
                self._x_corrected = False
                self._y_corrected = False
                self._steps_for_target = 0
                if self._status.state == "LOCKED":
                    self._status.state = "SEEKING"

            return SeekerStatus(**self._status.__dict__)

    def get_status(self) -> SeekerStatus:
        with self._lock:
            return SeekerStatus(**self._status.__dict__)

    def _update_idle_noise(self, frame: np.ndarray) -> None:
        if self._prev_idle_frame is not None and self._prev_idle_frame.shape == frame.shape:
            delta = np.max(
                np.abs(frame.astype(np.float32) - self._prev_idle_frame.astype(np.float32)),
                axis=2,
            )
            # If the whole screen suddenly jumped, user navigated manually -> reset highlight!
            if float((delta > 28.0).mean()) > 0.45:
                with self._lock:
                    self._sel_known = False
                    self._status.sel_known = False
                    self._idle_noise = None
            else:
                if self._idle_noise is None:
                    self._idle_noise = delta
                else:
                    self._idle_noise = 0.72 * self._idle_noise + 0.28 * delta
        self._prev_idle_frame = frame

    def _choose_next_direction(self, tx: float, ty: float) -> Optional[str]:
        """Decide which arrow key gets the highlight closer to (tx, ty), or None if arrived."""
        if not self._sel_known:
            dx = tx - 0.5
            dy = ty - 0.5
            if self._x_settled and self._y_settled:
                return None
            if (not self._x_settled) and (self._y_settled or abs(dx) >= abs(dy)):
                return "RIGHT" if dx >= 0 else "LEFT"
            if not self._y_settled:
                return "DOWN" if dy >= 0 else "UP"
            return None

        dx = tx - self._sel_x
        dy = ty - self._sel_y
        tol_x = max(0.065, 0.54 * self._sel_w, 0.48 * self._step_x)
        tol_y = max(0.065, 0.54 * self._sel_h, 0.48 * self._step_y)

        need_x = (not self._x_settled) and (abs(dx) > tol_x)
        need_y = (not self._y_settled) and (abs(dy) > tol_y)
        if not need_x and not need_y:
            return None

        rx = abs(dx) / max(0.08, self._step_x) if need_x else 0.0
        ry = abs(dy) / max(0.08, self._step_y) if need_y else 0.0
        if rx >= ry:
            return "RIGHT" if dx > 0 else "LEFT"
        return "DOWN" if dy > 0 else "UP"

    def step_once(self, now: Optional[float] = None) -> None:
        """Execute one iteration of visual capture + seek decision (callable directly in tests)."""
        t = time.monotonic() if now is None else now
        with self._lock:
            if not self._active:
                return
            tx, ty = self._tx, self._ty
            only_focused = self._only_when_focused
            hand_still_sec = t - self._last_move_time
            steps_taken = self._steps_for_target
            in_carousel = t < self._carousel_until

        if only_focused and not self._is_focused():
            with self._lock:
                self._status.blocked_by_focus = True
                self._status.state = "IDLE"
            return

        with self._lock:
            self._status.blocked_by_focus = False

        # Wait briefly while hand is rapidly sweeping so we don't spam keys mid-motion
        if hand_still_sec < self._hand_settle_sec:
            frame, _ = self._capture()
            if frame is not None:
                self._capture_fail_streak = 0
                self._update_idle_noise(frame)
            with self._lock:
                self._status.state = "SEEKING"
                self._status.last_step_dir = ""
            return

        # Scrolling carousel mode: aim left/right of center to scroll, center locks & selects!
        if in_carousel:
            dx_c = tx - 0.5
            if abs(dx_c) <= 0.16:
                with self._lock:
                    self._status.state = "LOCKED"
                    self._status.last_step_dir = ""
                return
            direction = "RIGHT" if dx_c > 0 else "LEFT"
            self._send_key(DIR_TO_VK[direction])
            if self._on_step_fired:
                self._on_step_fired(direction)
            with self._lock:
                self._status.state = "CAROUSEL"
                self._status.last_step_dir = direction
            if self._step_settle_sec > 0:
                time.sleep(max(0.22, self._step_settle_sec))
            return

        # Decide whether we already arrived or maxed out steps for this cursor position
        with self._lock:
            if steps_taken >= self.MAX_STEPS_PER_TARGET:
                self._status.state = "LOCKED"
                self._status.last_step_dir = ""
                return
            direction = self._choose_next_direction(tx, ty)
            if direction is None:
                self._status.state = "LOCKED"
                self._status.last_step_dir = ""
                return

        # Capture BEFORE frame
        before, inc_ov_before = self._capture()
        if before is None:
            self._capture_fail_streak += 1
            if self._capture_fail_streak >= 3:
                with self._lock:
                    self._status.capture_ok = False
                    self._status.state = "FALLBACK"
            return
        self._capture_fail_streak = 0
        self._update_idle_noise(before)

        with self._lock:
            prev_known = self._sel_known
            prev_sel_x, prev_sel_y = self._sel_x, self._sel_y
            self._status.capture_ok = True
            self._status.state = "SEEKING"
            self._status.last_step_dir = direction

        # Send ONE arrow step and wait for menu highlight tween
        self._send_key(DIR_TO_VK[direction])
        if self._on_step_fired:
            self._on_step_fired(direction)
        if self._step_settle_sec > 0:
            time.sleep(self._step_settle_sec)

        # Capture AFTER frame and compute clean visual diff
        after, inc_ov_after = self._capture()
        if after is None:
            return
        self._prev_idle_frame = after

        cursor_mask_xy = (tx, ty) if (inc_ov_before or inc_ov_after) else None
        res = analyze_step_diff(
            before=before,
            after=after,
            direction=direction,
            idle_noise=self._idle_noise,
            cursor_xy=cursor_mask_xy,
        )

        horiz = direction in ("LEFT", "RIGHT")
        corrective_dir: Optional[str] = None

        with self._lock:
            self._steps_for_target += 1

            if res.kind == "edge":
                if horiz:
                    self._x_settled = True
                else:
                    self._y_settled = True
                # If we haven't located highlight yet and hit an edge, try perpendicular axis or settle
                if not self._sel_known and self._x_settled and self._y_settled:
                    self._status.state = "LOCKED"
                return

            if res.kind == "carousel":
                self._carousel_until = time.monotonic() + 1.8
                self._status.state = "CAROUSEL"
                return

            # res.kind == "moved" -> Update highlight tracker!
            self._sel_known = True
            self._sel_x = res.sel_x
            self._sel_y = res.sel_y
            self._sel_w = 0.5 * self._sel_w + 0.5 * res.sel_w if prev_known else res.sel_w
            self._sel_h = 0.5 * self._sel_h + 0.5 * res.sel_h if prev_known else res.sel_h
            if res.step > 0.05:
                if horiz:
                    self._step_x = 0.5 * self._step_x + 0.5 * res.step
                else:
                    self._step_y = 0.5 * self._step_y + 0.5 * res.step

            self._status.sel_known = True
            self._status.sel_x = self._sel_x
            self._status.sel_y = self._sel_y

            # Overshoot / axis-crossing guard so we NEVER oscillate between 2 tiles!
            if prev_known:
                if horiz:
                    prev_err = abs(tx - prev_sel_x)
                    new_err = abs(tx - self._sel_x)
                    crossed = (prev_sel_x - tx) * (self._sel_x - tx) <= 0
                    if res.wrapped or new_err > prev_err + 0.025:
                        self._x_settled = True
                        if not self._x_corrected and not res.wrapped:
                            self._x_corrected = True
                            corrective_dir = OPPOSITE_DIR[direction]
                            self._sel_x = prev_sel_x
                            self._status.sel_x = prev_sel_x
                    elif crossed:
                        self._x_settled = True
                else:
                    prev_err = abs(ty - prev_sel_y)
                    new_err = abs(ty - self._sel_y)
                    crossed = (prev_sel_y - ty) * (self._sel_y - ty) <= 0
                    if res.wrapped or new_err > prev_err + 0.025:
                        self._y_settled = True
                        if not self._y_corrected and not res.wrapped:
                            self._y_corrected = True
                            corrective_dir = OPPOSITE_DIR[direction]
                            self._sel_y = prev_sel_y
                            self._status.sel_y = prev_sel_y
                    elif crossed:
                        self._y_settled = True

            # Check immediately if we have arrived at the target!
            if self._choose_next_direction(tx, ty) is None and corrective_dir is None:
                self._status.state = "LOCKED"
                self._status.last_step_dir = ""

        # If we overshot onto a worse tile, bounce back 1 step to the closer tile!
        if corrective_dir is not None:
            self._send_key(DIR_TO_VK[corrective_dir])
            if self._on_step_fired:
                self._on_step_fired(corrective_dir)
            if self._step_settle_sec > 0:
                time.sleep(self._step_settle_sec)
            with self._lock:
                if self._choose_next_direction(tx, ty) is None:
                    self._status.state = "LOCKED"
                    self._status.last_step_dir = ""

    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            with self._lock:
                active = self._active
            if not active:
                self._stop_ev.wait(0.05)
                continue
            try:
                self.step_once()
            except Exception:
                pass
            self._stop_ev.wait(0.03)
