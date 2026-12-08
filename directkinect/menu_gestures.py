"""Hands-free body menu navigation for Just Dance / Legacy Lab.

Supports three selectable modes (evaluated in true Kinect v1 3D space: +X = dancer's right, +Y = up):

1. Arrow Gestures ("arrows"):
   - Clap hands together in front of chest            -> Enter
   - T-Pose (BOTH arms stretched out sides, 0.55 s)   -> Backspace (never collides with clap!)
   - Right arm extended out right (hold 0.50 s)       -> Right Arrow (repeats every 0.50 s)
   - Left arm extended out left (hold 0.50 s)         -> Left Arrow  (repeats every 0.50 s)
   - Right arm raised high (hold 0.50 s)              -> Up Arrow    (repeats every 0.50 s)
   - Left arm raised high (hold 0.50 s)               -> Down Arrow  (repeats every 0.50 s)

2. Hand Aim ("cursor") — Directional Halo + Center Dwell:
   - Hold out Right Hand                              -> Activates floating Xbox Kinect hand cursor
   - Aim hand Left / Right / Up / Down (hold 0.50 s)  -> Left / Right / Up / Down Arrow (repeats)
   - Hold hand steady in Center (0.85 s dwell)        -> Enter (Select, latched until you move/drop)
   - Clap / T-Pose                                    -> Enter / Backspace

3. 1:1 Air Trackpad ("trackpad") — Hand-Drag Stepping + Dwell Click Anywhere!
   - Hold out Right Hand                              -> Engages virtual air trackpad + Xbox hand cursor
   - Slide hand Right / Left / Up / Down              -> Fires 1 arrow per step of hand travel (1:1!)
   - Drop & re-raise hand to clutch / reposition      -> Just like lifting your finger on a trackpad
   - Hold hand steady ANYWHERE (0.85 s dwell) or Clap -> Enter (Select, latched until you move/drop)
   - T-Pose (BOTH arms stretched out sides, 0.55 s)   -> Backspace

Shared Controls (all modes):
   - Both hands raised to head/above (0.80 s) or F8   -> Pause / Resume Menu Control (Dance Mode)
   - Physical keyboard Esc / Backspace in Dance Mode  -> Automatically resumes Menu Control
"""

from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

try:
    import winsound
except ImportError:
    winsound = None

# Kinect v1 joint indices
J_HIP_CENTER = 0
J_SPINE = 1
J_SHOULDER_CENTER = 2
J_HEAD = 3
J_SHOULDER_LEFT = 4
J_ELBOW_LEFT = 5
J_WRIST_LEFT = 6
J_HAND_LEFT = 7
J_SHOULDER_RIGHT = 8
J_ELBOW_RIGHT = 9
J_WRIST_RIGHT = 10
J_HAND_RIGHT = 11

# Win32 Virtual Keys & SendInput constants
VK_BACK = 0x08
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_F8 = 0x77

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MAPVK_VK_TO_VSC = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_CXSCREEN = 0
SM_CYSCREEN = 1

EXTENDED_VKS = {VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN}

ACTION_KEYS = {
    "LEFT": (VK_LEFT, "LEFT ARROW"),
    "RIGHT": (VK_RIGHT, "RIGHT ARROW"),
    "UP": (VK_UP, "UP ARROW"),
    "DOWN": (VK_DOWN, "DOWN ARROW"),
    "ENTER": (VK_RETURN, "CLAP - ENTER"),
    "BACK": (VK_BACK, "T-POSE - BACK"),
}


# -----------------------------------------------------------------------------
# Win32 SendInput (Keyboard + Mouse) + Foreground Window Helpers
# -----------------------------------------------------------------------------

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

_user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
_user32.MapVirtualKeyW.restype = wintypes.UINT

_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short

_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = wintypes.BOOL

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def is_key_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def is_legacylab_foreground() -> bool:
    """Return True if Legacy Lab / Just Dance is the active Windows foreground window."""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False

    title_buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, title_buf, 256)
    title_low = title_buf.value.lower()
    if "legacy lab" in title_low or "legacylab" in title_low or "just dance" in title_low:
        return True

    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        hproc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if hproc:
            try:
                path_buf = ctypes.create_unicode_buffer(512)
                size = wintypes.DWORD(512)
                if _kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(size)):
                    exe_low = path_buf.value.lower()
                    if "legacy lab" in exe_low or "legacylab" in exe_low:
                        return True
            finally:
                _kernel32.CloseHandle(hproc)
    return False


