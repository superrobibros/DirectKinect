"""Pose tracking engine -> Kinect v1 20-joint 3D skeleton + silhouette mask.

Backends:
- "lite" / "full": MediaPipe PoseLandmarker (.task, fast XNNPACK CPU)
- "heavy":         DirectML GPU-accelerated BlazePose Heavy ONNX (pose_landmark_heavy.onnx)
                   running on Windows GPU (~10 ms / 100 FPS on RTX 3050 vs ~65 ms on CPU!),
                   with dynamic ROI tracking and automatic fallback to MediaPipe CPU.

Coordinate System Alignment (Official Microsoft Kinect v1 SDK):
- Origin (0, 0, 0) at IR sensor.
- +X extends to the sensor's LEFT (= dancer's RIGHT when facing sensor).
  SHOULDER_RIGHT / HAND_RIGHT -> X > 0, SHOULDER_LEFT / HAND_LEFT -> X < 0.
- +Y extends UP.
- +Z extends OUT from sensor toward dancer (~1.8 - 2.6 m).
"""

from __future__ import annotations

import math
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision

try:
    import onnxruntime as ort
except ImportError:
    ort = None

from .config import MODELS_DIR

# Official Kinect v1 320x240 nominal focal length (285.63 px) normalized by frame dims
FX_NORM = 285.63 / 320.0  # ~0.89259
FY_NORM = 285.63 / 240.0  # ~1.19013

MODEL_SPECS = {
    "lite": {
        "label": "Lite",
        "filename": "pose_landmarker_lite.task",
        "url": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task",
        "approx_mb": 5.5,
        "min_bytes": 100_000,
    },
    "full": {
        "label": "Full",
        "filename": "pose_landmarker_full.task",
        "url": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task",
        "approx_mb": 9.0,
        "min_bytes": 100_000,
    },
    "heavy": {
        "label": "Heavy (GPU)",
        "filename": "pose_landmark_heavy.onnx" if ort is not None else "pose_landmarker_heavy.task",
        "url": (
            "https://huggingface.co/unity/inference-engine-blaze-pose/resolve/main/models/pose_landmarks_detector_heavy.onnx"
            if ort is not None
            else "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_heavy/float16/latest/pose_landmarker_heavy.task"
        ),
        "approx_mb": 52.6 if ort is not None else 29.2,
        "min_bytes": 1_000_000,
    },
}

KINECT_JOINT_NAMES = [
    "HIP_CENTER",
    "SPINE",
    "SHOULDER_CENTER",
    "HEAD",
    "SHOULDER_LEFT",
    "ELBOW_LEFT",
    "WRIST_LEFT",
    "HAND_LEFT",
    "SHOULDER_RIGHT",
    "ELBOW_RIGHT",
    "WRIST_RIGHT",
    "HAND_RIGHT",
    "HIP_LEFT",
    "KNEE_LEFT",
    "ANKLE_LEFT",
    "FOOT_LEFT",
    "HIP_RIGHT",
    "KNEE_RIGHT",
    "ANKLE_RIGHT",
    "FOOT_RIGHT",
]

UPPER_BODY_JOINTS = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 16}

KINECT_BONES = [
    (0, 1), (1, 2), (2, 3),
    (2, 4), (4, 5), (5, 6), (6, 7),
    (2, 8), (8, 9), (9, 10), (10, 11),
    (0, 12), (12, 13), (13, 14), (14, 15),
    (0, 16), (16, 17), (17, 18), (18, 19),
    (4, 12), (8, 16),
]


def get_model_path(variant: str) -> Path:
    v = variant if variant in MODEL_SPECS else "lite"
    return MODELS_DIR / MODEL_SPECS[v]["filename"]


def is_model_installed(variant: str) -> bool:
    v = variant if variant in MODEL_SPECS else "lite"
    p = get_model_path(v)
    return p.is_file() and p.stat().st_size >= MODEL_SPECS[v]["min_bytes"]


def get_models_status() -> dict:
    out = {}
    for key, spec in MODEL_SPECS.items():
        p = get_model_path(key)
        installed = is_model_installed(key)
        size_mb = round(p.stat().st_size / (1024 * 1024), 1) if installed else spec["approx_mb"]
        out[key] = {
            "label": spec["label"],
            "installed": installed,
            "size_mb": size_mb,
            "filename": spec["filename"],
        }
    return out


