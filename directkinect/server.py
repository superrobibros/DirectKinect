"""Lightweight background HTTPS server strictly for the Wi-Fi Phone Camera web app."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .camera_manager import DirectKinectEngine
from .config import BUNDLE_DIR

STATIC_DIR = BUNDLE_DIR / "directkinect" / "static"


class PhoneCameraServer:
    """Runs an HTTPS FastAPI/WebSocket server on a daemon thread for Wi-Fi phone camera streaming."""

    def __init__(self, engine: DirectKinectEngine, port: int, cert_path: str, key_path: str) -> None:
        self.engine = engine
        self.port = port
        self.cert_path = cert_path
        self.key_path = key_path

        self._app = self._build_app()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self._active_ws: Optional[WebSocket] = None
        self._ws_lock = threading.Lock()
        self.listening: bool = False
        self.startup_error: str = ""

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="DirectKinect Phone Bridge", docs_url=None, redoc_url=None)
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/")
        async def root():
            return RedirectResponse(url="/phone")

        @app.get("/phone")
        async def phone_page():
            return FileResponse(STATIC_DIR / "phone.html")

        @app.websocket("/ws/phone")
        async def ws_phone(websocket: WebSocket):
            await websocket.accept()
            client_host = websocket.client.host if websocket.client else "Phone"
            with self._ws_lock:
                self._active_ws = websocket
            self.engine.set_phone_connected(True, client_host)

            frame_counter = 0
            try:
                while True:
                    msg = await websocket.receive()
                    if msg["type"] == "websocket.disconnect":
                        break

                    if msg.get("bytes"):
                        data: bytes = msg["bytes"]
                        if self.engine.config.source != "phone":
                            self.engine.update_config({"source": "phone"})
                        # O(1) raw-bytes handoff (no threadpool or wasted decode on dropped frames!)
                        ok = self.engine.push_phone_jpeg(data)
                        frame_counter += 1
                        ack = self.engine.get_phone_ack_snapshot()
                        await websocket.send_text(json.dumps({
                            "ack": frame_counter,
                            "ok": ok,
                            "tracked": ack["tracked"],
                            "fps": ack["fps"],
                            "conf": ack["conf"],
                            "inf_ms": ack["inf_ms"],
                            "client_connected": ack["client_connected"],
                        }))
                    elif msg.get("text"):
                        try:
                            meta = json.loads(msg["text"])
                            if meta.get("type") == "hello":
                                label = str(meta.get("device") or client_host)[:48]
                                self.engine.set_phone_connected(True, label)
                                await websocket.send_text(json.dumps({"hello": "ok"}))
                            elif meta.get("type") == "cameras":
                                active_lens = str(meta.get("active") or "")[:40]
                                cnt = int(meta.get("count") or 0)
                                if active_lens:
                                    label = f"{active_lens} ({cnt} lenses)" if cnt > 1 else active_lens
                                    self.engine.set_phone_connected(True, label)
                        except Exception:
                            pass
            except WebSocketDisconnect:
                pass
            except Exception:
                pass
            finally:
                with self._ws_lock:
                    if self._active_ws is websocket:
                        self._active_ws = None
                self.engine.set_phone_connected(False)

        return app

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="DirectKinectPhoneHTTPS", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            cfg = uvicorn.Config(
                self._app,
                host="0.0.0.0",
                port=self.port,
                ssl_certfile=self.cert_path,
                ssl_keyfile=self.key_path,
                log_config=None,
                log_level="error",
                access_log=False,
            )
            server = uvicorn.Server(cfg)
            server.install_signal_handlers = lambda: None
            self._server = server

            async def _serve_and_mark():
                async def _watch_started():
                    for _ in range(100):
                        if server.started:
                            self.listening = True
                            return
                        await asyncio.sleep(0.05)
                watcher = asyncio.create_task(_watch_started())
                try:
                    await server.serve()
                finally:
                    watcher.cancel()
                    self.listening = False

            loop.run_until_complete(_serve_and_mark())
        except Exception as exc:
            self.listening = False
            self.startup_error = str(exc)

    def send_phone_command(self, cmd: str, value=None) -> bool:
        with self._ws_lock:
            ws = self._active_ws
        if ws is None or self._loop is None:
            return False
        payload = json.dumps({"cmd": cmd, "value": value})
        try:
            fut = asyncio.run_coroutine_threadsafe(ws.send_text(payload), self._loop)
            fut.result(timeout=1.0)
            return True
        except Exception:
            return False

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