def get_target_rect(use_foreground: bool) -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of target window or primary monitor."""
    sw = max(1, int(_user32.GetSystemMetrics(SM_CXSCREEN)))
    sh = max(1, int(_user32.GetSystemMetrics(SM_CYSCREEN)))
    if use_foreground:
        hwnd = _user32.GetForegroundWindow()
        if hwnd:
            rect = wintypes.RECT()
            if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w >= 320 and h >= 240:
                    return int(rect.left), int(rect.top), int(w), int(h)
    return 0, 0, sw, sh


def send_game_key(vk: int, hold_sec: float = 0.045) -> None:
    """Inject a key press + release with hardware scan code + extended flag for DirectX games."""
    scan = _user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    base_flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0

    down = INPUT(type=INPUT_KEYBOARD)
    down.union.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=base_flags, time=0, dwExtraInfo=0)

    up = INPUT(type=INPUT_KEYBOARD)
    up.union.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=base_flags | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)

    _user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    if hold_sec > 0:
        time.sleep(hold_sec)
    _user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def move_game_cursor(norm_x: float, norm_y: float, use_foreground_rect: bool = True) -> None:
    """Move Windows mouse cursor smoothly across target window/screen."""
    nx = float(np.clip(norm_x, 0.0, 1.0))
    ny = float(np.clip(norm_y, 0.0, 1.0))
    left, top, w, h = get_target_rect(use_foreground_rect)
    px = int(round(left + nx * (w - 1)))
    py = int(round(top + ny * (h - 1)))

    sw = max(1, int(_user32.GetSystemMetrics(SM_CXSCREEN)))
    sh = max(1, int(_user32.GetSystemMetrics(SM_CYSCREEN)))
    abs_x = int(np.clip((px * 65535) / max(1, sw - 1), 0, 65535))
    abs_y = int(np.clip((py * 65535) / max(1, sh - 1), 0, 65535))

    _user32.SetCursorPos(px, py)
    ev = INPUT(type=INPUT_MOUSE)
    ev.union.mi = MOUSEINPUT(
        dx=abs_x,
        dy=abs_y,
        mouseData=0,
        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
        time=0,
        dwExtraInfo=0,
    )
    _user32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(INPUT))


def click_game_cursor(hold_sec: float = 0.045) -> None:
    """Inject a real Left Mouse Click at the current cursor position."""
    down = INPUT(type=INPUT_MOUSE)
    down.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=0)
    up = INPUT(type=INPUT_MOUSE)
    up.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=0)
    _user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    if hold_sec > 0:
        time.sleep(hold_sec)
    _user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def _play_chime_async(kind: str) -> None:
    if winsound is None:
        return
    tones = {
        "ARROW": [(780, 45)],
        "ENTER": [(980, 55), (1320, 75)],
        "CLICK": [(1040, 50), (1400, 65)],
        "BACK": [(540, 65), (410, 80)],
        "PAUSE": [(660, 60), (440, 90)],
        "RESUME": [(520, 60), (880, 90)],
    }.get(kind)
    if not tones:
        return

    def _run():
        for freq, dur in tones:
            try:
                winsound.Beep(freq, dur)
            except Exception:
                break

    threading.Thread(target=_run, daemon=True).start()


# -----------------------------------------------------------------------------
# Gesture + Xbox Hand Cursor State Machine
# -----------------------------------------------------------------------------

@dataclass
class GestureFeedback:
    paused: bool = False
    mode: str = "arrows"               # "arrows" | "cursor" | "trackpad"
    active_hold_label: str = ""
    active_hold_progress: float = 0.0  # 0..1
    last_action: str = ""
    last_action_time: float = 0.0
    blocked_by_focus: bool = False
    cursor_active: bool = False
    cursor_x: float = 0.5              # 0..1 screen coords
    cursor_y: float = 0.5              # 0..1 screen coords
    cursor_zone: str = ""              # "LEFT" | "RIGHT" | "UP" | "DOWN" | "SELECT" | "BACK" | ""
    dwell_progress: float = 0.0        # 0..1 circular ring progress (direction or select)
    anchor_x: float = 0.5              # Trackpad step anchor X (for preview overlay)
    anchor_y: float = 0.5              # Trackpad step anchor Y (for preview overlay)


class BodyMenuNavigator:
    """Evaluates 3D Kinect v1 joints each frame for Arrows, Hand Aim, OR 1:1 Air Trackpad."""

    # Minimum hold times (seconds)
    ARROW_HOLD_SEC = 0.50
    ARROW_REPEAT_SEC = 0.50
    TPOSE_BACK_HOLD_SEC = 0.55
    PAUSE_TOGGLE_HOLD_SEC = 0.80
    CURSOR_DWELL_CLICK_SEC = 0.85

    # 1:1 Air Trackpad tuning (normalized hand-box travel per arrow step + edge auto-scroll)
    TRACKPAD_STEP_X = 0.145            # ~8-9 cm hand travel -> 1 Left/Right arrow
    TRACKPAD_STEP_Y = 0.155            # ~7-8 cm hand travel -> 1 Up/Down arrow
    TRACKPAD_MIN_STEP_INTERVAL = 0.13  # Max ~7.5 steps/sec, prevents double-bounce
    TRACKPAD_DWELL_GRACE_SEC = 0.24    # Brief pause after stepping before gold click ring fills
    TRACKPAD_STEP_FLASH_SEC = 0.22     # Arrow icon flash duration on floating cursor
    TRACKPAD_EDGE_MARGIN = 0.13        # Outer 13% edge strip auto-scrolls continuously
    TRACKPAD_EDGE_HOLD_SEC = 0.28      # Initial hold at screen edge before auto-scroll starts
    TRACKPAD_EDGE_REPEAT_SEC = 0.36    # Smooth auto-scroll repeat interval at screen edge

    # Auto Dance Mode & Anti-Accidental Unlock tuning
    RESUME_STILL_HOLD_SEC = 2.0        # Must hold BOTH hands high & STILL for 2.0s to exit Dance Mode
    AUTO_DANCE_FAST_SEC = 1.2          # Active dancing duration to auto-lock right after Enter
    AUTO_DANCE_NORMAL_SEC = 2.0        # Active dancing duration to auto-lock anytime

    def __init__(
        self,
        key_sender: Optional[Callable[[int], None]] = None,
        mouse_mover: Optional[Callable[[float, float, bool], None]] = None,
        mouse_clicker: Optional[Callable[[], None]] = None,
        focus_checker: Optional[Callable[[], bool]] = None,
        key_state_checker: Optional[Callable[[int], bool]] = None,
    ) -> None:
        self._send_key = key_sender or (lambda vk: threading.Thread(target=send_game_key, args=(vk,), daemon=True).start())
        self._move_mouse = mouse_mover or move_game_cursor
        self._click_mouse = mouse_clicker or (lambda: threading.Thread(target=click_game_cursor, daemon=True).start())
        self._is_focused = focus_checker or is_legacylab_foreground
        self._is_key_down = key_state_checker or is_key_down

        self.paused: bool = False
        self._last_feedback = GestureFeedback()
        self._last_t: Optional[float] = None

        # Keyboard state edges (F8 toggle, Esc/Backspace auto-resume, Enter song-start hint)
        self._prev_f8 = False
        self._prev_esc = False
        self._prev_back = False
        self._prev_enter = False
        self._last_injected_back_time: float = 0.0
        self._last_enter_time: float = -100.0

        # Auto Dance Mode motion tracking (smoothed m/s speeds)
        self._prev_hl: Optional[np.ndarray] = None
        self._prev_hr: Optional[np.ndarray] = None
        self._prev_hip: Optional[np.ndarray] = None
        self._smooth_l_speed: float = 0.0
        self._smooth_r_speed: float = 0.0
        self._smooth_hip_speed: float = 0.0
        self._dance_progress: float = 0.0

        # Clap detector state
        self._clap_armed: bool = False
        self._last_clap_time: float = 0.0

        # T-Pose Backspace leaky hold progress (0..1)
        self._tpose_progress: float = 0.0
        self._tpose_latched: bool = False
        self._last_back_time: float = 0.0

        # Both-hands-up Dance Mode toggle leaky hold progress (0..1)
        self._both_up_progress: float = 0.0
        self._both_up_latched: bool = False
        self._last_toggle_time: float = 0.0

        # Directional arrow leaky hold + repeat state
        self._dir_name: str = ""
        self._dir_progress: float = 0.0
        self._dir_last_fire: float = 0.0
        self._dir_fired_initial: bool = False

        # Xbox Hand Cursor & 1:1 Air Trackpad state
        self._cursor_x: float = 0.5
        self._cursor_y: float = 0.5
        self._cursor_initialized: bool = False
        self._dwell_anchor_x: float = 0.5
        self._dwell_anchor_y: float = 0.5
        self._dwell_progress: float = 0.0
        self._dwell_latched: bool = False
        self._last_click_time: float = 0.0
        self._tp_anchor_x: float = 0.5
        self._tp_anchor_y: float = 0.5
        self._tp_last_step_time: float = 0.0
        self._tp_flash_dir: str = ""
        self._tp_flash_until: float = 0.0
        self._tp_edge_dir: str = ""
        self._tp_edge_progress: float = 0.0
        self._tp_edge_fired: bool = False
        self._tp_edge_last_fire: float = 0.0

    def close(self) -> None:
        pass

    def reset(self) -> None:
        self._clap_armed = False
        self._tpose_progress = 0.0
        self._tpose_latched = False
        self._both_up_progress = 0.0
        self._both_up_latched = False
        self._dir_name = ""
        self._dir_progress = 0.0
        self._dir_fired_initial = False
        self._cursor_initialized = False
        self._dwell_progress = 0.0
        self._dwell_latched = False
        self._tp_flash_dir = ""
        self._tp_flash_until = 0.0
        self._tp_edge_dir = ""
        self._tp_edge_progress = 0.0
        self._tp_edge_fired = False
        self._dance_progress = 0.0
        self._prev_hl = None
        self._prev_hr = None
        self._prev_hip = None
        self._smooth_l_speed = 0.0
        self._smooth_r_speed = 0.0
        self._smooth_hip_speed = 0.0

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.reset()
        self._last_feedback.paused = paused

    def _poll_physical_keys(self, fb: GestureFeedback, t: float, audio_feedback: bool) -> None:
        f8 = self._is_key_down(VK_F8)
        esc = self._is_key_down(VK_ESCAPE)
        back = self._is_key_down(VK_BACK)
        enter = self._is_key_down(VK_RETURN)

        if enter and not self._prev_enter:
            self._last_enter_time = t

        if f8 and not self._prev_f8:
            self.paused = not self.paused
            self.reset()
            fb.paused = self.paused
            fb.last_action = "DANCE MODE (F8)" if self.paused else "MENU RESUMED (F8)"
            fb.last_action_time = t
            if audio_feedback:
                _play_chime_async("PAUSE" if self.paused else "RESUME")

        if self.paused and (t - self._last_injected_back_time) > 0.35:
            if (esc and not self._prev_esc) or (back and not self._prev_back):
                self.paused = False
                self.reset()
                fb.paused = False
                fb.last_action = "MENU RESUMED (KEYBOARD)"
                fb.last_action_time = t
                if audio_feedback:
                    _play_chime_async("RESUME")

        self._prev_f8 = f8
        self._prev_esc = esc
        self._prev_back = back
        self._prev_enter = enter

    def update(
        self,
        joints_3d: Optional[np.ndarray],
        enabled: bool,
        mode: str = "arrows",
        only_when_focused: bool = True,
        audio_feedback: bool = True,
        auto_dance_mode: bool = True,
        now: Optional[float] = None,
    ) -> GestureFeedback:
        t = time.monotonic() if now is None else now
        dt = 0.033 if self._last_t is None else float(np.clip(t - self._last_t, 0.005, 0.20))
        self._last_t = t

        if mode == "smart_cursor":
            mode = "trackpad"
        mode = mode if mode in ("arrows", "cursor", "trackpad") else "arrows"
        fb = GestureFeedback(
            paused=self.paused,
            mode=mode,
            last_action=self._last_feedback.last_action,
            last_action_time=self._last_feedback.last_action_time,
            cursor_x=self._cursor_x,
            cursor_y=self._cursor_y,
        )

        if not enabled:
            self.reset()
            self._last_feedback = fb
            return fb

        self._poll_physical_keys(fb, t, audio_feedback)

        if joints_3d is None:
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 1.6)
            self._tpose_progress = max(0.0, self._tpose_progress - dt * 2.0)
            self._dir_progress = max(0.0, self._dir_progress - dt * 2.5)
            self._dwell_progress = max(0.0, self._dwell_progress - dt * 2.5)
            self._last_feedback = fb
            return fb

        core_req = (J_SHOULDER_LEFT, J_SHOULDER_RIGHT, J_HEAD, J_SPINE)
        if any(joints_3d[i, 3] < 0.20 for i in core_req):
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 1.6)
            self._tpose_progress = max(0.0, self._tpose_progress - dt * 2.0)
            self._last_feedback = fb
            return fb

        hip_c = joints_3d[J_HIP_CENTER, :3]
        sh_l = joints_3d[J_SHOULDER_LEFT, :3]
        sh_r = joints_3d[J_SHOULDER_RIGHT, :3]
        sh_c = joints_3d[J_SHOULDER_CENTER, :3]
        el_l = joints_3d[J_ELBOW_LEFT, :3]
        el_r = joints_3d[J_ELBOW_RIGHT, :3]
        spine = joints_3d[J_SPINE, :3]
        head = joints_3d[J_HEAD, :3]
        hl = 0.5 * (joints_3d[J_WRIST_LEFT, :3] + joints_3d[J_HAND_LEFT, :3])
        hr = 0.5 * (joints_3d[J_WRIST_RIGHT, :3] + joints_3d[J_HAND_RIGHT, :3])

        sh_w = float(max(0.24, np.linalg.norm(sh_r[:2] - sh_l[:2])))

        # Update smoothed limb & hip speeds (m/s) for Auto Dance Mode & Still-Hold Unlock
        if self._prev_hl is not None and self._prev_hr is not None and self._prev_hip is not None:
            l_spd = float(np.linalg.norm(hl - self._prev_hl)) / dt
            r_spd = float(np.linalg.norm(hr - self._prev_hr)) / dt
            h_spd = float(np.linalg.norm(hip_c - self._prev_hip)) / dt
            self._smooth_l_speed = 0.60 * self._smooth_l_speed + 0.40 * min(l_spd, 6.0)
            self._smooth_r_speed = 0.60 * self._smooth_r_speed + 0.40 * min(r_spd, 6.0)
            self._smooth_hip_speed = 0.65 * self._smooth_hip_speed + 0.35 * min(h_spd, 4.0)
        self._prev_hl = hl.copy()
        self._prev_hr = hr.copy()
        self._prev_hip = hip_c.copy()

        # ------------------------------------------------------------------
        # 1. Dance Mode Pause / Safe Still-Hold Resume
        #    - Entering Dance Mode: Both hands up (0.80 s) OR Auto-Detect dancing OR F8
        #    - Exiting Dance Mode:  Both hands HIGH above head & COMPLETELY STILL (2.0 s)
        #                           OR F8 / Esc / Backspace — NEVER accidentally triggered mid-song!
        # ------------------------------------------------------------------
        r_raised_for_toggle = (hr[1] >= head[1] - 0.08) or (el_r[1] >= sh_r[1] + 0.04 and hr[1] >= sh_c[1] + 0.14)
        l_raised_for_toggle = (hl[1] >= head[1] - 0.08) or (el_l[1] >= sh_l[1] + 0.04 and hl[1] >= sh_c[1] + 0.14)
        both_high_still = (
            hr[1] >= head[1] + 0.02
            and hl[1] >= head[1] + 0.02
            and self._smooth_l_speed < 0.22
            and self._smooth_r_speed < 0.22
            and self._smooth_hip_speed < 0.16
        )
        both_hands_down = (hr[1] < sh_c[1] + 0.02) and (hl[1] < sh_c[1] + 0.02)

        if both_hands_down:
            self._both_up_latched = False

        if self.paused:
            # In Dance Mode: ONLY unlock if BOTH hands are held high AND dead-still for 2.0s!
            if both_high_still and not self._both_up_latched and (t - self._last_toggle_time) >= 1.5:
                self._both_up_progress = min(1.0, self._both_up_progress + dt / self.RESUME_STILL_HOLD_SEC)
                if self._both_up_progress >= 0.15:
                    fb.active_hold_label = "HOLD STILL TO RESUME MENU..."
                    fb.active_hold_progress = self._both_up_progress
                if self._both_up_progress >= 1.0:
                    self.paused = False
                    self._both_up_latched = True
                    self._both_up_progress = 0.0
                    self._dance_progress = 0.0
                    self._last_toggle_time = t
                    fb.paused = False
                    fb.active_hold_label = ""
                    fb.active_hold_progress = 0.0
                    fb.last_action = "MENU CONTROL ACTIVE"
                    fb.last_action_time = t
                    if audio_feedback:
                        _play_chime_async("RESUME")
            else:
                # Moving/dancing resets the unlock bar quickly so dance moves never unlock!
                self._both_up_progress = max(0.0, self._both_up_progress - dt * 3.0)
                if self._both_up_progress > 0.15:
                    fb.active_hold_label = "HOLD STILL TO RESUME MENU..."
                    fb.active_hold_progress = self._both_up_progress
            self._last_feedback = fb
            return fb

        if r_raised_for_toggle and l_raised_for_toggle:
            self._dir_name = ""
            self._dir_progress = 0.0
            self._dir_fired_initial = False
            self._tpose_progress = 0.0
            self._dwell_progress = 0.0
            self._dance_progress = 0.0
            if not self._both_up_latched and (t - self._last_toggle_time) >= 1.2:
                self._both_up_progress = min(1.0, self._both_up_progress + dt / self.PAUSE_TOGGLE_HOLD_SEC)
                fb.active_hold_label = "PAUSING (DANCE MODE)..."
                fb.active_hold_progress = self._both_up_progress
                if self._both_up_progress >= 1.0:
                    self.paused = True
                    self._both_up_latched = True
                    self._both_up_progress = 0.0
                    self._last_toggle_time = t
                    fb.paused = True
                    fb.active_hold_label = ""
                    fb.active_hold_progress = 0.0
                    fb.last_action = "DANCE MODE (MENU PAUSED)"
                    fb.last_action_time = t
                    if audio_feedback:
                        _play_chime_async("PAUSE")
            self._last_feedback = fb
            return fb
        else:
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 2.0)

        # ------------------------------------------------------------------
        # 1B. Automatic Dance Mode Detection when user starts dancing in a song!
        #     Triggers on multi-limb rhythmic dancing (both arms active OR body+arms),
        #     never on normal single-hand menu cursor movement.
        # ------------------------------------------------------------------
        if auto_dance_mode and (t - self._last_toggle_time) >= 1.5:
            both_arms_active = (self._smooth_l_speed >= 0.34) and (self._smooth_r_speed >= 0.34)
            left_lifted_dancing = (hl[1] > hip_c[1] + 0.10) and (self._smooth_l_speed >= 0.44) and (self._smooth_r_speed >= 0.28)
            full_body_groove = (self._smooth_hip_speed >= 0.22) and ((self._smooth_l_speed + self._smooth_r_speed) >= 0.55)
            is_dancing = both_arms_active or left_lifted_dancing or full_body_groove
            if is_dancing:
                recently_started_song = (t - self._last_enter_time) <= 25.0
                target_sec = self.AUTO_DANCE_FAST_SEC if recently_started_song else self.AUTO_DANCE_NORMAL_SEC
                self._dance_progress = min(1.0, self._dance_progress + dt / target_sec)
                if self._dance_progress >= 1.0:
                    self.paused = True
                    self.reset()
                    self._both_up_latched = True
                    self._last_toggle_time = t
                    fb.paused = True
                    fb.cursor_active = False
                    fb.active_hold_label = ""
                    fb.active_hold_progress = 0.0
                    fb.last_action = "DANCE MODE (AUTO)"
                    fb.last_action_time = t
                    if audio_feedback:
                        _play_chime_async("PAUSE")
                    self._last_feedback = fb
                    return fb
            else:
                self._dance_progress = max(0.0, self._dance_progress - dt * 0.90)

        # ------------------------------------------------------------------
        # 2. T-Pose (BOTH arms stretched out to sides, hold 0.55 s) -> BACKSPACE
        #    Hands are maximally far apart (~1.2m), so it can NEVER collide with Clap!
        # ------------------------------------------------------------------
        r_out = (
            (hr[0] - sh_r[0]) >= max(0.25, 0.74 * sh_w)
            and abs(hr[1] - sh_r[1]) <= 0.28
        )
        l_out = (
            (sh_l[0] - hl[0]) >= max(0.25, 0.74 * sh_w)
            and abs(hl[1] - sh_l[1]) <= 0.28
        )

        if not r_out and not l_out:
            self._tpose_latched = False

        if r_out and l_out:
            self._dir_name = ""
            self._dir_progress = 0.0
            self._dir_fired_initial = False
            self._dwell_progress = 0.0
            if not self._tpose_latched and (t - self._last_back_time) >= 1.0:
                self._tpose_progress = min(1.0, self._tpose_progress + dt / self.TPOSE_BACK_HOLD_SEC)
                fb.active_hold_label = "T-POSE -> BACKSPACE"
                fb.active_hold_progress = self._tpose_progress
                if mode in ("cursor", "trackpad"):
                    fb.cursor_active = True
                    fb.cursor_zone = "BACK"
                    fb.dwell_progress = self._tpose_progress
                if self._tpose_progress >= 1.0:
                    self._tpose_latched = True
                    self._tpose_progress = 0.0
                    self._last_back_time = t
                    self._last_injected_back_time = t
                    fb.active_hold_label = ""
                    fb.active_hold_progress = 0.0
                    fb.dwell_progress = 0.0
                    self._fire_key_action("BACK", fb, t, only_when_focused, audio_feedback, chime="BACK")
            self._last_feedback = fb
            return fb
        else:
            self._tpose_progress = max(0.0, self._tpose_progress - dt * 2.2)

        # ------------------------------------------------------------------
        # 3. Clap in front of chest -> Instant ENTER (works in both modes!)
        # ------------------------------------------------------------------
        hand_dist_2d = float(np.linalg.norm(hr[:2] - hl[:2]))
        hand_dist_3d = float(np.linalg.norm(hr - hl))
        hands_chest_band = (
            (spine[1] - 0.16) <= hl[1] <= (head[1] + 0.04)
            and (spine[1] - 0.16) <= hr[1] <= (head[1] + 0.04)
        )

        if hand_dist_2d >= max(0.25, 0.75 * sh_w):
            self._clap_armed = True

        clap_now = (
            self._clap_armed
            and hands_chest_band
            and hand_dist_2d <= max(0.13, 0.36 * sh_w)
            and hand_dist_3d <= max(0.22, 0.65 * sh_w)
            and (t - self._last_clap_time) >= 0.70
        )
        if clap_now:
            self._clap_armed = False
            self._last_clap_time = t
            self._dir_name = ""
            self._dir_progress = 0.0
            self._dwell_progress = 0.0
            self._fire_key_action("ENTER", fb, t, only_when_focused, audio_feedback, chime="ENTER")
            self._last_feedback = fb
            return fb

        # ------------------------------------------------------------------
        # 4A. XBOX-STYLE HAND CURSOR MODES:
        #     - "cursor"   (Hand Aim: directional halo + center dwell Enter)
        #     - "trackpad" (1:1 Air Trackpad: hand-drag steps 1:1 + dwell Enter anywhere!)
        # ------------------------------------------------------------------
        if mode in ("cursor", "trackpad"):
            # Engage virtual cursor whenever Right Hand is lifted above hip/waist
            # (Step 1 already returns early when BOTH hands are raised for Dance Mode pause)
            hand_engaged = hr[1] > (hip_c[1] + 0.08)
            if hand_engaged:
                box_w = max(0.50, 1.55 * sh_w)
                box_h = max(0.40, 1.25 * sh_w)
                center_x = sh_r[0] + 0.02
                center_y = sh_r[1] - 0.04

                raw_nx = float(np.clip((hr[0] - (center_x - box_w * 0.5)) / box_w, 0.0, 1.0))
                raw_ny = float(np.clip(((center_y + box_h * 0.5) - hr[1]) / box_h, 0.0, 1.0))

                if not self._cursor_initialized:
                    self._cursor_x = raw_nx
                    self._cursor_y = raw_ny
                    self._dwell_anchor_x = raw_nx
                    self._dwell_anchor_y = raw_ny
                    self._tp_anchor_x = raw_nx
                    self._tp_anchor_y = raw_ny
                    self._tp_last_step_time = t - self.TRACKPAD_MIN_STEP_INTERVAL
                    self._cursor_initialized = True
                    self._dwell_latched = False
                else:
                    delta = math.hypot(raw_nx - self._cursor_x, raw_ny - self._cursor_y)
                    alpha = 0.16 if delta < 0.01 else (0.38 if delta < 0.04 else 0.62)
                    self._cursor_x += alpha * (raw_nx - self._cursor_x)
                    self._cursor_y += alpha * (raw_ny - self._cursor_y)

                fb.cursor_active = True
                fb.cursor_x = self._cursor_x
                fb.cursor_y = self._cursor_y
                fb.anchor_x = self._tp_anchor_x
                fb.anchor_y = self._tp_anchor_y

                if mode == "trackpad":
                    # Check if cursor is resting in one of the 4 screen-edge auto-scroll strips
                    m = self.TRACKPAD_EDGE_MARGIN
                    edge_depths = {
                        "LEFT": max(0.0, m - self._cursor_x),
                        "RIGHT": max(0.0, self._cursor_x - (1.0 - m)),
                        "UP": max(0.0, m - self._cursor_y),
                        "DOWN": max(0.0, self._cursor_y - (1.0 - m)),
                    }
                    best_edge, best_depth = max(edge_depths.items(), key=lambda kv: kv[1])

                    if best_depth > 0.0:
                        # Auto-scroll continuously while held at the screen edge!
                        # Keep trackpad anchor synced so pulling back off the edge never fires a reverse step
                        self._tp_anchor_x = self._cursor_x
                        self._tp_anchor_y = self._cursor_y
                        self._dwell_anchor_x = self._cursor_x
                        self._dwell_anchor_y = self._cursor_y
                        self._dwell_progress = 0.0
                        self._dwell_latched = False
                        fb.anchor_x = self._tp_anchor_x
                        fb.anchor_y = self._tp_anchor_y
                        fb.cursor_zone = best_edge

                        if best_edge != self._tp_edge_dir:
                            self._tp_edge_dir = best_edge
                            self._tp_edge_progress = 0.0
                            self._tp_edge_fired = False

                        if not self._tp_edge_fired:
                            self._tp_edge_progress = min(1.0, self._tp_edge_progress + dt / self.TRACKPAD_EDGE_HOLD_SEC)
                            fb.dwell_progress = self._tp_edge_progress
                            fb.active_hold_label = f"EDGE SCROLL {best_edge}"
                            fb.active_hold_progress = self._tp_edge_progress
                            if self._tp_edge_progress >= 1.0:
                                self._tp_edge_fired = True
                                self._tp_edge_last_fire = t
                                self._tp_last_step_time = t
                                self._fire_key_action(best_edge, fb, t, only_when_focused, audio_feedback, chime="ARROW")
                        else:
                            rep_prog = float(np.clip((t - self._tp_edge_last_fire) / self.TRACKPAD_EDGE_REPEAT_SEC, 0.0, 1.0))
                            fb.dwell_progress = rep_prog
                            fb.active_hold_label = f"EDGE SCROLL {best_edge}"
                            fb.active_hold_progress = 1.0
                            if (t - self._tp_edge_last_fire) >= self.TRACKPAD_EDGE_REPEAT_SEC:
                                self._tp_edge_last_fire = t
                                self._tp_last_step_time = t
                                self._fire_key_action(best_edge, fb, t, only_when_focused, audio_feedback, chime="ARROW")
                    else:
                        self._tp_edge_dir = ""
                        self._tp_edge_progress = 0.0
                        self._tp_edge_fired = False

                        dx_tp = self._cursor_x - self._tp_anchor_x
                        dy_tp = self._cursor_y - self._tp_anchor_y
                        prog_x = abs(dx_tp) / self.TRACKPAD_STEP_X
                        prog_y = abs(dy_tp) / self.TRACKPAD_STEP_Y

                        stepped = False
                        if max(prog_x, prog_y) >= 1.0 and (t - self._tp_last_step_time) >= self.TRACKPAD_MIN_STEP_INTERVAL:
                            if prog_x >= prog_y:
                                step_dir = "RIGHT" if dx_tp > 0 else "LEFT"
                            else:
                                step_dir = "DOWN" if dy_tp > 0 else "UP"

                            # Snap both axes of the trackpad anchor to prevent diagonal drift
                            self._tp_anchor_x = self._cursor_x
                            self._tp_anchor_y = self._cursor_y
                            self._tp_last_step_time = t
                            self._tp_flash_dir = step_dir
                            self._tp_flash_until = t + self.TRACKPAD_STEP_FLASH_SEC

                            # Stepping to a new tile re-arms hover-dwell Enter
                            self._dwell_anchor_x = self._cursor_x
                            self._dwell_anchor_y = self._cursor_y
                            self._dwell_progress = 0.0
                            self._dwell_latched = False
                            fb.anchor_x = self._tp_anchor_x
                            fb.anchor_y = self._tp_anchor_y

                            self._fire_key_action(step_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
                            stepped = True

                        if stepped or t < self._tp_flash_until:
                            fb.cursor_zone = self._tp_flash_dir
                            fb.dwell_progress = 0.0
                        else:
                            # Not stepping right now: if hand is moving toward a step, stay in Hand mode;
                            # if hand is held steady anywhere (past brief post-step grace), dwell-click ENTER!
                            drift = math.hypot(self._cursor_x - self._dwell_anchor_x, self._cursor_y - self._dwell_anchor_y)
                            in_grace = (t - self._tp_last_step_time) < self.TRACKPAD_DWELL_GRACE_SEC
                            if drift > 0.045 or in_grace:
                                if drift > 0.045:
                                    self._dwell_anchor_x = self._cursor_x
                                    self._dwell_anchor_y = self._cursor_y
                                    self._dwell_latched = False
                                self._dwell_progress = 0.0
                                fb.cursor_zone = ""
                                fb.dwell_progress = 0.0
                            elif not self._dwell_latched and (t - self._last_click_time) >= 0.90:
                                self._dwell_progress = min(1.0, self._dwell_progress + dt / self.CURSOR_DWELL_CLICK_SEC)
                                fb.cursor_zone = "SELECT"
                                fb.dwell_progress = self._dwell_progress
                                if self._dwell_progress >= 0.12:
                                    fb.active_hold_label = "HOLD STILL -> ENTER"
                                    fb.active_hold_progress = self._dwell_progress
                                if self._dwell_progress >= 1.0:
                                    self._dwell_latched = True
                                    self._dwell_progress = 0.0
                                    self._last_click_time = t
                                    fb.dwell_progress = 0.0
                                    fb.active_hold_label = ""
                                    fb.active_hold_progress = 0.0
                                    self._fire_key_action("ENTER", fb, t, only_when_focused, audio_feedback, chime="CLICK")
                            else:
                                fb.cursor_zone = ""
                                fb.dwell_progress = 0.0
                else:
                    # Classic Hand Aim: Outer directional halo (0.50s) + Center dwell Enter
                    dx = self._cursor_x - 0.5
                    dy = self._cursor_y - 0.5
                    dist_center = math.hypot(dx, dy)

                    if dist_center >= 0.24:
                        self._dwell_progress = 0.0
                        self._dwell_latched = False  # Moving re-arms center Enter select!
                        if abs(dx) >= abs(dy):
                            aim_dir = "RIGHT" if dx > 0 else "LEFT"
                        else:
                            aim_dir = "DOWN" if dy > 0 else "UP"

                        fb.cursor_zone = aim_dir
                        if aim_dir != self._dir_name:
                            self._dir_name = aim_dir
                            self._dir_progress = 0.0
                            self._dir_fired_initial = False

                        if not self._dir_fired_initial:
                            self._dir_progress = min(1.0, self._dir_progress + dt / self.ARROW_HOLD_SEC)
                            fb.dwell_progress = self._dir_progress
                            fb.active_hold_label = ACTION_KEYS[aim_dir][1]
                            fb.active_hold_progress = self._dir_progress
                            if self._dir_progress >= 1.0:
                                self._dir_fired_initial = True
                                self._dir_last_fire = t
                                self._fire_key_action(aim_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
                        else:
                            rep_prog = float(np.clip((t - self._dir_last_fire) / self.ARROW_REPEAT_SEC, 0.0, 1.0))
                            fb.dwell_progress = rep_prog
                            fb.active_hold_label = ACTION_KEYS[aim_dir][1]
                            fb.active_hold_progress = 1.0
                            if (t - self._dir_last_fire) >= self.ARROW_REPEAT_SEC:
                                self._dir_last_fire = t
                                self._fire_key_action(aim_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
                    else:
                        self._dir_name = ""
                        self._dir_progress = 0.0
                        self._dir_fired_initial = False
                        fb.cursor_zone = "SELECT"

                        drift = math.hypot(self._cursor_x - self._dwell_anchor_x, self._cursor_y - self._dwell_anchor_y)
                        if drift > 0.06:
                            self._dwell_anchor_x = self._cursor_x
                            self._dwell_anchor_y = self._cursor_y
                            self._dwell_progress = 0.0
                        elif not self._dwell_latched and (t - self._last_click_time) >= 0.90:
                            self._dwell_progress = min(1.0, self._dwell_progress + dt / self.CURSOR_DWELL_CLICK_SEC)
                            fb.dwell_progress = self._dwell_progress
                            if self._dwell_progress >= 0.12:
                                fb.active_hold_label = "HOLD CENTER -> ENTER"
                                fb.active_hold_progress = self._dwell_progress
                            if self._dwell_progress >= 1.0:
                                self._dwell_latched = True
                                self._dwell_progress = 0.0
                                self._last_click_time = t
                                fb.dwell_progress = 0.0
                                fb.active_hold_label = ""
                                fb.active_hold_progress = 0.0
                                self._fire_key_action("ENTER", fb, t, only_when_focused, audio_feedback, chime="CLICK")
            else:
                self._cursor_initialized = False
                self._dir_name = ""
                self._dir_progress = 0.0
                self._dir_fired_initial = False
                self._dwell_progress = 0.0
                self._dwell_latched = False
                self._tp_flash_dir = ""
                self._tp_flash_until = 0.0
                self._tp_edge_dir = ""
                self._tp_edge_progress = 0.0
                self._tp_edge_fired = False

            self._last_feedback = fb
            return fb

        # ------------------------------------------------------------------
        # 4B. ARROW GESTURES MODE (0.50 s minimum hold for every directional pose!)
        # ------------------------------------------------------------------
        r_high_single = (hr[1] >= head[1] - 0.02) and (hl[1] < sh_c[1] + 0.02)
        l_high_single = (hl[1] >= head[1] - 0.02) and (hr[1] < sh_c[1] + 0.02)

        detected_dir = ""
        if r_high_single and not l_out:
            detected_dir = "UP"
        elif l_high_single and not r_out:
            detected_dir = "DOWN"
        elif r_out and not l_out and not l_raised_for_toggle:
            detected_dir = "RIGHT"
        elif l_out and not r_out and not r_raised_for_toggle:
            detected_dir = "LEFT"

        if detected_dir:
            if detected_dir != self._dir_name:
                self._dir_name = detected_dir
                self._dir_progress = 0.0
                self._dir_fired_initial = False
            if not self._dir_fired_initial:
                self._dir_progress = min(1.0, self._dir_progress + dt / self.ARROW_HOLD_SEC)
                fb.active_hold_label = ACTION_KEYS[detected_dir][1]
                fb.active_hold_progress = self._dir_progress
                if self._dir_progress >= 1.0:
                    self._dir_fired_initial = True
                    self._dir_last_fire = t
                    self._fire_key_action(detected_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
            else:
                fb.active_hold_label = ACTION_KEYS[detected_dir][1]
                fb.active_hold_progress = 1.0
                if (t - self._dir_last_fire) >= self.ARROW_REPEAT_SEC:
                    self._dir_last_fire = t
                    self._fire_key_action(detected_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
        else:
            self._dir_progress = max(0.0, self._dir_progress - dt * 3.0)
            if self._dir_progress <= 0.01:
                self._dir_name = ""
                self._dir_fired_initial = False

        self._last_feedback = fb
        return fb

    def _fire_key_action(
        self,
        action: str,
        fb: GestureFeedback,
        t: float,
        only_when_focused: bool,
        audio_feedback: bool,
        chime: str,
    ) -> None:
        vk, label = ACTION_KEYS[action]
        if only_when_focused and not self._is_focused():
            fb.blocked_by_focus = True
            fb.last_action = f"{label} (focus game)"
            fb.last_action_time = t
            return

        self._send_key(vk)
        if action == "ENTER":
            self._last_enter_time = t
        fb.last_action = label
        fb.last_action_time = t
        if audio_feedback:
            _play_chime_async(chime)

    def _fire_click(
        self,
        fb: GestureFeedback,
        t: float,
        only_when_focused: bool,
        audio_feedback: bool,
        label: str = "CLICK",
    ) -> None:
        if only_when_focused and not self._is_focused():
            fb.blocked_by_focus = True
            fb.last_action = f"{label} (focus game)"
            fb.last_action_time = t
            return

        self._click_mouse()
        fb.last_action = label
        fb.last_action_time = t
        if audio_feedback:
            _play_chime_async("CLICK")