def download_model(
    variant: str,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Download ONLY the requested pose model variant with streaming progress."""
    v = variant if variant in MODEL_SPECS else "lite"
    spec = MODEL_SPECS[v]
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = get_model_path(v)
    tmp = dest.with_suffix(dest.suffix + ".tmp")

    req = urllib.request.Request(spec["url"], headers={"User-Agent": "DirectKinect/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with tmp.open("wb") as f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress_cb is not None:
                    progress_cb(done, total)
    if tmp.stat().st_size < spec["min_bytes"]:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Downloaded {v} model file was incomplete.")
    tmp.replace(dest)
    return dest


def delete_model(variant: str) -> bool:
    """Remove a downloaded model file (and any alternate heavy file) to free disk space."""
    removed = False
    v = variant if variant in MODEL_SPECS else "lite"
    candidates = [get_model_path(v)]
    if v == "heavy":
        candidates.append(MODELS_DIR / "pose_landmarker_heavy.task")
        candidates.append(MODELS_DIR / "pose_landmark_heavy.onnx")
    for p in set(candidates):
        if p.is_file():
            try:
                p.unlink()
                removed = True
            except Exception:
                pass
    return removed


def ensure_model(variant: str) -> Path:
    if not is_model_installed(variant):
        return download_model(variant)
    return get_model_path(variant)


def ensure_heavy_onnx() -> Path:
    if not is_model_installed("heavy"):
        return download_model("heavy")
    return get_model_path("heavy")


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


class _OnnxHeavyGpuBackend:
    """DirectML GPU-accelerated BlazePose Heavy ONNX backend with temporal ROI tracking."""

    def __init__(self, min_presence: float = 0.35) -> None:
        if ort is None:
            raise RuntimeError("onnxruntime is not installed")
        model_path = ensure_heavy_onnx()
        avail = ort.get_available_providers()
        providers = []
        if "DmlExecutionProvider" in avail:
            providers.append("DmlExecutionProvider")
        providers.append("CPUExecutionProvider")

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        sess_opts.intra_op_num_threads = 2
        self.sess = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
        self.active_provider = self.sess.get_providers()[0]
        self.input_name = self.sess.get_inputs()[0].name
        self.min_presence = min_presence

        # Smoothed ROI in full-frame pixel coordinates: (cx, cy, side)
        self._roi: Optional[tuple[float, float, float]] = None
        self._miss_streak = 0

        # Warmup GPU pipeline once so first real frame has no shader-compile hiccup
        dummy = np.zeros((1, 256, 256, 3), dtype=np.float32)
        self.sess.run(None, {self.input_name: dummy})

    def reset(self) -> None:
        self._roi = None
        self._miss_streak = 0

    def _crop_roi(self, rgb: np.ndarray, roi: Optional[tuple[float, float, float]]) -> tuple[np.ndarray, float, float, float]:
        h, w = rgb.shape[:2]
        full_side = float(max(w, h))
        if roi is None:
            side = full_side
            cx, cy = w * 0.5, h * 0.5
        else:
            cx, cy, side = roi
            side = float(np.clip(side, min(w, h) * 0.50, full_side))
            if side >= w:
                cx = w * 0.5
            else:
                cx = float(np.clip(cx, side * 0.5, w - side * 0.5))
            if side >= h:
                cy = h * 0.5
            else:
                cy = float(np.clip(cy, side * 0.5, h - side * 0.5))

        x0 = cx - side * 0.5
        y0 = cy - side * 0.5
        # Affine warp from [x0..x0+side, y0..y0+side] -> [0..256, 0..256]
        scale = 256.0 / side
        M = np.array([
            [scale, 0.0, -x0 * scale],
            [0.0, scale, -y0 * scale],
        ], dtype=np.float32)
        crop = cv2.warpAffine(
            rgb, M, (256, 256),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0),
        )
        return crop, x0, y0, side

    def detect(self, rgb: np.ndarray, need_mask: bool, mask_threshold: float) -> tuple[Optional[list], Optional[list], Optional[np.ndarray]]:
        h, w = rgb.shape[:2]
        crop, x0, y0, side = self._crop_roi(rgb, self._roi)
        inp = (crop.astype(np.float32) * (1.0 / 255.0))[None, ...]

        lm_raw, score_raw, seg_raw, _hm, world_raw = self.sess.run(None, {self.input_name: inp})
        score = float(score_raw.reshape(-1)[0])

        # Stay locked through fast motion blur / back-turns when already tracking
        eff_thresh = min(0.20, self.min_presence) if self._miss_streak == 0 else self.min_presence

        # If zoomed ROI lost the dancer, immediately retry full-frame once
        if score < eff_thresh and self._roi is not None:
            self._roi = None
            crop, x0, y0, side = self._crop_roi(rgb, None)
            inp = (crop.astype(np.float32) * (1.0 / 255.0))[None, ...]
            lm_raw, score_raw, seg_raw, _hm, world_raw = self.sess.run(None, {self.input_name: inp})
            score = float(score_raw.reshape(-1)[0])

        if score < eff_thresh:
            self._miss_streak += 1
            if self._miss_streak >= 3:
                self._roi = None
            return None, None, None

        self._miss_streak = 0
        lm = lm_raw.reshape(39, 5)
        world = world_raw.reshape(39, 3)

        vis = _sigmoid(lm[:33, 3])
        pres = _sigmoid(lm[:33, 4])

        # Map 256x256 crop coords -> normalized full-frame [0..1] coords
        px = x0 + (lm[:33, 0] / 256.0) * side
        py = y0 + (lm[:33, 1] / 256.0) * side
        nx = px / float(w)
        ny = py / float(h)

        lm2d = [
            SimpleNamespace(x=float(nx[i]), y=float(ny[i]), visibility=float(vis[i]), presence=float(pres[i]))
            for i in range(33)
        ]
        lm3d = [
            SimpleNamespace(x=float(world[i, 0]), y=float(world[i, 1]), z=float(world[i, 2]))
            for i in range(33)
        ]

        # Compute a drift-free, strictly image-clamped ROI from visible body landmarks.
        # Only zoom in when the dancer is small/far away; when they already fill most of the
        # frame, stay on the clean centered full-frame square so arms/feet are never clipped
        # and the ROI can never drift off-screen or explode.
        vis_idx = np.where((vis >= 0.35) & np.isfinite(px) & np.isfinite(py))[0]
        if vis_idx.size >= 6:
            vx = np.clip(px[vis_idx], 0.0, float(w))
            vy = np.clip(py[vis_idx], 0.0, float(h))
            bw = float(vx.max() - vx.min())
            bh = float(vy.max() - vy.min())
            desired_side = max(bw, bh) * 1.85
            if desired_side >= float(min(w, h)) * 0.80:
                # Dancer already fills frame -> use stable full-frame letterbox (zero drift, no arm clipping!)
                self._roi = None
            else:
                target_cx = 0.5 * float(vx.min() + vx.max())
                target_cy = 0.5 * float(vy.min() + vy.max())
                target_side = max(desired_side, float(min(w, h)) * 0.72)
                if self._roi is None:
                    self._roi = (target_cx, target_cy, target_side)
                else:
                    ocx, ocy, oside = self._roi
                    self._roi = (
                        0.70 * ocx + 0.30 * target_cx,
                        0.70 * ocy + 0.30 * target_cy,
                        0.75 * oside + 0.25 * target_side,
                    )
        else:
            self._roi = None

        mask_320 = None
        if need_mask:
            # Map 256x256 ROI segmentation logits back into 320x240 full-frame mask
            seg_256 = seg_raw.reshape(256, 256)
            thresh_logit = math.log(max(1e-4, mask_threshold) / max(1e-4, 1.0 - mask_threshold))
            bin_256 = np.where(seg_256 >= thresh_logit, 255, 0).astype(np.uint8)
            sx = 320.0 / float(w)
            sy = 240.0 / float(h)
            inv_scale_x = (side / 256.0) * sx
            inv_scale_y = (side / 256.0) * sy
            M_inv = np.array([
                [inv_scale_x, 0.0, x0 * sx],
                [0.0, inv_scale_y, y0 * sy],
            ], dtype=np.float32)
            mask_320 = cv2.warpAffine(
                bin_256, M_inv, (320, 240),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=0,
            )

        return lm2d, lm3d, mask_320

    def close(self) -> None:
        self.sess = None


class _OneEuroChannel:
    """Single scalar One-Euro Filter."""

    __slots__ = ("x_prev", "dx_prev", "t_prev")

    def __init__(self) -> None:
        self.x_prev: Optional[float] = None
        self.dx_prev: float = 0.0
        self.t_prev: Optional[float] = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def reset(self) -> None:
        self.x_prev = None
        self.dx_prev = 0.0
        self.t_prev = None

    def filter(self, x: float, t: float, min_cutoff: float, beta: float, d_cutoff: float = 1.5) -> float:
        if self.x_prev is None or self.t_prev is None:
            self.x_prev = x
            self.dx_prev = 0.0
            self.t_prev = t
            return x
        dt = max(1e-4, t - self.t_prev)
        if dt > 0.5:
            self.x_prev = x
            self.dx_prev = 0.0
            self.t_prev = t
            return x

        a_d = self._alpha(d_cutoff, dt)
        dx = (x - self.x_prev) / dt
        dx_hat = a_d * dx + (1.0 - a_d) * self.dx_prev

        cutoff = min_cutoff + beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * x + (1.0 - a) * self.x_prev

        self.x_prev = x_hat
        self.dx_prev = dx_hat
        self.t_prev = t
        return x_hat


class SkeletonOneEuroFilter:
    def __init__(self, num_joints: int = 20) -> None:
        self._channels = [[_OneEuroChannel() for _ in range(3)] for _ in range(num_joints)]

    def reset(self) -> None:
        for jc in self._channels:
            for ch in jc:
                ch.reset()

    def apply(self, joints: np.ndarray, t: float, smoothing: float) -> np.ndarray:
        if smoothing <= 0.01:
            return joints
        s = float(np.clip(smoothing, 0.0, 1.0))
        # High velocity-adaptation beta keeps Extreme song arm whips lag-free while damping idle jitter
        min_cutoff = 9.0 * (1.0 - s) + 2.2 * s
        beta = 16.0 * (1.0 - s) + 4.0 * s

        out = joints.copy()
        for i in range(joints.shape[0]):
            if joints[i, 3] < 0.15:
                continue
            out[i, 0] = self._channels[i][0].filter(float(joints[i, 0]), t, min_cutoff, beta, d_cutoff=2.0)
            out[i, 1] = self._channels[i][1].filter(float(joints[i, 1]), t, min_cutoff, beta, d_cutoff=2.0)
            out[i, 2] = self._channels[i][2].filter(float(joints[i, 2]), t, min_cutoff, beta, d_cutoff=2.0)
        return out


@dataclass
class PoseFrameResult:
    tracked: bool
    joints_3d: Optional[np.ndarray]       # (20, 4) float32 [x, y, z, conf] in Kinect v1 space
    joints_2d: Optional[np.ndarray]       # (20, 3) float32 [u_norm, v_norm, conf] in raw image space
    mask_320x240: np.ndarray              # (240, 320) uint8 silhouette mask (raw image orientation)
    avg_confidence: float
    inference_ms: float
    screen_x_norm: float                  # 0..1 projected hip X in Kinect v1 mirror space
    root_z_m: float
    backend_label: str = "CPU"


class DirectKinectPoseTracker:
    """Runs pose inference (DirectML GPU for Heavy, MediaPipe XNNPACK for Lite/Full)."""

    def __init__(
        self,
        model_variant: str = "full",
        min_detection_confidence: float = 0.40,
        min_tracking_confidence: float = 0.30,
        enable_segmentation: bool = True,
    ) -> None:
        self.model_variant = model_variant
        self.min_detection_confidence = min_detection_confidence
        self.min_tracking_confidence = min_tracking_confidence
        self.enable_segmentation = enable_segmentation

        self._landmarker: Optional[mp_vision.PoseLandmarker] = None
        self._onnx_heavy: Optional[_OnnxHeavyGpuBackend] = None
        self.backend_label: str = "CPU"

        self._last_ts_ms = 0
        self._filter = SkeletonOneEuroFilter(20)
        self._smooth_z = 2.2

        self._last_good_3d: Optional[np.ndarray] = None
        self._last_good_2d: Optional[np.ndarray] = None
        self._last_good_mask: Optional[np.ndarray] = None
        self._last_good_time: float = 0.0
        self._back_facing: bool = False

        self._load_model()

    @property
    def is_loaded(self) -> bool:
        return self._onnx_heavy is not None or self._landmarker is not None

    def _load_model(self) -> None:
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None

        if self._onnx_heavy is not None:
            try:
                self._onnx_heavy.close()
            except Exception:
                pass
            self._onnx_heavy = None

        # Strictly on-demand: never auto-download models the user hasn't requested!
        if not is_model_installed(self.model_variant):
            self.backend_label = "NO MODEL"
            self._filter.reset()
            return

        # Use DirectML GPU ONNX backend for "heavy" (6x faster: ~10 ms on RTX 3050 vs ~65 ms CPU!)
        if self.model_variant == "heavy" and ort is not None:
            try:
                self._onnx_heavy = _OnnxHeavyGpuBackend(min_presence=max(0.30, self.min_tracking_confidence))
                self.backend_label = "GPU" if "Dml" in self._onnx_heavy.active_provider else "ONNX"
                self._filter.reset()
                return
            except Exception:
                self._onnx_heavy = None

        model_path = get_model_path(self.model_variant)
        if not model_path.is_file():
            self.backend_label = "NO MODEL"
            return

        options = mp_vision.PoseLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=mp_vision.RunningMode.VIDEO,
            num_poses=1,
            min_pose_detection_confidence=self.min_detection_confidence,
            min_pose_presence_confidence=max(0.25, self.min_tracking_confidence),
            min_tracking_confidence=self.min_tracking_confidence,
            output_segmentation_masks=self.enable_segmentation,
        )
        self._landmarker = mp_vision.PoseLandmarker.create_from_options(options)
        self.backend_label = "CPU"
        self._last_ts_ms = 0
        self._filter.reset()

    def reconfigure(
        self,
        model_variant: str,
        min_detection_confidence: float,
        min_tracking_confidence: float,
        enable_segmentation: bool,
        force: bool = False,
    ) -> None:
        changed = (
            force
            or model_variant != self.model_variant
            or abs(min_detection_confidence - self.min_detection_confidence) > 1e-3
            or abs(min_tracking_confidence - self.min_tracking_confidence) > 1e-3
            or enable_segmentation != self.enable_segmentation
        )
        if changed:
            self.model_variant = model_variant
            self.min_detection_confidence = min_detection_confidence
            self.min_tracking_confidence = min_tracking_confidence
            self.enable_segmentation = enable_segmentation
            self._load_model()

    def reset_tracking(self) -> None:
        self._filter.reset()
        if self._onnx_heavy is not None:
            self._onnx_heavy.reset()
        self._last_good_3d = None
        self._last_good_2d = None
        self._last_good_mask = None
        self._last_good_time = 0.0
        self._back_facing = False

    @staticmethod
    def _vis(lm) -> float:
        v = getattr(lm, "visibility", None)
        p = getattr(lm, "presence", None)
        if v is not None and p is not None:
            return float(np.clip(max(v, 0.7 * v + 0.3 * p), 0.0, 1.0))
        val = v if v is not None else (p if p is not None else 0.9)
        return float(np.clip(val, 0.0, 1.0))

    def _build_kinect_joints(
        self,
        lm2d,
        lm3d,
        depth_mode: str,
        target_distance_m: float,
        body_scale: float,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        def w3(idx: int) -> np.ndarray:
            p = lm3d[idx]
            return np.array([p.x, p.y, p.z], dtype=np.float32)

        def p2(idx: int) -> np.ndarray:
            p = lm2d[idx]
            return np.array([p.x, p.y], dtype=np.float32)

        def c(idx: int) -> float:
            return self._vis(lm2d[idx])

        hip_2d = 0.5 * (p2(23) + p2(24))
        sh_2d = 0.5 * (p2(11) + p2(12))
        torso_2d = float(np.linalg.norm(sh_2d - hip_2d))

        if depth_mode == "auto" and torso_2d > 0.05:
            est_z = float(np.clip((0.48 * FY_NORM) / torso_2d, 1.35, 3.40))
            self._smooth_z = 0.90 * self._smooth_z + 0.10 * est_z
            root_z = self._smooth_z
        else:
            root_z = float(np.clip(target_distance_m, 1.1, 3.8))
            self._smooth_z = root_z

        hip_u = float(np.clip(hip_2d[0], 0.02, 0.98))
        hip_v = float(np.clip(hip_2d[1], 0.02, 0.98))
        root_x = (0.5 - hip_u) * root_z / FX_NORM
        root_y = (0.5 - hip_v) * root_z / FY_NORM

        hip_c_3 = 0.5 * (w3(23) + w3(24))
        sh_c_3 = 0.5 * (w3(11) + w3(12))
        spine_3 = 0.55 * hip_c_3 + 0.45 * sh_c_3
        head_3 = 0.50 * w3(0) + 0.25 * w3(7) + 0.25 * w3(8)
        hand_l_3 = (w3(17) + w3(19) + w3(21)) / 3.0
        hand_r_3 = (w3(18) + w3(20) + w3(22)) / 3.0
        foot_l_3 = 0.4 * w3(29) + 0.6 * w3(31)
        foot_r_3 = 0.4 * w3(30) + 0.6 * w3(32)

        pts3 = [
            (hip_c_3, 0.5 * (c(23) + c(24))),                       # 0  HIP_CENTER
            (spine_3, 0.25 * (c(11) + c(12) + c(23) + c(24))),      # 1  SPINE
            (sh_c_3, 0.5 * (c(11) + c(12))),                        # 2  SHOULDER_CENTER
            (head_3, max(c(0), 0.5 * (c(7) + c(8)))),               # 3  HEAD
            (w3(11), c(11)),                                         # 4  SHOULDER_LEFT
            (w3(13), c(13)),                                         # 5  ELBOW_LEFT
            (w3(15), c(15)),                                         # 6  WRIST_LEFT
            (hand_l_3, max(c(15), c(19))),                           # 7  HAND_LEFT
            (w3(12), c(12)),                                         # 8  SHOULDER_RIGHT
            (w3(14), c(14)),                                         # 9  ELBOW_RIGHT
            (w3(16), c(16)),                                         # 10 WRIST_RIGHT
            (hand_r_3, max(c(16), c(20))),                           # 11 HAND_RIGHT
            (w3(23), c(23)),                                         # 12 HIP_LEFT
            (w3(25), c(25)),                                         # 13 KNEE_LEFT
            (w3(27), c(27)),                                         # 14 ANKLE_LEFT
            (foot_l_3, max(c(27), c(31))),                           # 15 FOOT_LEFT
            (w3(24), c(24)),                                         # 16 HIP_RIGHT
            (w3(26), c(26)),                                         # 17 KNEE_RIGHT
            (w3(28), c(28)),                                         # 18 ANKLE_RIGHT
            (foot_r_3, max(c(28), c(32))),                           # 19 FOOT_RIGHT
        ]

        joints_3d = np.zeros((20, 4), dtype=np.float32)
        raw_confs = np.zeros(20, dtype=np.float32)
        s = float(np.clip(body_scale, 0.5, 1.8))
        torso_ok = (0.5 * (c(11) + c(12))) >= 0.30
        for i, (pt, conf) in enumerate(pts3):
            rel = (pt - hip_c_3) * s
            kx = root_x - float(rel[0])
            ky = root_y - float(rel[1])
            kz = max(0.45, root_z + float(rel[2]))

            c_raw = float(np.clip(conf, 0.0, 1.0))
            raw_confs[i] = c_raw
            c_out = c_raw
            if i in UPPER_BODY_JOINTS:
                if c_out >= 0.18:
                    c_out = max(c_out, 0.55)
                elif torso_ok:
                    # Keep briefly occluded arms/head INFERRED (never NOT_TRACKED mid-spin!)
                    c_out = max(c_out, 0.35)
            joints_3d[i] = (kx, ky, kz, c_out)

        # Keep HEAD safely above SHOULDER_CENTER when facing away (nose/ears occluded)
        if torso_ok and (raw_confs[3] < 0.40 or joints_3d[3, 1] < joints_3d[2, 1] + 0.08):
            joints_3d[3, 1] = max(float(joints_3d[3, 1]), float(joints_3d[2, 1] + 0.18 * s))
            joints_3d[3, 3] = max(float(joints_3d[3, 3]), 0.55)

        hip_c_2 = hip_2d
        sh_c_2 = sh_2d
        spine_2 = 0.55 * hip_c_2 + 0.45 * sh_c_2
        head_2 = 0.50 * p2(0) + 0.25 * p2(7) + 0.25 * p2(8)
        hand_l_2 = (p2(17) + p2(19) + p2(21)) / 3.0
        hand_r_2 = (p2(18) + p2(20) + p2(22)) / 3.0
        foot_l_2 = 0.4 * p2(29) + 0.6 * p2(31)
        foot_r_2 = 0.4 * p2(30) + 0.6 * p2(32)

        pts2 = [
            hip_c_2, spine_2, sh_c_2, head_2,
            p2(11), p2(13), p2(15), hand_l_2,
            p2(12), p2(14), p2(16), hand_r_2,
            p2(23), p2(25), p2(27), foot_l_2,
            p2(24), p2(26), p2(28), foot_r_2,
        ]
        joints_2d = np.zeros((20, 3), dtype=np.float32)
        for i, pt in enumerate(pts2):
            joints_2d[i] = (float(pt[0]), float(pt[1]), joints_3d[i, 3])

        # Kinect v1 authentic back-facing L<->R canonicalization:
        # Real Xbox 360 Kinect v1 depth tracking is front-biased (non-anatomical from behind),
        # so when a dancer faces away, the +X side of the screen stays SHOULDER/HAND_RIGHT and
        # -X stays SHOULDER/HAND_LEFT. BlazePose swaps L<->R from behind (and flickers during
        # turns), which breaks back-facing moves & spins. Canonicalize with clean hysteresis!
        sh_dx = float(joints_3d[8, 0] - joints_3d[4, 0])
        hip_dx = float(joints_3d[16, 0] - joints_3d[12, 0])
        if not self._back_facing:
            if sh_dx < -0.05 and hip_dx < 0.04:
                self._back_facing = True
        else:
            if sh_dx > 0.05 and hip_dx > -0.04:
                self._back_facing = False

        if self._back_facing:
            for l_idx, r_idx in (
                (4, 8), (5, 9), (6, 10), (7, 11),
                (12, 16), (13, 17), (14, 18), (15, 19),
            ):
                tmp3 = joints_3d[l_idx].copy()
                joints_3d[l_idx] = joints_3d[r_idx]
                joints_3d[r_idx] = tmp3
                tmp2 = joints_2d[l_idx].copy()
                joints_2d[l_idx] = joints_2d[r_idx]
                joints_2d[r_idx] = tmp2
                tmpc = raw_confs[l_idx]
                raw_confs[l_idx] = raw_confs[r_idx]
                raw_confs[r_idx] = tmpc

        return joints_3d, joints_2d, root_z, raw_confs

    @staticmethod
    def _build_skeleton_mask(joints_2d: np.ndarray) -> np.ndarray:
        mask = np.zeros((240, 320), dtype=np.uint8)
        pts = [(int(j[0] * 320), int(j[1] * 240), float(j[2])) for j in joints_2d]

        torso_idx = [4, 8, 16, 12]
        if all(pts[i][2] >= 0.2 for i in torso_idx):
            poly = np.array([[pts[i][0], pts[i][1]] for i in torso_idx], dtype=np.int32)
            cv2.fillConvexPoly(mask, poly, 255)

        for a, b in KINECT_BONES:
            if pts[a][2] >= 0.2 and pts[b][2] >= 0.2:
                thick = 16 if (a in (0, 1, 2) or b in (0, 1, 2)) else 12
                cv2.line(mask, (pts[a][0], pts[a][1]), (pts[b][0], pts[b][1]), 255, thick, cv2.LINE_AA)

        if pts[3][2] >= 0.2:
            cv2.circle(mask, (pts[3][0], pts[3][1]), 18, 255, -1, cv2.LINE_AA)

        return mask

    def process(
        self,
        bgr_frame: np.ndarray,
        depth_mode: str = "fixed",
        target_distance_m: float = 2.2,
        body_scale: float = 1.0,
        smoothing: float = 0.20,
        silhouette_mode: str = "segmentation",
        silhouette_threshold: float = 0.45,
    ) -> PoseFrameResult:
        if not self.is_loaded:
            return PoseFrameResult(
                tracked=False,
                joints_3d=None,
                joints_2d=None,
                mask_320x240=np.zeros((240, 320), dtype=np.uint8),
                avg_confidence=0.0,
                inference_ms=0.0,
                screen_x_norm=0.5,
                root_z_m=target_distance_m,
                backend_label="NO MODEL",
            )

        t0 = time.perf_counter()
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        now_mono = time.monotonic()

        lm2d = None
        lm3d = None
        seg_mask_320: Optional[np.ndarray] = None

        if self._onnx_heavy is not None:
            lm2d, lm3d, seg_mask_320 = self._onnx_heavy.detect(
                rgb, need_mask=(silhouette_mode == "segmentation"), mask_threshold=silhouette_threshold
            )
        else:
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            now_ms = int(now_mono * 1000)
            if now_ms <= self._last_ts_ms:
                now_ms = self._last_ts_ms + 1
            self._last_ts_ms = now_ms

            result = self._landmarker.detect_for_video(mp_image, now_ms)
            if result.pose_landmarks and result.pose_world_landmarks:
                lm2d = result.pose_landmarks[0]
                lm3d = result.pose_world_landmarks[0]
                if silhouette_mode == "segmentation" and result.segmentation_masks:
                    seg = result.segmentation_masks[0].numpy_view()
                    if seg.ndim == 3:
                        seg = seg[:, :, 0]
                    seg_small = cv2.resize(seg, (320, 240), interpolation=cv2.INTER_LINEAR)
                    seg_mask_320 = np.where(seg_small >= silhouette_threshold, 255, 0).astype(np.uint8)

        inf_ms = (time.perf_counter() - t0) * 1000.0
        empty_mask = np.zeros((240, 320), dtype=np.uint8)

        if lm2d is None or lm3d is None:
            if self._last_good_3d is not None and (now_mono - self._last_good_time) < 0.30:
                hx = float(self._last_good_3d[0, 0])
                hz = max(0.1, float(self._last_good_3d[0, 2]))
                screen_x = float(np.clip((285.63 * hx / hz + 160.0) / 320.0, 0.0, 1.0))
                return PoseFrameResult(
                    tracked=True,
                    joints_3d=self._last_good_3d,
                    joints_2d=self._last_good_2d,
                    mask_320x240=self._last_good_mask if self._last_good_mask is not None else empty_mask,
                    avg_confidence=float(np.mean(self._last_good_3d[:, 3])),
                    inference_ms=inf_ms,
                    screen_x_norm=screen_x,
                    root_z_m=self._smooth_z,
                    backend_label=self.backend_label,
                )
            return PoseFrameResult(
                tracked=False,
                joints_3d=None,
                joints_2d=None,
                mask_320x240=empty_mask,
                avg_confidence=0.0,
                inference_ms=inf_ms,
                screen_x_norm=0.5,
                root_z_m=target_distance_m,
                backend_label=self.backend_label,
            )

        joints_3d, joints_2d, root_z, raw_confs = self._build_kinect_joints(
            lm2d, lm3d, depth_mode, target_distance_m, body_scale
        )

        # Suppress impossible 1-frame low-confidence limb teleports during Extreme spins/occlusions
        if self._last_good_3d is not None and (now_mono - self._last_good_time) < 0.08:
            for j_idx in (5, 6, 7, 9, 10, 11, 13, 14, 15, 17, 18, 19):
                jump = float(np.linalg.norm(joints_3d[j_idx, :3] - self._last_good_3d[j_idx, :3]))
                if jump > 0.72 and raw_confs[j_idx] < 0.65:
                    joints_3d[j_idx, :3] = 0.65 * self._last_good_3d[j_idx, :3] + 0.35 * joints_3d[j_idx, :3]

        joints_3d = self._filter.apply(joints_3d, now_mono, smoothing)

        mask_out = empty_mask
        if silhouette_mode == "segmentation" and seg_mask_320 is not None:
            mask_out = seg_mask_320
        elif silhouette_mode in ("skeleton", "segmentation"):
            mask_out = self._build_skeleton_mask(joints_2d)

        self._last_good_3d = joints_3d
        self._last_good_2d = joints_2d
        self._last_good_mask = mask_out
        self._last_good_time = now_mono

        hx, hz = float(joints_3d[0, 0]), max(0.1, float(joints_3d[0, 2]))
        screen_x = float(np.clip((285.63 * hx / hz + 160.0) / 320.0, 0.0, 1.0))
        avg_conf = float(np.mean(joints_3d[:, 3]))

        return PoseFrameResult(
            tracked=True,
            joints_3d=joints_3d,
            joints_2d=joints_2d,
            mask_320x240=mask_out,
            avg_confidence=avg_conf,
            inference_ms=inf_ms,
            screen_x_norm=screen_x,
            root_z_m=root_z,
            backend_label=self.backend_label,
        )

    def close(self) -> None:
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        if self._onnx_heavy is not None:
            try:
                self._onnx_heavy.close()
            except Exception:
                pass
            self._onnx_heavy = None
