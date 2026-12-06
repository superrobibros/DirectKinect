"""Hands-free body gesture navigation for Legacy Lab / Just Dance menus.

Gestures (evaluated in true Kinect v1 3D coordinates where +X = dancer's right, +Y = up):
- Clap hands together in front of chest            -> Enter
- Cross arms in an "X" over chest (hold 0.3s)      -> Backspace
- Extend RIGHT arm straight out right              -> Right Arrow (hold to repeat)
- Extend LEFT arm straight out left                -> Left Arrow  (hold to repeat)
- Raise RIGHT arm up (left hand down)              -> Up Arrow    (hold to repeat)
- Raise LEFT arm up (right hand down)              -> Down Arrow  (hold to repeat)
- Raise BOTH hands to head/above (hold 0.75s)      -> Pause / Resume Menu Control (Dance Mode)
- Physical keyboard Escape/Backspace in Dance Mode -> Automatically resumes Menu Control
- Physical keyboard F8                             -> Manual Pause / Resume toggle
"""

from __future__ import annotations

import ctypes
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

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MAPVK_VK_TO_VSC = 0

EXTENDED_VKS = {VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN}

ACTION_KEYS = {
    "LEFT": (VK_LEFT, "← LEFT"),
    "RIGHT": (VK_RIGHT, "RIGHT →"),
    "UP": (VK_UP, "↑ UP"),
    "DOWN": (VK_DOWN, "↓ DOWN"),
    "ENTER": (VK_RETURN, "CLAP · ENTER"),
    "BACK": (VK_BACK, "X-CROSS · BACK"),
}


# -----------------------------------------------------------------------------
# Win32 SendInput + Foreground Process Check + Physical Key Polling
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

_user32.GetForegroundWindow.restype = wintypes.HWND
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


