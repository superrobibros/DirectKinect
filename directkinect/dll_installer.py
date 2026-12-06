"""Safe installer / detector for DirectKinect's Kinect10.dll in LegacyLab."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from .config import BRIDGE_DLL_PATH

BACKUP_NAME = "Kinect10.dll.directkinect.bak"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_legacylab(legacylab_dir: str) -> dict:
    root = Path(legacylab_dir)
    dir_exists = root.is_dir()
    exe_exists = (root / "Legacy Lab.exe").is_file()
    target_dll = root / "Kinect10.dll"
    backup_dll = root / BACKUP_NAME
    source_ready = BRIDGE_DLL_PATH.is_file()

    dll_status = "missing"
    if target_dll.is_file():
        if source_ready and _sha256(target_dll) == _sha256(BRIDGE_DLL_PATH):
            dll_status = "directkinect"
        else:
            raw = target_dll.read_bytes()
            if b"DirectKinect-Virtual-Sensor" in raw or b"D\x00i\x00r\x00e\x00c\x00t\x00K\x00i\x00n\x00e\x00c\x00t\x00" in raw:
                dll_status = "outdated_directkinect"
            elif b"LegacyWebcamKinectPose" in raw or b"L\x00e\x00g\x00a\x00c\x00y\x00W\x00e\x00b\x00c\x00a\x00m" in raw:
                dll_status = "compatible_external"
            else:
                dll_status = "other"

    return {
        "dir": str(root),
        "dir_exists": dir_exists,
        "exe_exists": exe_exists,
        "source_dll_ready": source_ready,
        "dll_status": dll_status,
        "has_backup": backup_dll.is_file(),
    }


def install_dll(legacylab_dir: str) -> dict:
    if not BRIDGE_DLL_PATH.is_file():
        return {"ok": False, "message": f"Built bridge DLL not found at {BRIDGE_DLL_PATH}"}

    root = Path(legacylab_dir)
    if not root.is_dir():
        return {"ok": False, "message": f"Directory does not exist: {root}"}

    target_dll = root / "Kinect10.dll"
    backup_dll = root / BACKUP_NAME

    try:
        if target_dll.is_file() and not backup_dll.is_file():
            # Only back up if it isn't already our DLL
            if _sha256(target_dll) != _sha256(BRIDGE_DLL_PATH):
                shutil.copy2(target_dll, backup_dll)
        shutil.copy2(BRIDGE_DLL_PATH, target_dll)
        return {
            "ok": True,
            "message": "DirectKinect Kinect10.dll installed! Restart Legacy Lab to activate.",
            "status": inspect_legacylab(legacylab_dir),
        }
    except PermissionError:
        return {
            "ok": False,
            "message": "Kinect10.dll is currently in use. Close Legacy Lab first, then click Install again.",
        }
    except Exception as exc:
        return {"ok": False, "message": f"Install failed: {exc}"}


def restore_dll(legacylab_dir: str) -> dict:
    root = Path(legacylab_dir)
    target_dll = root / "Kinect10.dll"
    backup_dll = root / BACKUP_NAME

    if not backup_dll.is_file():
        return {"ok": False, "message": "No backup DLL found to restore."}

    try:
        shutil.copy2(backup_dll, target_dll)
        return {
            "ok": True,
            "message": "Original Kinect10.dll backup restored.",
            "status": inspect_legacylab(legacylab_dir),
        }
    except PermissionError:
        return {
            "ok": False,
            "message": "Kinect10.dll is currently in use. Close Legacy Lab first, then try again.",
        }
    except Exception as exc:
        return {"ok": False, "message": f"Restore failed: {exc}"}
