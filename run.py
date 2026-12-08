"""DirectKinect - Lightweight Native Windows Desktop App + Wi-Fi Phone HTTPS Bridge."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys

# pythonw.exe sets stdout/stderr to None, which crashes uvicorn's logger if left unset
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")
os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

from directkinect.camera_manager import DirectKinectEngine
from directkinect.config import AppConfig, sync_autolaunch_ini


def _acquire_running_mutex():
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        return k32.CreateMutexW(None, False, "Local\\DirectKinectAppRunning")
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="DirectKinect Virtual Kinect v1 Emulator")
    parser.add_argument("--https-port", type=int, default=None, help="Override Phone Camera HTTPS port")
    args = parser.parse_args()

    running_mutex = _acquire_running_mutex()

    cfg = AppConfig.load()
    if args.https_port:
        cfg.https_port = args.https_port

    # Keep %LOCALAPPDATA%\DirectKinect\autolaunch.ini synced with current executable path
    try:
        sync_autolaunch_ini(cfg.auto_launch_with_game)
    except Exception:
        pass

    # Start engine FIRST so DirectKinect claims the PC webcam and signals
    # Local\DirectKinectCameraReady before importing heavy UI/TLS/server modules!
    engine = DirectKinectEngine(cfg)
    engine.start()

    from directkinect.desktop_ui import DirectKinectWindow
    from directkinect.net_tls import discover_lan_ips, ensure_tls_cert
    from directkinect.server import PhoneCameraServer

    lan_ips = discover_lan_ips()
    ip_list = [x["ip"] for x in lan_ips]
    cert_path, key_path = ensure_tls_cert(ip_list)

    phone_server = PhoneCameraServer(
        engine=engine,
        port=cfg.https_port,
        cert_path=str(cert_path),
        key_path=str(key_path),
    )
    phone_server.start()

    try:
        app = DirectKinectWindow(engine=engine, phone_server=phone_server, lan_ips=lan_ips)
        app.mainloop()
    finally:
        phone_server.stop()
        engine.stop()
        if running_mutex:
            try:
                ctypes.windll.kernel32.CloseHandle(running_mutex)
            except Exception:
                pass


if __name__ == "__main__":
    main()
