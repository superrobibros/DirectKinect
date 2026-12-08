"""Unified camera ingestion (PC Webcam + Wi-Fi Phone), pose tracking, preview rendering, and Kinect SHM publishing."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
from typing import List, Optional

os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")

import cv2
import numpy as np

from .config import AppConfig
from .dll_installer import inspect_legacylab
from .menu_gestures import BodyMenuNavigator, GestureFeedback
from .pose_tracker import (
    DirectKinectPoseTracker,
    KINECT_BONES,
    PoseFrameResult,
    delete_model,
    download_model,
    get_models_status,
    is_model_installed,
)
from .shm_bridge import COLOR_H, COLOR_W, KinectSharedMemoryBridge

# Just Dance–inspired neon glove palette (BGR) for skeleton overlay
COLOR_TORSO = (38, 212, 255)   # Megastar Gold
COLOR_LEFT = (136, 46, 255)    # Hot Pink / Magenta (left arm)
COLOR_RIGHT = (255, 224, 0)    # Electric Cyan (right scoring glove)
COLOR_LOW_CONF = (130, 100, 155)

LEFT_JOINTS = {4, 5, 6, 7, 12, 13, 14, 15}
RIGHT_JOINTS = {8, 9, 10, 11, 16, 17, 18, 19}


def fit_to_kinect_4x3(bgr: np.ndarray, target_w: int = COLOR_W, target_h: int = COLOR_H) -> np.ndarray:
    """Aspect-ratio-preserving fit into 640x480 so portrait/16:9 streams never stretch the dancer."""
    h, w = bgr.shape[:2]
    if w == target_w and h == target_h:
        return bgr
    scale = min(target_w / w, target_h / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    if nw == target_w and nh == target_h:
        return resized
    canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    x0 = (target_w - nw) // 2
    y0 = (target_h - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = resized
    return canvas


def _get_windows_camera_names() -> List[str]:
    """Query Windows PnP camera friendly names without touching VideoCapture handles."""
    try:
        ps = (
            "Get-PnpDevice -Class Camera,Image -Status OK -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty FriendlyName | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            if isinstance(data, str):
                return [data]
            if isinstance(data, list):
                return [str(x) for x in data if x]
    except Exception:
        pass
    return []


def list_webcams(active_index: int = -1, max_probe: int = 4) -> List[dict]:
    """List local webcams safely without racing against an already-open capture stream."""
    names = _get_windows_camera_names()
    if names:
        return [{"index": i, "name": n} for i, n in enumerate(names)]

    # Fallback probe if PnP query returned nothing
    cams: List[dict] = []
    for idx in range(max_probe):
        if idx == active_index:
            cams.append({"index": idx, "name": f"Camera {idx}"})
            continue
        cap = None
        try:
            cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
            if cap is not None and cap.isOpened():
                cams.append({"index": idx, "name": f"Camera {idx}"})
        except Exception:
            pass
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    if not cams:
        cams.append({"index": 0, "name": "Default Camera (0)"})
    return cams


def signal_camera_ready_event() -> None:
    """Signal Local\\DirectKinectCameraReady so an auto-launching Kinect10.dll can resume the game."""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.SetEvent.argtypes = [ctypes.c_void_p]
        k32.SetEvent.restype = ctypes.c_bool
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_bool
        h = k32.CreateEventW(None, True, False, "Local\\DirectKinectCameraReady")
        if h:
            k32.SetEvent(h)
            k32.CloseHandle(h)
    except Exception:
        pass


class DirectKinectEngine:
    """Owns the camera capture thread, MediaPipe tracker, preview renderer, and Kinect SHM writer."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._cfg_lock = threading.RLock()

        # Webcam state (claimed BEFORE heavy ONNX model load so auto-launched DirectKinect
        # wins the webcam race against Legacy Lab's built-in fallback webcam!)
        self._cap: Optional[cv2.VideoCapture] = None
        self._active_webcam_index: int = -1
        self._webcam_error: str = ""
        self._webcam_error_sub: str = ""
        self._read_buf: Optional[np.ndarray] = None

        if config.source == "webcam":
            try:
                self._ensure_webcam(
                    config.webcam_index,
                    config.webcam_width,
                    config.webcam_height,
                    config.webcam_fps,
                )
            except Exception:
                pass
        # Always unblock Kinect10.dll immediately once webcam claim succeeded/attempted (or phone mode)
        signal_camera_ready_event()

        self._bridge = KinectSharedMemoryBridge()
        self._menu_nav = BodyMenuNavigator()
        self._tracker = DirectKinectPoseTracker(
            model_variant=config.model_variant,
            min_detection_confidence=config.min_detection_confidence,
            min_tracking_confidence=config.min_tracking_confidence,
            enable_segmentation=(config.silhouette_mode == "segmentation"),
        )

        self._running = False
        self._thread: Optional[threading.Thread] = None

        # Phone stream state (latest raw WebP/JPEG bytes win; decoded only when engine processes)
        self._phone_lock = threading.Lock()
        self._phone_event = threading.Event()
        self._phone_jpeg: Optional[bytes] = None
        self._phone_seq: int = 0
        self._phone_last_ts: float = 0.0
        self._phone_connected: bool = False
        self._phone_client_info: str = ""
        self._phone_rx_fps: float = 0.0
        self._phone_frame_times: List[float] = []
        self._phone_last_processed_seq: int = 0
        self._last_preview_render_ts: float = 0.0
        self._last_phone_inf_ts: float = 0.0
        self._cached_client_connected: bool = False

        # Latest rendered RGB preview frame for zero-overhead native Windows UI
        self._preview_lock = threading.Lock()
        self._preview_rgb: np.ndarray = self._make_placeholder_rgb("Starting DirectKinect...")
        self._preview_seq: int = 0

        # Live runtime stats
        self._stats_lock = threading.Lock()
        self._stats = {
            "fps": 0.0,
            "inference_ms": 0.0,
            "backend_label": "CPU",
            "tracked": False,
            "avg_confidence": 0.0,
            "screen_x_norm": 0.5,
            "root_z_m": config.target_distance_m,
            "source_active": False,
            "webcam_error": "",
            "phone_connected": False,
            "phone_client": "",
            "phone_fps": 0.0,
            "frames_published": 0,
            "model_loading": False,
            "model_loaded": False,
            "download_variant": "",
            "download_progress": 0.0,
            "download_done_mb": 0.0,
            "download_total_mb": 0.0,
            "download_error": "",
            "menu_paused": False,
            "menu_last_action": "",
            "cursor_active": False,
            "cursor_x": 0.5,
            "cursor_y": 0.5,
            "cursor_zone": "",
            "cursor_progress": 0.0,
        }
        self._stats["model_loaded"] = self._tracker.is_loaded
        self._stats["backend_label"] = self._tracker.backend_label
        self._pending_model_reload = False
        self._force_model_reload = False
        self._download_lock = threading.Lock()
        self._downloading = False

    def start_model_download(self, variant: str) -> bool:
        """Download only the specified pose model in a background thread with live progress."""
        with self._download_lock:
            if self._downloading:
                return False
            self._downloading = True

        with self._stats_lock:
            self._stats.update({
                "download_variant": variant,
                "download_progress": 0.0,
                "download_done_mb": 0.0,
                "download_total_mb": 0.0,
                "download_error": "",
            })

        def _worker():
            try:
                def _on_prog(done: int, total: int):
                    pct = (done / total) if total > 0 else 0.0
                    with self._stats_lock:
                        self._stats["download_progress"] = float(min(1.0, max(0.0, pct)))
                        self._stats["download_done_mb"] = round(done / (1024 * 1024), 1)
                        self._stats["download_total_mb"] = round(total / (1024 * 1024), 1) if total > 0 else 0.0

                download_model(variant, progress_cb=_on_prog)
                with self._cfg_lock:
                    if self.config.model_variant == variant:
                        self._force_model_reload = True
                        self._pending_model_reload = True
                        self._phone_event.set()
            except Exception as exc:
                with self._stats_lock:
                    self._stats["download_error"] = str(exc)
            finally:
                with self._download_lock:
                    self._downloading = False
                with self._stats_lock:
                    self._stats["download_variant"] = ""

        threading.Thread(target=_worker, name=f"DownloadModel-{variant}", daemon=True).start()
        return True

    def remove_model(self, variant: str) -> bool:
        """Delete a downloaded model file; unloads active tracker first if it was using that model."""
        with self._cfg_lock:
            is_active = self.config.model_variant == variant
        if is_active:
            # Unload tracker safely before deleting file on Windows
            with self._cfg_lock:
                self._force_model_reload = True
                self._pending_model_reload = True
                self._phone_event.set()
            # Close directly if engine loop is idle
            self._tracker.close()
        removed = delete_model(variant)
        with self._cfg_lock:
            self._force_model_reload = True
            self._pending_model_reload = True
            self._phone_event.set()
        with self._stats_lock:
            self._stats["model_loaded"] = self._tracker.is_loaded
            self._stats["backend_label"] = self._tracker.backend_label
        return removed

    def get_models_status(self) -> dict:
        return get_models_status()

    def set_menu_paused(self, paused: bool) -> None:
        self._menu_nav.set_paused(paused)
        with self._stats_lock:
            self._stats["menu_paused"] = paused

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="DirectKinectEngine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._phone_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.5)
            self._thread = None
        self._release_webcam()
        self._menu_nav.close()
        self._tracker.close()
        self._bridge.close()

    def get_active_webcam_index(self) -> int:
        return self._active_webcam_index

    def update_config(self, patch: dict) -> dict:
        with self._cfg_lock:
            old_source = self.config.source
            old_cam = self.config.webcam_index
            old_model = (
                self.config.model_variant,
                self.config.min_detection_confidence,
                self.config.min_tracking_confidence,
                self.config.silhouette_mode == "segmentation",
            )
            for key, val in patch.items():
                if hasattr(self.config, key):
                    setattr(self.config, key, val)
            self.config.save()

            new_model = (
                self.config.model_variant,
                self.config.min_detection_confidence,
                self.config.min_tracking_confidence,
                self.config.silhouette_mode == "segmentation",
            )
            if new_model != old_model:
                self._pending_model_reload = True
            if self.config.source != old_source or self.config.webcam_index != old_cam:
                self._tracker.reset_tracking()
            return self.config.to_dict()

    # -- Phone camera ingestion --

    def set_phone_connected(self, connected: bool, client_info: str = "") -> None:
        with self._phone_lock:
            self._phone_connected = connected
            self._phone_client_info = client_info if connected else ""
            if not connected:
                self._phone_jpeg = None
                self._phone_rx_fps = 0.0
                self._phone_frame_times.clear()

    def push_phone_jpeg(self, jpeg_bytes: bytes) -> bool:
        """Store latest encoded phone frame in O(1); decode lazily in engine loop so dropped frames cost 0 CPU."""
        if not jpeg_bytes:
            return False
        now = time.monotonic()
        with self._phone_lock:
            self._phone_jpeg = jpeg_bytes
            self._phone_seq += 1
            self._phone_last_ts = now
            self._phone_connected = True
            self._phone_frame_times.append(now)
            cutoff = now - 1.5
            while self._phone_frame_times and self._phone_frame_times[0] < cutoff:
                self._phone_frame_times.pop(0)
            if len(self._phone_frame_times) >= 2:
                span = self._phone_frame_times[-1] - self._phone_frame_times[0]
                self._phone_rx_fps = (len(self._phone_frame_times) - 1) / max(span, 0.05)
        self._phone_event.set()
        return True

    def get_phone_ack_snapshot(self) -> dict:
        """Ultra-fast status snapshot for WebSocket ACKs (avoids Win32 telemetry reads at 60 Hz)."""
        with self._stats_lock:
            return {
                "tracked": bool(self._stats["tracked"]),
                "fps": float(self._stats["fps"]),
                "conf": float(self._stats["avg_confidence"]),
                "inf_ms": float(self._stats["inference_ms"]),
                "client_connected": self._cached_client_connected,
            }

    # -- Preview & Telemetry --

    def get_preview_rgb(self) -> tuple[np.ndarray, int]:
        with self._preview_lock:
            return self._preview_rgb, self._preview_seq

    def get_status(self) -> dict:
        with self._stats_lock:
            st = dict(self._stats)
        with self._phone_lock:
            st["phone_connected"] = self._phone_connected and (time.monotonic() - self._phone_last_ts < 4.0)
            st["phone_client"] = self._phone_client_info
            st["phone_fps"] = round(self._phone_rx_fps, 1)
        client = self._bridge.read_client_telemetry()
        self._cached_client_connected = bool(client.get("connected", False))
        st["client"] = client
        return st

    # -- Internal Capture & Processing Loop --

    def _release_webcam(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
            self._active_webcam_index = -1

    def _describe_busy_webcam(self, idx: int) -> tuple[str, str]:
        """Return a clear (headline, subtitle) when another process already holds the webcam."""
        try:
            with self._cfg_lock:
                game_dir = self.config.legacylab_dir
            if game_dir:
                info = inspect_legacylab(game_dir)
                if info.get("dir_exists") and info.get("dll_status") != "directkinect":
                    return (
                        f"Webcam #{idx} is in use (Legacy Lab?)",
                        "Game update replaced Kinect10.dll - close game & click Install DLL.",
                    )
        except Exception:
            pass
        return (
            f"Webcam #{idx} is in use by another app",
            "Close the other app using the camera, or switch to Phone (Wi-Fi).",
        )

    def _safe_cap_read(self, cap: cv2.VideoCapture) -> tuple[bool, Optional[np.ndarray]]:
        """Read into a freshly zeroed buffer so buggy drivers can never return recycled heap memory."""
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 480)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640)
        if w <= 0 or h <= 0 or w > 4096 or h > 4096:
            w, h = 640, 480
        if self._read_buf is None or self._read_buf.shape != (h, w, 3):
            self._read_buf = np.zeros((h, w, 3), dtype=np.uint8)
        else:
            self._read_buf.fill(0)

        ok, frame = cap.read(self._read_buf)
        if not ok or frame is None or frame.size == 0 or frame.ndim != 3:
            return False, None
        # Reject completely unwritten all-zero buffers
        if int(frame.max()) == 0:
            return False, None
        return True, frame.copy()

    def _ensure_webcam(self, idx: int, width: int, height: int, fps: int) -> bool:
        if self._cap is not None and self._cap.isOpened() and self._active_webcam_index == idx:
            return True
        self._release_webcam()

        # Prefer CAP_MSMF first (Windows Frame Server): opens fast with HW transforms off,
        # cleanly reports busy when another app owns the camera, and avoids CAP_DSHOW's
        # corrupted/uninitialized heap-buffer frames during device preemption.
        msmf_opened_but_busy = False
        cap = None
        for backend in (cv2.CAP_MSMF, cv2.CAP_DSHOW, cv2.CAP_ANY):
            if backend != cv2.CAP_MSMF and msmf_opened_but_busy:
                # Device exists but is locked by another process — NEVER fall through to
                # CAP_DSHOW, which returns corrupted/uninitialized buffers when busy!
                break
            candidate = None
            try:
                candidate = cv2.VideoCapture(idx, backend)
                if candidate is None or not candidate.isOpened():
                    if candidate is not None:
                        candidate.release()
                    continue

                for prop, val in (
                    (cv2.CAP_PROP_FRAME_WIDTH, width),
                    (cv2.CAP_PROP_FRAME_HEIGHT, height),
                    (cv2.CAP_PROP_FPS, fps),
                    (cv2.CAP_PROP_BUFFERSIZE, 1),
                ):
                    try:
                        candidate.set(prop, val)
                    except Exception:
                        pass

                # Warm-up probe: require a real, non-blank frame before accepting this handle
                probe_ok = False
                for _ in range(3):
                    ok, test_fr = self._safe_cap_read(candidate)
                    if ok and test_fr is not None:
                        # On DSHOW fallback, also reject flat/corrupted garbage frames
                        if backend == cv2.CAP_MSMF or float(test_fr.std()) >= 6.0:
                            probe_ok = True
                            break
                    time.sleep(0.05)

                if probe_ok:
                    cap = candidate
                    break

                candidate.release()
                if backend == cv2.CAP_MSMF:
                    msmf_opened_but_busy = True
            except Exception:
                if candidate is not None:
                    try:
                        candidate.release()
                    except Exception:
                        pass

        if cap is None:
            if msmf_opened_but_busy:
                title, sub = self._describe_busy_webcam(idx)
                self._webcam_error = title
                self._webcam_error_sub = sub
            else:
                self._webcam_error = f"Unable to open webcam #{idx}"
                self._webcam_error_sub = "Check camera connection or switch to Phone (Wi-Fi)."
            return False

        self._cap = cap
        self._active_webcam_index = idx
        self._webcam_error = ""
        self._webcam_error_sub = ""
        return True

    @staticmethod
    def _make_placeholder_rgb(message: str, sub: str = "") -> np.ndarray:
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (22, 10, 42)  # Deep Just Dance stage violet RGB
        cv2.putText(img, message, (44, 230), cv2.FONT_HERSHEY_SIMPLEX, 0.80, (255, 255, 255), 2, cv2.LINE_AA)
        if sub:
            cv2.putText(img, sub, (44, 268), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (203, 188, 232), 1, cv2.LINE_AA)
        return img

    def _render_preview_rgb(
        self,
        bgr_640x480: np.ndarray,
        pose: PoseFrameResult,
        show_skeleton: bool,
        show_silhouette: bool,
        preview_mirror: bool,
        menu_fb: Optional[GestureFeedback] = None,
        menu_enabled: bool = False,
    ) -> np.ndarray:
        vis = bgr_640x480.copy()

        if show_silhouette and pose.tracked:
            mask_big = cv2.resize(pose.mask_320x240, (COLOR_W, COLOR_H), interpolation=cv2.INTER_NEAREST)
            tint = np.zeros_like(vis)
            tint[:, :, 0] = 255  # Cyan/pink Just Dance glow tint (BGR)
            tint[:, :, 1] = 175
            tint[:, :, 2] = 60
            fg = mask_big >= 0x40
            vis[fg] = (vis[fg].astype(np.float32) * 0.65 + tint[fg].astype(np.float32) * 0.35).astype(np.uint8)

        if show_skeleton and pose.tracked and pose.joints_2d is not None:
            pts = []
            for i in range(20):
                u, v, conf = pose.joints_2d[i]
                px = int(np.clip(u * COLOR_W, 0, COLOR_W - 1))
                py = int(np.clip(v * COLOR_H, 0, COLOR_H - 1))
                pts.append((px, py, float(conf)))

            for a, b in KINECT_BONES:
                if pts[a][2] < 0.2 or pts[b][2] < 0.2:
                    continue
                if a in LEFT_JOINTS or b in LEFT_JOINTS:
                    col = COLOR_LEFT
                elif a in RIGHT_JOINTS or b in RIGHT_JOINTS:
                    col = COLOR_RIGHT
                else:
                    col = COLOR_TORSO
                cv2.line(vis, (pts[a][0], pts[a][1]), (pts[b][0], pts[b][1]), col, 3, cv2.LINE_AA)

            for i, (px, py, conf) in enumerate(pts):
                if conf < 0.2:
                    continue
                if i in LEFT_JOINTS:
                    col = COLOR_LEFT
                elif i in RIGHT_JOINTS:
                    col = COLOR_RIGHT
                else:
                    col = COLOR_TORSO
                r = 6 if i in (3, 7, 11) else 4
                cv2.circle(vis, (px, py), r + 1, (15, 15, 20), -1, cv2.LINE_AA)
                cv2.circle(vis, (px, py), r, col if conf >= 0.45 else COLOR_LOW_CONF, -1, cv2.LINE_AA)

        if preview_mirror:
            vis = cv2.flip(vis, 1)

        # Prompt clearly on preview if selected model hasn't been downloaded yet
        if not self._tracker.is_loaded:
            with self._stats_lock:
                dl_v = self._stats.get("download_variant", "")
                dl_p = self._stats.get("download_progress", 0.0)
            cv2.rectangle(vis, (72, 198), (568, 282), (33, 14, 61), -1)
            cv2.rectangle(vis, (72, 198), (568, 282), (136, 46, 255), 2)
            if dl_v:
                txt = f"Downloading {dl_v.upper()} model... {int(dl_p * 100)}%"
                cv2.putText(vis, txt, (120, 236), cv2.FONT_HERSHEY_SIMPLEX, 0.66, (255, 255, 255), 2, cv2.LINE_AA)
                bw = int(420 * dl_p)
                cv2.rectangle(vis, (110, 254), (530, 266), (23, 10, 44), -1)
                cv2.rectangle(vis, (110, 254), (110 + bw, 266), (255, 224, 0), -1)
            else:
                mv = self.config.model_variant.upper()
                cv2.putText(vis, f"{mv} model not downloaded yet", (130, 234), cv2.FONT_HERSHEY_SIMPLEX, 0.68, (255, 255, 255), 2, cv2.LINE_AA)
                cv2.putText(vis, "Click 'Download' in Dancefloor Calibration to start", (96, 264), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (232, 188, 203), 1, cv2.LINE_AA)
            return cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)

        if menu_enabled and menu_fb is not None:
            # Draw Xbox-style virtual hand cursor reticle + trackpad anchor / zone halo + dwell ring
            if menu_fb.mode in ("cursor", "trackpad") and menu_fb.cursor_active and not menu_fb.paused:
                cx = int(np.clip(menu_fb.cursor_x * COLOR_W, 18, COLOR_W - 18))
                cy = int(np.clip(menu_fb.cursor_y * COLOR_H, 18, COLOR_H - 18))
                if menu_fb.mode == "cursor":
                    # Subtle center select circle on preview so user sees center vs directional aim zones
                    cv2.circle(vis, (COLOR_W // 2, COLOR_H // 2), int(COLOR_W * 0.22), (120, 60, 180), 1, cv2.LINE_AA)
                else:
                    # Subtle anchor tether on preview so user sees 1:1 Air Trackpad step travel
                    ax = int(np.clip(menu_fb.anchor_x * COLOR_W, 12, COLOR_W - 12))
                    ay = int(np.clip(menu_fb.anchor_y * COLOR_H, 12, COLOR_H - 12))
                    cv2.line(vis, (ax, ay), (cx, cy), (190, 140, 255), 2, cv2.LINE_AA)
                    cv2.circle(vis, (ax, ay), 6, (190, 140, 255), 2, cv2.LINE_AA)
                ring_col = (136, 46, 255) if menu_fb.cursor_zone == "SELECT" else (255, 224, 0)
                cv2.circle(vis, (cx, cy), 19, ring_col, 3, cv2.LINE_AA)
                cv2.circle(vis, (cx, cy), 5, (255, 255, 255), -1, cv2.LINE_AA)
                if menu_fb.dwell_progress > 0.05:
                    end_ang = int(360 * min(1.0, menu_fb.dwell_progress))
                    cv2.ellipse(vis, (cx, cy), (24, 24), -90, 0, end_ang, (38, 212, 255), 4, cv2.LINE_AA)

            now_t = time.monotonic()
            if menu_fb.active_hold_label and menu_fb.active_hold_progress > 0.05:
                txt = menu_fb.active_hold_label.encode("ascii", "ignore").decode("ascii").strip() or "HOLD"
                cv2.rectangle(vis, (170, 14), (470, 56), (18, 24, 38), -1)
                cv2.rectangle(vis, (170, 14), (470, 56), (248, 189, 56), 2)
                bar_w = int(288 * menu_fb.active_hold_progress)
                cv2.rectangle(vis, (176, 44), (176 + bar_w, 51), (248, 189, 56), -1)
                cv2.putText(vis, txt, (182, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (240, 246, 255), 2, cv2.LINE_AA)
            elif menu_fb.last_action and (now_t - menu_fb.last_action_time) < 1.1:
                txt = menu_fb.last_action.encode("ascii", "ignore").decode("ascii").strip()
                if txt:
                    bg = (22, 78, 45) if not menu_fb.blocked_by_focus else (30, 58, 95)
                    border = (94, 197, 34) if not menu_fb.blocked_by_focus else (11, 158, 245)
                    cv2.rectangle(vis, (145, 14), (495, 52), bg, -1)
                    cv2.rectangle(vis, (145, 14), (495, 52), border, 2)
                    cv2.putText(vis, txt, (160, 39), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (245, 250, 255), 2, cv2.LINE_AA)
            elif menu_fb.paused:
                cv2.rectangle(vis, (14, 14), (275, 42), (24, 30, 44), -1)
                cv2.rectangle(vis, (14, 14), (275, 42), (11, 158, 245), 1)
                cv2.putText(vis, "DANCE MODE (MENU PAUSED)", (22, 33), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (180, 220, 255), 1, cv2.LINE_AA)

        return cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)

    def _loop(self) -> None:
        fps_times: List[float] = []
        frames_published = 0

        while self._running:
            try:
                if self._pending_model_reload:
                    with self._cfg_lock:
                        mv = self.config.model_variant
                        mdc = self.config.min_detection_confidence
                        mtc = self.config.min_tracking_confidence
                        use_seg = self.config.silhouette_mode == "segmentation"
                        force = self._force_model_reload
                        self._pending_model_reload = False
                        self._force_model_reload = False
                    with self._stats_lock:
                        self._stats["model_loading"] = True
                    try:
                        self._tracker.reconfigure(mv, mdc, mtc, use_seg, force=force)
                    except Exception:
                        pass
                    finally:
                        with self._stats_lock:
                            self._stats["model_loading"] = False
                            self._stats["model_loaded"] = self._tracker.is_loaded
                            self._stats["backend_label"] = self._tracker.backend_label

                with self._cfg_lock:
                    source = self.config.source
                    cam_idx = self.config.webcam_index
                    cam_w = self.config.webcam_width
                    cam_h = self.config.webcam_height
                    cam_fps = self.config.webcam_fps
                    flip_h = self.config.flip_horizontal
                    preview_mirror = self.config.preview_mirror
                    depth_mode = self.config.depth_mode
                    target_dist = self.config.target_distance_m
                    body_scale = self.config.body_scale
                    smoothing = self.config.smoothing
                    sil_mode = self.config.silhouette_mode
                    sil_thresh = self.config.silhouette_threshold
                    show_skel = self.config.show_skeleton_overlay
                    show_sil = self.config.show_silhouette_overlay
                    menu_enabled = self.config.menu_gestures_enabled
                    menu_mode = self.config.menu_control_mode
                    menu_focused_only = self.config.menu_only_when_focused
                    menu_chimes = self.config.menu_audio_chimes
                    menu_auto_dance = self.config.menu_auto_dance_mode

                raw_frame: Optional[np.ndarray] = None

                if source == "webcam":
                    if self._ensure_webcam(cam_idx, cam_w, cam_h, cam_fps):
                        ok, frame = self._safe_cap_read(self._cap)
                        if ok and frame is not None and frame.size > 0:
                            raw_frame = frame
                        else:
                            title, sub = self._describe_busy_webcam(cam_idx)
                            self._webcam_error = title
                            self._webcam_error_sub = sub
                            self._release_webcam()
                            self._bridge.write_pose(None, tracked=False)
                            self._bridge.write_image(None, None, valid=False)
                            ph = self._make_placeholder_rgb(title, sub)
                            with self._preview_lock:
                                self._preview_rgb = ph
                                self._preview_seq += 1
                            with self._stats_lock:
                                self._stats["source_active"] = False
                                self._stats["tracked"] = False
                                self._stats["fps"] = 0.0
                                self._stats["webcam_error"] = self._webcam_error
                            time.sleep(0.8)
                            continue
                    else:
                        self._bridge.write_pose(None, tracked=False)
                        self._bridge.write_image(None, None, valid=False)
                        ph = self._make_placeholder_rgb(
                            self._webcam_error or "Webcam Unavailable",
                            self._webcam_error_sub or "Select another camera or switch to Phone (Wi-Fi).",
                        )
                        with self._preview_lock:
                            self._preview_rgb = ph
                            self._preview_seq += 1
                        with self._stats_lock:
                            self._stats["source_active"] = False
                            self._stats["tracked"] = False
                            self._stats["fps"] = 0.0
                            self._stats["webcam_error"] = self._webcam_error
                        time.sleep(0.8)
                        continue
                else:
                    # Phone Wi-Fi camera source:
                    # Pace GPU inference to ~33 Hz (matching Kinect10.dll's 30 Hz cadence) so Heavy
                    # DirectML GPU never saturates the GPU while Legacy Lab renders 1080p 60 FPS,
                    # while ALWAYS decoding and running on the freshest arriving phone frame!
                    self._release_webcam()
                    if self._tracker.backend_label == "GPU":
                        since_last = time.monotonic() - self._last_phone_inf_ts
                        if since_last < 0.029:
                            time.sleep(0.029 - since_last)

                    raw_bytes: Optional[bytes] = None
                    with self._phone_lock:
                        seq = self._phone_seq
                        last_ts = self._phone_last_ts
                        if self._phone_jpeg is not None and seq != self._phone_last_processed_seq:
                            raw_bytes = self._phone_jpeg
                            self._phone_last_processed_seq = seq

                    if raw_bytes is not None:
                        buf = np.frombuffer(raw_bytes, dtype=np.uint8)
                        decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
                        if decoded is not None and decoded.size > 0:
                            raw_frame = decoded
                            self._last_phone_inf_ts = time.monotonic()

                    if raw_frame is None:
                        stale = (time.monotonic() - last_ts) > 2.0
                        if stale:
                            self._bridge.write_pose(None, tracked=False)
                            self._bridge.write_image(None, None, valid=False)
                            ph = self._make_placeholder_rgb(
                                "Waiting for Phone Camera...",
                                "Scan the QR code on the right with your phone on Wi-Fi.",
                            )
                            with self._preview_lock:
                                self._preview_rgb = ph
                                self._preview_seq += 1
                            with self._stats_lock:
                                self._stats["source_active"] = False
                                self._stats["tracked"] = False
                                self._stats["fps"] = 0.0
                        self._phone_event.wait(timeout=0.05)
                        self._phone_event.clear()
                        continue

                # Standardize frame to 640x480 preserving dancer aspect ratio
                frame_640 = fit_to_kinect_4x3(raw_frame, COLOR_W, COLOR_H)
                if flip_h:
                    frame_640 = cv2.flip(frame_640, 1)

                # Run MediaPipe pose + segmentation
                pose = self._tracker.process(
                    frame_640,
                    depth_mode=depth_mode,
                    target_distance_m=target_dist,
                    body_scale=body_scale,
                    smoothing=smoothing,
                    silhouette_mode=sil_mode,
                    silhouette_threshold=sil_thresh,
                )

                # Evaluate hands-free menu gestures (Arrow Gestures OR Xbox Hand Cursor / Air Trackpad)
                menu_fb = self._menu_nav.update(
                    pose.joints_3d if pose.tracked else None,
                    enabled=menu_enabled,
                    mode=menu_mode,
                    only_when_focused=menu_focused_only,
                    audio_feedback=menu_chimes,
                    auto_dance_mode=menu_auto_dance,
                )

                # Publish to Kinect10.dll shared memory:
                # Real Kinect v1 depth & color buffers are horizontally mirrored relative to a raw webcam
                # so that X > 0 (dancer's right) aligns pixel-for-pixel with the right half of the image.
                kinect_color = cv2.flip(frame_640, 1)
                kinect_mask = cv2.flip(pose.mask_320x240, 1)
                bgra = cv2.cvtColor(kinect_color, cv2.COLOR_BGR2BGRA)
                self._bridge.write_pose(pose.joints_3d, tracked=pose.tracked)
                self._bridge.write_image(bgra, kinect_mask, valid=True)
                frames_published += 1

                # Render RGB preview (~20 Hz in phone mode to keep GPU/CPU free for the game, ~33 Hz on webcam)
                now_vis = time.monotonic()
                vis_interval = 0.050 if source == "phone" else 0.028
                if (now_vis - self._last_preview_render_ts) >= vis_interval:
                    self._last_preview_render_ts = now_vis
                    rgb_vis = self._render_preview_rgb(
                        frame_640, pose, show_skel, show_sil, preview_mirror, menu_fb, menu_enabled
                    )
                    with self._preview_lock:
                        self._preview_rgb = rgb_vis
                        self._preview_seq += 1

                now = time.monotonic()
                fps_times.append(now)
                while fps_times and fps_times[0] < now - 1.5:
                    fps_times.pop(0)
                fps = (len(fps_times) - 1) / max(fps_times[-1] - fps_times[0], 0.05) if len(fps_times) >= 2 else 0.0

                with self._stats_lock:
                    self._stats.update({
                        "fps": round(fps, 1),
                        "inference_ms": round(pose.inference_ms, 1),
                        "backend_label": pose.backend_label,
                        "model_loaded": self._tracker.is_loaded,
                        "tracked": pose.tracked,
                        "avg_confidence": round(pose.avg_confidence, 2),
                        "screen_x_norm": round(pose.screen_x_norm, 3),
                        "root_z_m": round(pose.root_z_m, 2),
                        "source_active": True,
                        "webcam_error": "",
                        "frames_published": frames_published,
                        "menu_paused": menu_fb.paused,
                        "menu_last_action": menu_fb.last_action,
                        "cursor_active": menu_fb.cursor_active,
                        "cursor_x": menu_fb.cursor_x,
                        "cursor_y": menu_fb.cursor_y,
                        "cursor_zone": menu_fb.cursor_zone,
                        "cursor_progress": menu_fb.dwell_progress,
                    })
            except Exception as exc:
                self._webcam_error = f"Camera error: {exc}"
                self._release_webcam()
                with self._stats_lock:
                    self._stats["webcam_error"] = self._webcam_error
                    self._stats["source_active"] = False
                time.sleep(0.35)