def _play_chime_async(kind: str) -> None:
    if winsound is None:
        return
    tones = {
        "ARROW": [(780, 45)],
        "ENTER": [(980, 55), (1320, 75)],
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
# Gesture State Machine
# -----------------------------------------------------------------------------

@dataclass
class GestureFeedback:
    paused: bool = False
    active_hold_label: str = ""
    active_hold_progress: float = 0.0  # 0..1
    last_action: str = ""
    last_action_time: float = 0.0
    blocked_by_focus: bool = False


class BodyMenuNavigator:
    """Evaluates 3D Kinect v1 joints each frame and triggers menu key events."""

    def __init__(
        self,
        key_sender: Optional[Callable[[int], None]] = None,
        focus_checker: Optional[Callable[[], bool]] = None,
        key_state_checker: Optional[Callable[[int], bool]] = None,
    ) -> None:
        self._send_key = key_sender or (lambda vk: threading.Thread(target=send_game_key, args=(vk,), daemon=True).start())
        self._is_focused = focus_checker or is_legacylab_foreground
        self._is_key_down = key_state_checker or is_key_down

        self.paused: bool = False
        self._last_feedback = GestureFeedback()
        self._last_t: Optional[float] = None

        # Keyboard state edges (for F8 toggle & Escape/Backspace auto-resume from Dance Mode)
        self._prev_f8 = False
        self._prev_esc = False
        self._prev_back = False
        self._last_injected_back_time: float = 0.0

        # Clap detector state
        self._clap_armed: bool = False
        self._last_clap_time: float = 0.0

        # Arms-crossed Backspace leaky hold progress (0..1)
        self._cross_progress: float = 0.0
        self._last_back_time: float = 0.0

        # Both-arms-up Dance Mode toggle leaky hold progress (0..1)
        self._both_up_progress: float = 0.0
        self._both_up_latched: bool = False
        self._last_toggle_time: float = 0.0

        # Directional hold + repeat state
        self._dir_name: str = ""
        self._dir_start: float = 0.0
        self._dir_last_fire: float = 0.0
        self._dir_fired_initial: bool = False

    def reset(self) -> None:
        self._clap_armed = False
        self._cross_progress = 0.0
        self._both_up_progress = 0.0
        self._both_up_latched = False
        self._dir_name = ""
        self._dir_fired_initial = False

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.reset()
        self._last_feedback.paused = paused

    def _poll_physical_keys(self, fb: GestureFeedback, t: float, audio_feedback: bool) -> None:
        f8 = self._is_key_down(VK_F8)
        esc = self._is_key_down(VK_ESCAPE)
        back = self._is_key_down(VK_BACK)

        # F8 always toggles Menu Mode <-> Dance Mode cleanly
        if f8 and not self._prev_f8:
            self.paused = not self.paused
            self.reset()
            fb.paused = self.paused
            fb.last_action = "MENU PAUSED (F8)" if self.paused else "MENU RESUMED (F8)"
            fb.last_action_time = t
            if audio_feedback:
                _play_chime_async("PAUSE" if self.paused else "RESUME")

        # If stuck/parked in Dance Mode and user manually quits a song via Escape or Backspace,
        # automatically wake Menu Navigation back up!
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

    def update(
        self,
        joints_3d: Optional[np.ndarray],
        enabled: bool,
        only_when_focused: bool = True,
        audio_feedback: bool = True,
        now: Optional[float] = None,
    ) -> GestureFeedback:
        t = time.monotonic() if now is None else now
        dt = 0.033 if self._last_t is None else float(np.clip(t - self._last_t, 0.005, 0.20))
        self._last_t = t

        fb = GestureFeedback(
            paused=self.paused,
            last_action=self._last_feedback.last_action,
            last_action_time=self._last_feedback.last_action_time,
        )

        if not enabled:
            self.reset()
            self._last_feedback = fb
            return fb

        # Always check physical keyboard hotkeys/auto-resume even if dancer stepped away from camera
        self._poll_physical_keys(fb, t, audio_feedback)

        if joints_3d is None:
            # Decay hold bars smoothly instead of hard-resetting on a 1-frame blip
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 1.6)
            self._cross_progress = max(0.0, self._cross_progress - dt * 2.5)
            self._dir_name = ""
            self._dir_fired_initial = False
            self._last_feedback = fb
            return fb

        # Require confident shoulders/spine/head (don't drop whole detector if one wrist clips top edge!)
        core_req = (J_SHOULDER_LEFT, J_SHOULDER_RIGHT, J_HEAD, J_SPINE)
        if any(joints_3d[i, 3] < 0.20 for i in core_req):
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 1.6)
            self._cross_progress = max(0.0, self._cross_progress - dt * 2.5)
            self._last_feedback = fb
            return fb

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

        # 1. Both hands raised to head/ear level OR higher (leaky 0.75s hold -> Pause / Resume Dance Mode)
        # Works both for full overhead Y-pose AND "hands up" beside head so laptop webcams never clip it!
        r_raised_for_toggle = (hr[1] >= head[1] - 0.08) or (el_r[1] >= sh_r[1] + 0.04 and hr[1] >= sh_c[1] + 0.14)
        l_raised_for_toggle = (hl[1] >= head[1] - 0.08) or (el_l[1] >= sh_l[1] + 0.04 and hl[1] >= sh_c[1] + 0.14)
        both_hands_down = (hr[1] < sh_c[1] + 0.02) and (hl[1] < sh_c[1] + 0.02)

        if both_hands_down:
            self._both_up_latched = False

        if r_raised_for_toggle and l_raised_for_toggle:
            self._dir_name = ""
            self._dir_fired_initial = False
            self._cross_progress = 0.0
            if not self._both_up_latched and (t - self._last_toggle_time) >= 1.2:
                self._both_up_progress = min(1.0, self._both_up_progress + dt / 0.75)
                fb.active_hold_label = "RESUMING MENU..." if self.paused else "PAUSING (DANCE MODE)..."
                fb.active_hold_progress = self._both_up_progress
                if self._both_up_progress >= 1.0:
                    self.paused = not self.paused
                    self._both_up_latched = True
                    self._both_up_progress = 0.0
                    self._last_toggle_time = t
                    fb.paused = self.paused
                    fb.active_hold_label = ""
                    fb.active_hold_progress = 0.0
                    fb.last_action = "DANCE MODE (MENU PAUSED)" if self.paused else "MENU CONTROL ACTIVE"
                    fb.last_action_time = t
                    if audio_feedback:
                        _play_chime_async("PAUSE" if self.paused else "RESUME")
            self._last_feedback = fb
            return fb
        else:
            self._both_up_progress = max(0.0, self._both_up_progress - dt * 2.0)

        if self.paused:
            if self._both_up_progress > 0.05:
                fb.active_hold_label = "RESUMING MENU..."
                fb.active_hold_progress = self._both_up_progress
            self._last_feedback = fb
            return fb

        # 2. Check Clap -> ENTER
        hand_dist_2d = float(np.linalg.norm(hr[:2] - hl[:2]))
        hand_dist_3d = float(np.linalg.norm(hr - hl))
        hands_chest_band = (
            (spine[1] - 0.16) <= hl[1] <= (head[1] + 0.04)
            and (spine[1] - 0.16) <= hr[1] <= (head[1] + 0.04)
        )
        not_crossed = (hr[0] - hl[0]) > -0.10

        if hand_dist_2d >= max(0.24, 0.72 * sh_w):
            self._clap_armed = True

        clap_now = (
            self._clap_armed
            and hands_chest_band
            and not_crossed
            and hand_dist_2d <= max(0.13, 0.36 * sh_w)
            and hand_dist_3d <= max(0.22, 0.65 * sh_w)
            and (t - self._last_clap_time) >= 0.65
        )
        if clap_now:
            self._clap_armed = False
            self._last_clap_time = t
            self._cross_progress = 0.0
            self._dir_name = ""
            self._fire_action("ENTER", fb, t, only_when_focused, audio_feedback, chime="ENTER")
            self._last_feedback = fb
            return fb

        # 3. Check Crossed Arms "X" on chest (leaky 0.32s hold) -> BACKSPACE
        arms_crossed = (
            hands_chest_band
            and (hl[0] - hr[0]) >= max(0.12, 0.35 * sh_w)
            and hl[0] > spine[0] + 0.03
            and hr[0] < spine[0] - 0.03
        )
        if arms_crossed and (t - self._last_back_time) >= 0.95:
            self._dir_name = ""
            self._clap_armed = False
            self._cross_progress = min(1.0, self._cross_progress + dt / 0.32)
            fb.active_hold_label = "BACKSPACE"
            fb.active_hold_progress = self._cross_progress
            if self._cross_progress >= 1.0:
                self._last_back_time = t
                self._cross_progress = 0.0
                self._last_injected_back_time = t
                self._fire_action("BACK", fb, t, only_when_focused, audio_feedback, chime="BACK")
            self._last_feedback = fb
            return fb
        else:
            self._cross_progress = max(0.0, self._cross_progress - dt * 3.0)

        # 4. Directional Arrow Gestures (mutually exclusive)
        # Single-arm UP/DOWN requires the OTHER hand to stay below shoulder level so lifting both
        # arms for Pause/Resume never accidentally fires Up/Down!
        r_high_single = (hr[1] >= head[1] - 0.02) and (hl[1] < sh_c[1] + 0.02)
        l_high_single = (hl[1] >= head[1] - 0.02) and (hr[1] < sh_c[1] + 0.02)

        r_out = (
            (hr[0] - sh_r[0]) >= max(0.26, 0.78 * sh_w)
            and abs(hr[1] - sh_r[1]) <= 0.28
        )
        l_out = (
            (sh_l[0] - hl[0]) >= max(0.26, 0.78 * sh_w)
            and abs(hl[1] - sh_l[1]) <= 0.28
        )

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
                self._dir_start = t
                self._dir_fired_initial = False
            elapsed = t - self._dir_start
            # Slightly longer initial hold for UP/DOWN (0.24s) so raising both arms never leaks an Up/Down press
            init_delay = 0.24 if detected_dir in ("UP", "DOWN") else 0.16
            if not self._dir_fired_initial:
                fb.active_hold_label = ACTION_KEYS[detected_dir][1]
                fb.active_hold_progress = float(np.clip(elapsed / init_delay, 0.0, 1.0))
                if elapsed >= init_delay:
                    self._dir_fired_initial = True
                    self._dir_last_fire = t
                    self._fire_action(detected_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
            else:
                fb.active_hold_label = ACTION_KEYS[detected_dir][1]
                fb.active_hold_progress = 1.0
                if (t - self._dir_last_fire) >= 0.48:
                    self._dir_last_fire = t
                    self._fire_action(detected_dir, fb, t, only_when_focused, audio_feedback, chime="ARROW")
        else:
            self._dir_name = ""
            self._dir_fired_initial = False

        self._last_feedback = fb
        return fb

    def _fire_action(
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
            fb.last_action = f"{label} (focus Legacy Lab)"
            fb.last_action_time = t
            return

        self._send_key(vk)
        fb.last_action = label
        fb.last_action_time = t
        if audio_feedback:
            _play_chime_async(chime)
