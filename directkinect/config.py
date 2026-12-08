from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = BASE_DIR

CONFIG_PATH = BASE_DIR / "config.json"
MODELS_DIR = BASE_DIR / "models"
CERTS_DIR = BASE_DIR / "certs"
BRIDGE_DLL_PATH = BASE_DIR / "bridge" / "Kinect10.dll"


def _detect_default_game_dir() -> str:
    candidates = [
        Path.home() / "Games" / "LegacyLab",
        Path("C:/Games/LegacyLab"),
    ]
    for p in candidates:
        if p.is_dir():
            return str(p)
    return ""


DEFAULT_LEGACYLAB_DIR = _detect_default_game_dir()


@dataclass
class AppConfig:
    source: str = "webcam"  # "webcam" | "phone"
    webcam_index: int = 0
    webcam_width: int = 640
    webcam_height: int = 480
    webcam_fps: int = 30
    flip_horizontal: bool = False
    preview_mirror: bool = True
    model_variant: str = "lite"  # "lite" | "full" | "heavy" (downloaded on demand)
    depth_mode: str = "fixed"  # "fixed" | "auto"
    target_distance_m: float = 2.2
    body_scale: float = 1.0
    smoothing: float = 0.20  # 0.0 (off) .. 1.0 (heavy)
    min_detection_confidence: float = 0.40
    min_tracking_confidence: float = 0.30
    silhouette_mode: str = "segmentation"  # "segmentation" | "skeleton" | "off"
    silhouette_threshold: float = 0.45
    show_skeleton_overlay: bool = True
    show_silhouette_overlay: bool = False
    menu_gestures_enabled: bool = True
    menu_control_mode: str = "arrows"  # "arrows" | "cursor" | "trackpad"
    menu_cursor_overlay: bool = True
    menu_only_when_focused: bool = True
    menu_audio_chimes: bool = True
    menu_auto_dance_mode: bool = True
    http_port: int = 8765
    https_port: int = 8766
    preferred_lan_ip: str = ""
    legacylab_dir: str = DEFAULT_LEGACYLAB_DIR
    auto_launch_with_game: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def load(cls) -> "AppConfig":
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
                filtered = {k: v for k, v in raw.items() if k in valid_fields}
                return cls(**filtered)
            except Exception:
                pass
        cfg = cls()
        cfg.save()
        return cfg

    def save(self) -> None:
        CONFIG_PATH.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")


def sync_autolaunch_ini(enabled: bool) -> Path:
    """Write %LOCALAPPDATA%\\DirectKinect\\autolaunch.ini read by Kinect10.dll when the game starts."""
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    ini_dir = Path(local_app_data) / "DirectKinect"
    ini_dir.mkdir(parents=True, exist_ok=True)
    ini_path = ini_dir / "autolaunch.ini"

    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        script = ""
        cwd = str(BASE_DIR)
    else:
        py_exe = Path(sys.executable).resolve()
        pyw = py_exe.parent / "pythonw.exe"
        runner = pyw if pyw.is_file() else py_exe
        exe = str(runner)
        script = str((BASE_DIR / "run.py").resolve())
        cwd = str(BASE_DIR)

    content = (
        "[DirectKinect]\r\n"
        f"enabled={'1' if enabled else '0'}\r\n"
        f"exe={exe}\r\n"
        f"script={script}\r\n"
        f"cwd={cwd}\r\n"
    )
    # UTF-16 LE with BOM is natively supported by Win32 GetPrivateProfile*W (including non-ASCII paths)
    ini_path.write_text(content, encoding="utf-16")
    return ini_path
