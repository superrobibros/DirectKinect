"""Lock-free Windows shared-memory bridge for Kinect10.dll.

Wire-compatible with:
- Local\\LegacyWebcamKinectPose  ("JDP1", v1, 344 bytes)
- Local\\LegacyWebcamKinectImage ("JMI1", v1, 1,305,632 bytes)
- Local\\DirectKinectTelemetry   ("DKT1", v1, read-only client detection)
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Optional

import numpy as np

POSE_SHM_NAME = "Local\\LegacyWebcamKinectPose"
IMAGE_SHM_NAME = "Local\\LegacyWebcamKinectImage"
TELEMETRY_SHM_NAME = "Local\\DirectKinectTelemetry"

POSE_MAGIC = 0x3150444A  # "JDP1"
IMAGE_MAGIC = 0x31494D4A  # "JMI1"
TELEMETRY_MAGIC = 0x31544B44  # "DKT1"
SHM_VERSION = 1

JOINT_COUNT = 20
COLOR_W = 640
COLOR_H = 480
MASK_W = 320
MASK_H = 240
COLOR_BYTES = COLOR_W * COLOR_H * 4
MASK_BYTES = MASK_W * MASK_H

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
PAGE_READWRITE = 0x04
FILE_MAP_ALL_ACCESS = 0x000F001F
FILE_MAP_READ = 0x0004


class SharedJoint(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("x", ctypes.c_float),
        ("y", ctypes.c_float),
        ("z", ctypes.c_float),
        ("conf", ctypes.c_float),
    ]


class SharedPoseV1(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("magic", ctypes.c_uint32),
        ("version", ctypes.c_uint32),
        ("seq", ctypes.c_uint32),
        ("tracked", ctypes.c_uint32),
        ("timestamp_ms", ctypes.c_uint64),
        ("joints", SharedJoint * JOINT_COUNT),
    ]


class SharedImageV1(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("magic", ctypes.c_uint32),
        ("version", ctypes.c_uint32),
        ("seq", ctypes.c_uint32),
        ("valid", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("timestamp_ms", ctypes.c_uint64),
        ("bgra", ctypes.c_uint8 * COLOR_BYTES),
        ("mask", ctypes.c_uint8 * MASK_BYTES),
    ]


class DirectKinectTelemetry(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("magic", ctypes.c_uint32),
        ("version", ctypes.c_uint32),
        ("client_pid", ctypes.c_uint32),
        ("sensor_initialized", ctypes.c_uint32),
        ("last_skeleton_poll_ms", ctypes.c_uint64),
        ("last_color_poll_ms", ctypes.c_uint64),
        ("last_depth_poll_ms", ctypes.c_uint64),
        ("skeleton_frames_served", ctypes.c_uint64),
        ("image_frames_served", ctypes.c_uint64),
    ]


assert ctypes.sizeof(SharedPoseV1) == 0x158, f"Unexpected SharedPoseV1 size: {ctypes.sizeof(SharedPoseV1)}"
assert ctypes.sizeof(SharedImageV1) == 0x13EC20, f"Unexpected SharedImageV1 size: {ctypes.sizeof(SharedImageV1)}"

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileMappingW.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
]
_kernel32.CreateFileMappingW.restype = wintypes.HANDLE

_kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.OpenFileMappingW.restype = wintypes.HANDLE

_kernel32.MapViewOfFile.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
_kernel32.MapViewOfFile.restype = ctypes.c_void_p

_kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_kernel32.UnmapViewOfFile.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def _now_unix_ms() -> int:
    return int(time.time() * 1000)


class KinectSharedMemoryBridge:
    """Manages shared memory regions consumed by Kinect10.dll."""

    def __init__(self) -> None:
        self._pose_handle = None
        self._pose_ptr = None
        self._pose_struct: Optional[SharedPoseV1] = None

        self._img_handle = None
        self._img_ptr = None
        self._img_struct: Optional[SharedImageV1] = None
        self._bgra_view: Optional[np.ndarray] = None
        self._mask_view: Optional[np.ndarray] = None

        self._tel_handle = None
        self._tel_ptr = None
        self._tel_struct: Optional[DirectKinectTelemetry] = None

        self._pose_seq = 0
        self._img_seq = 0

        self._open_mappings()

    def _open_mappings(self) -> None:
        # Pose mapping
        pose_size = ctypes.sizeof(SharedPoseV1)
        h_pose = _kernel32.CreateFileMappingW(
            INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0, pose_size, POSE_SHM_NAME
        )
        if not h_pose:
            raise OSError(f"CreateFileMappingW({POSE_SHM_NAME}) failed: {ctypes.get_last_error()}")
        p_pose = _kernel32.MapViewOfFile(h_pose, FILE_MAP_ALL_ACCESS, 0, 0, pose_size)
        if not p_pose:
            _kernel32.CloseHandle(h_pose)
            raise OSError(f"MapViewOfFile({POSE_SHM_NAME}) failed: {ctypes.get_last_error()}")
        self._pose_handle = h_pose
        self._pose_ptr = p_pose
        self._pose_struct = SharedPoseV1.from_address(p_pose)
        ctypes.memset(p_pose, 0, pose_size)
        self._pose_struct.magic = POSE_MAGIC
        self._pose_struct.version = SHM_VERSION
        self._pose_struct.seq = 0

        # Image mapping
        img_size = ctypes.sizeof(SharedImageV1)
        h_img = _kernel32.CreateFileMappingW(
            INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0, img_size, IMAGE_SHM_NAME
        )
        if not h_img:
            raise OSError(f"CreateFileMappingW({IMAGE_SHM_NAME}) failed: {ctypes.get_last_error()}")
        p_img = _kernel32.MapViewOfFile(h_img, FILE_MAP_ALL_ACCESS, 0, 0, img_size)
        if not p_img:
            _kernel32.CloseHandle(h_img)
            raise OSError(f"MapViewOfFile({IMAGE_SHM_NAME}) failed: {ctypes.get_last_error()}")
        self._img_handle = h_img
        self._img_ptr = p_img
        self._img_struct = SharedImageV1.from_address(p_img)
        ctypes.memset(p_img, 0, img_size)
        self._img_struct.magic = IMAGE_MAGIC
        self._img_struct.version = SHM_VERSION
        self._img_struct.width = COLOR_W
        self._img_struct.height = COLOR_H
        self._img_struct.seq = 0

        self._bgra_view = np.ctypeslib.as_array(self._img_struct.bgra).reshape((COLOR_H, COLOR_W, 4))
        self._mask_view = np.ctypeslib.as_array(self._img_struct.mask).reshape((MASK_H, MASK_W))

    def write_pose(self, joints: Optional[np.ndarray], tracked: bool) -> None:
        """Write 20x4 float32 array [x, y, z, conf] into pose shared memory."""
        if self._pose_struct is None:
            return
        ps = self._pose_struct
        # Begin seqlock write (odd)
        self._pose_seq = (self._pose_seq + 1) | 1
        ps.seq = self._pose_seq

        ps.magic = POSE_MAGIC
        ps.version = SHM_VERSION
        ps.tracked = 1 if (tracked and joints is not None) else 0
        ps.timestamp_ms = _now_unix_ms()

        if tracked and joints is not None:
            arr = np.ascontiguousarray(joints, dtype=np.float32)
            ctypes.memmove(ctypes.addressof(ps.joints), arr.ctypes.data, JOINT_COUNT * 16)

        # End seqlock write (even)
        self._pose_seq += 1
        ps.seq = self._pose_seq

    def write_image(self, bgra_640x480: Optional[np.ndarray], mask_320x240: Optional[np.ndarray], valid: bool) -> None:
        """Write 640x480 BGRA32 color frame and 320x240 uint8 silhouette mask."""
        if self._img_struct is None or self._bgra_view is None or self._mask_view is None:
            return
        ims = self._img_struct
        self._img_seq = (self._img_seq + 1) | 1
        ims.seq = self._img_seq

        ims.magic = IMAGE_MAGIC
        ims.version = SHM_VERSION
        ims.width = COLOR_W
        ims.height = COLOR_H
        ims.valid = 1 if valid else 0
        ims.timestamp_ms = _now_unix_ms()

        if valid and bgra_640x480 is not None:
            np.copyto(self._bgra_view, bgra_640x480)
        if valid and mask_320x240 is not None:
            np.copyto(self._mask_view, mask_320x240)
        elif not valid:
            self._mask_view.fill(0)

        self._img_seq += 1
        ims.seq = self._img_seq

    def read_client_telemetry(self) -> dict:
        """Check whether DirectKinect's Kinect10.dll is actively serving Legacy Lab."""
        if self._tel_struct is None:
            h_tel = _kernel32.OpenFileMappingW(FILE_MAP_READ, False, TELEMETRY_SHM_NAME)
            if h_tel:
                p_tel = _kernel32.MapViewOfFile(h_tel, FILE_MAP_READ, 0, 0, ctypes.sizeof(DirectKinectTelemetry))
                if p_tel:
                    self._tel_handle = h_tel
                    self._tel_ptr = p_tel
                    self._tel_struct = DirectKinectTelemetry.from_address(p_tel)
                else:
                    _kernel32.CloseHandle(h_tel)

        if self._tel_struct is None or self._tel_struct.magic != TELEMETRY_MAGIC:
            return {
                "connected": False,
                "client_pid": 0,
                "skeleton_frames_served": 0,
                "image_frames_served": 0,
                "telemetry_available": False,
            }

        now = _now_unix_ms()
        last_poll = max(
            int(self._tel_struct.last_skeleton_poll_ms),
            int(self._tel_struct.last_color_poll_ms),
            int(self._tel_struct.last_depth_poll_ms),
        )
        connected = last_poll > 0 and (now - last_poll) < 2500
        return {
            "connected": connected,
            "client_pid": int(self._tel_struct.client_pid),
            "skeleton_frames_served": int(self._tel_struct.skeleton_frames_served),
            "image_frames_served": int(self._tel_struct.image_frames_served),
            "telemetry_available": True,
        }

    def close(self) -> None:
        try:
            self.write_pose(None, tracked=False)
            self.write_image(None, None, valid=False)
        except Exception:
            pass

        for ptr_attr, h_attr in [
            ("_pose_ptr", "_pose_handle"),
            ("_img_ptr", "_img_handle"),
            ("_tel_ptr", "_tel_handle"),
        ]:
            ptr = getattr(self, ptr_attr)
            h = getattr(self, h_attr)
            if ptr:
                _kernel32.UnmapViewOfFile(ptr)
                setattr(self, ptr_attr, None)
            if h:
                _kernel32.CloseHandle(h)
                setattr(self, h_attr, None)
        self._pose_struct = None
        self._img_struct = None
        self._tel_struct = None
