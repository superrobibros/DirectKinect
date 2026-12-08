"""DirectKinect - Lightweight Native Windows Desktop App + Wi-Fi Phone HTTPS Bridge."""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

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


def _consume_pending_relaunch() -> Optional[dict]:
    """Read and delete %LOCALAPPDATA%\\DirectKinect\\pending_relaunch.txt written by Kinect10.dll."""
    try:
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        pending_path = Path(local_app_data) / "DirectKinect" / "pending_relaunch.txt"
        if not pending_path.is_file():
            return None
        raw = pending_path.read_text(encoding="utf-16")
        try:
            pending_path.unlink()
        except Exception:
            pass
        info: dict = {}
        for line in raw.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
        if not info.get("exe"):
            return None
        return info
    except Exception:
        return None


def _wait_for_pid_exit(pid: int, timeout_ms: int = 5000) -> None:
    """Wait until the handed-off game process has exited so its webcam handle is 100% released."""
    if pid <= 0:
        return
    try:
        SYNCHRONIZE = 0x00100000
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_bool

        h = k32.OpenProcess(SYNCHRONIZE, False, pid)
        if h:
            try:
                k32.WaitForSingleObject(h, timeout_ms)
            finally:
                k32.CloseHandle(h)
        # Brief settle so Windows Media Foundation Frame Server finishes closing the USB webcam
        time.sleep(0.25)
    except Exception:
        time.sleep(0.4)


def _relaunch_game(info: dict) -> bool:
    """Launch the handed-off game now that DirectKinect is fully initialized and owns the camera."""
    try:
        exe = info.get("exe", "")
        cmdline = info.get("cmdline", "") or f'"{exe}"'
        cwd = info.get("cwd", "") or str(Path(exe).parent)
        if not exe or not Path(exe).is_file():
            return False
        env = dict(os.environ)
        env["DIRECTKINECT_RELAUNCHED"] = "1"
        creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            cmdline,
            executable=exe,
            cwd=cwd if Path(cwd).is_dir() else None,
            env=env,
            close_fds=True,
            creationflags=creation_flags,
        )
        return True
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="DirectKinect Virtual Kinect v1 Emulator")
    parser.add_argument("--https-port", type=int, default=None, help="Override Phone Camera HTTPS port")
    parser.add_argument(
        "--relaunch-game",
        action="store_true",
        help="Internal flag used by Kinect10.dll auto-start handoff",
    )
    args = parser.parse_args()

    running_mutex = _acquire_running_mutex()

    pending_game = _consume_pending_relaunch() if args.relaunch_game else None
    if pending_game is not None:
        try:
            old_pid = int(pending_game.get("pid", "0") or "0")
        except ValueError:
            old_pid = 0
        _wait_for_pid_exit(old_pid, timeout_ms=5000)

    cfg = AppConfig.load()
    if args.https_port:
        cfg.https_port = args.https_port

    # Keep %LOCALAPPDATA%\DirectKinect\autolaunch.ini synced with current executable path
    try:
        sync_autolaunch_ini(cfg.auto_launch_with_game)
    except Exception:
        pass

    # Start engine FIRST so DirectKinect claims the PC webcam and loads the pose model
    # BEFORE relaunching the game (so the game can never steal the webcam!)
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
        if pending_game is not None:
            # Wait briefly until DirectKinect's first live frame is published (in webcam mode),
            # then relaunch Legacy Lab cleanly with DIRECTKINECT_RELAUNCHED=1!
            def _launch_when_ready(deadline: float = time.monotonic() + 4.0) -> None:
                st = engine.get_status()
                ready = (
                    cfg.source != "webcam"
                    or (st.get("source_active") and st.get("frames_published", 0) >= 1)
                    or time.monotonic() >= deadline
                )
                if not ready:
                    app.after(100, lambda: _launch_when_ready(deadline))
                    return
                if _relaunch_game(pending_game):
                    try:
                        app._toast("DirectKinect ready — launching Legacy Lab!")
                    except Exception:
                        pass

            app.after(150, _launch_when_ready)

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
