const $ = (id) => document.getElementById(id);

const video = $("video");
const canvas = $("capture-canvas");
const ctx = canvas.getContext("2d", { alpha: false, desynchronized: true });
const viewport = $("viewport");
const statusChip = $("status-chip");
const statusText = $("status-text");
const fpsChip = $("fps-chip");
const btnStart = $("btn-start");
const selLens = $("sel-lens");
const selQuality = $("sel-quality");
const zoomRow = $("zoom-row");
const rngZoom = $("rng-zoom");
const zoomVal = $("zoom-val");
const metaLine = $("meta-line");
const errBox = $("err-box");

let stream = null;
let ws = null;
let streaming = false;
let facingMode = "user";
let cameras = [];
let currentDeviceId = localStorage.getItem("dk_lens_id") || "";
let wakeLock = null;
let inFlight = 0;
let lastFrameSentAt = 0;
let lastAckAt = 0;
let lastPayloadKB = 0;
let vfcHandle = null;
let rafHandle = null;

// Detect browser WebP encoding support (35-45% smaller than JPEG at equal quality on Android Chrome!)
const ENCODE_MIME = (() => {
  try {
    const c = document.createElement("canvas");
    c.width = 4;
    c.height = 4;
    if (c.toDataURL("image/webp").startsWith("data:image/webp")) {
      return "image/webp";
    }
  } catch {}
  return "image/jpeg";
})();

// Presets: capture full uncropped 1280x720 sensor FOV, then compress tightly before Wi-Fi send!
// BlazePose Heavy neural net input is 256x256, so 384px gives 1.5x headroom at ~6 KB/frame!
const QUALITY_PRESETS = {
  turbo60:    { sendW: 384, q: 0.50, targetFps: 60, capW: 1280, capH: 720, capFps: 60 },
  fast30:     { sendW: 416, q: 0.55, targetFps: 30, capW: 1280, capH: 720, capFps: 30 },
  balanced30: { sendW: 480, q: 0.64, targetFps: 30, capW: 1280, capH: 720, capFps: 30 },
  sharp30:    { sendW: 640, q: 0.74, targetFps: 30, capW: 1280, capH: 720, capFps: 30 },
};

const savedQuality = localStorage.getItem("dk_quality");
if (savedQuality && QUALITY_PRESETS[savedQuality]) {
  selQuality.value = savedQuality;
}

function getPreset() {
  return QUALITY_PRESETS[selQuality.value] || QUALITY_PRESETS.turbo60;
}

function showError(msg) {
  if (!msg) {
    errBox.classList.remove("visible");
    errBox.textContent = "";
    return;
  }
  errBox.textContent = msg;
  errBox.classList.add("visible");
}

function setVisualState(state, label) {
  viewport.classList.remove("searching", "tracked", "error");
  statusChip.classList.remove("searching", "tracked", "error");
  if (state) {
    viewport.classList.add(state);
    statusChip.classList.add(state);
  }
  statusText.textContent = label;
  $("dim-status").textContent = label.toUpperCase();
  $("dim-status").style.color = state === "tracked" ? "#22c55e" : (state === "error" ? "#ef4444" : "#f59e0b");
}

async function requestWakeLock() {
  try {
    if ("wakeLock" in navigator) {
      wakeLock = await navigator.wakeLock.request("screen");
    }
  } catch {}
}

async function releaseWakeLock() {
  try {
    if (wakeLock) {
      await wakeLock.release();
      wakeLock = null;
    }
  } catch {}
}

function inferFacing(label) {
  const low = (label || "").toLowerCase();
  if (low.includes("front") || low.includes("user") || low.includes("selfie")) return "user";
  if (low.includes("back") || low.includes("rear") || low.includes("environment")) return "environment";
  return "unknown";
}

function scoreWideLens(cam) {
  const low = (cam.label || "").toLowerCase();
  let s = 0;
  if (low.includes("ultra") || low.includes("0.5") || low.includes("0.6")) s += 35;
  if (low.includes("wide") && !low.includes("tele")) s += 20;
  if (/\b0\b/.test(low) || low.includes("camera2 0") || low.includes("camera 0")) s += 15;
  if (low.includes("tele") || low.includes("zoom") || low.includes("3x") || low.includes("5x") || low.includes("periscope")) s -= 40;
  if (low.includes("macro") || low.includes("depth") || low.includes("tof") || low.includes("ir")) s -= 50;
  return s;
}

function friendlyLensName(dev, idx) {
  const raw = (dev.label || "").trim();
  if (!raw) return `Camera Lens #${idx + 1}`;
  const m = raw.match(/camera2?\s+(\d+),\s*facing\s+(\w+)/i);
  if (m) {
    const idNum = m[1];
    const side = m[2].toLowerCase() === "front" ? "Front" : "Back";
    const hint = (side === "Back" && idNum === "0") ? " (Main)" : "";
    return `${side} Lens #${idNum}${hint}`;
  }
  return raw;
}

async function refreshCameraList(activeTrack) {
  try {
    const all = await navigator.mediaDevices.enumerateDevices();
    const vids = all.filter((d) => d.kind === "videoinput");
    cameras = vids.map((d, i) => ({
      deviceId: d.deviceId,
      label: d.label || `Camera ${i + 1}`,
      displayName: friendlyLensName(d, i),
      facing: inferFacing(d.label),
    }));

    const settings = activeTrack?.getSettings?.() || {};
    const activeId = settings.deviceId || currentDeviceId;
    if (activeId) {
      currentDeviceId = activeId;
      localStorage.setItem("dk_lens_id", activeId);
    }

    selLens.innerHTML = "";
    cameras.forEach((c, i) => {
      const opt = document.createElement("option");
      opt.value = c.deviceId;
      opt.textContent = `${i + 1}/${cameras.length}: ${c.displayName}`;
      if (c.deviceId === currentDeviceId) opt.selected = true;
      selLens.appendChild(opt);
    });

    const activeCam = cameras.find((c) => c.deviceId === currentDeviceId);
    if (activeCam && activeCam.facing !== "unknown") {
      facingMode = activeCam.facing;
    }

    const fmt = ENCODE_MIME === "image/webp" ? "WebP" : "JPEG";
    const w = settings.width || 0;
    const h = settings.height || 0;
    const fps = settings.frameRate ? Math.round(settings.frameRate) : 0;
    const caps = activeTrack?.getCapabilities?.() || {};
    const zInfo = caps.zoom ? ` · zoom ${Number(caps.zoom.min).toFixed(1)}-${Number(caps.zoom.max).toFixed(1)}x` : "";
    metaLine.textContent = `${cameras.length} lens(es) · ${w}x${h}@${fps}fps · ${fmt}${zInfo}`;

    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({
        type: "cameras",
        active: activeCam ? activeCam.displayName : "",
        count: cameras.length,
      }));
    }
  } catch {}
}

async function configureZoom(track) {
  zoomRow.classList.remove("visible");
  if (!track || typeof track.getCapabilities !== "function") return;
  try {
    // Brief wait so Android Camera2 HAL finishes publishing zoom bounds
    await new Promise((r) => setTimeout(r, 120));
    const caps = track.getCapabilities();
    if (!caps || !caps.zoom) return;
    const zMin = Number(caps.zoom.min ?? 1);
    const zMax = Number(caps.zoom.max ?? 1);
    const zStep = Number(caps.zoom.step ?? 0.1);
    if (zMax <= zMin) return;

    rngZoom.min = String(zMin);
    rngZoom.max = String(Math.min(zMax, 4.0));
    rngZoom.step = String(Math.max(0.05, zStep));

    // Try both standard & advanced constraints to force widest FOV (e.g. 0.5x ultrawide!)
    let applied = false;
    try {
      await track.applyConstraints({ zoom: zMin });
      applied = true;
    } catch {}
    if (!applied) {
      try {
        await track.applyConstraints({ advanced: [{ zoom: zMin }] });
      } catch {}
    }

    rngZoom.value = String(zMin);
    zoomVal.textContent = `${zMin.toFixed(1)}x`;
    zoomRow.classList.add("visible");
  } catch {}
}

async function openCamera(requestedDeviceId = "") {
  showError("");
  if (stream) {
    stream.getTracks().forEach((t) => t.stop());
    stream = null;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showError("Camera API blocked. Make sure you opened the https:// URL and accepted the local certificate.");
    setVisualState("error", "HTTPS Required");
    return false;
  }

  const preset = getPreset();

  // Request full uncropped 1280x720 sensor readout (resizeMode: "none" avoids VGA center crop!)
  // If 60fps isn't supported on a given lens (e.g. ultrawide), fall back smoothly to 30fps.
  async function tryOpen(fpsIdeal, useResizeNone) {
    const vc = {
      width: { ideal: preset.capW },
      height: { ideal: preset.capH },
      frameRate: { ideal: fpsIdeal },
    };
    if (useResizeNone) vc.resizeMode = "none";
    if (requestedDeviceId) {
      vc.deviceId = { exact: requestedDeviceId };
    } else {
      vc.facingMode = { ideal: facingMode };
    }
    return navigator.mediaDevices.getUserMedia({ audio: false, video: vc });
  }

  try {
    try {
      stream = await tryOpen(preset.capFps, true);
    } catch {
      try {
        stream = await tryOpen(preset.capFps, false);
      } catch {
        stream = await tryOpen(30, false);
      }
    }
  } catch (err) {
    if (requestedDeviceId) {
      currentDeviceId = "";
      localStorage.removeItem("dk_lens_id");
      return openCamera("");
    }
    showError(`Camera error: ${err.message || err}`);
    setVisualState("error", "Camera Denied");
    return false;
  }

  const track = stream.getVideoTracks()[0];
  await configureZoom(track);
  await refreshCameraList(track);

  const trackFacing = track?.getSettings?.().facingMode || facingMode;
  video.classList.toggle("mirrored", trackFacing === "user");
  video.srcObject = stream;
  await video.play();
  return true;
}

function connectWebSocket() {
  return new Promise((resolve, reject) => {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/phone`;
    ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      inFlight = 0;
      lastAckAt = performance.now();
      const ua = navigator.userAgent || "Phone";
      const dev = /iPhone|iPad/i.test(ua) ? "iPhone" : (/Android/i.test(ua) ? "Android" : "Mobile");
      const activeCam = cameras.find((c) => c.deviceId === currentDeviceId);
      ws.send(JSON.stringify({
        type: "hello",
        device: activeCam ? `${dev} · ${activeCam.displayName}` : dev,
      }));
      resolve();
    };

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.ack !== undefined) {
          inFlight = Math.max(0, inFlight - 1);
          lastAckAt = performance.now();
          fpsChip.textContent = `${Number(msg.fps || 0).toFixed(0)} fps · ${lastPayloadKB.toFixed(0)} KB`;
          if (msg.tracked) {
            setVisualState("tracked", `Tracked (${Math.round((msg.conf || 0) * 100)}%)`);
          } else {
            setVisualState("searching", "Step Into Frame");
          }
        } else if (msg.cmd === "flip_camera") {
          flipFrontBack();
        } else if (msg.cmd === "next_lens") {
          cycleNextLens();
        }
      } catch {}
    };

    ws.onerror = () => reject(new Error("WebSocket connection failed"));

    ws.onclose = () => {
      if (streaming) {
        setVisualState("error", "Disconnected - Reconnecting...");
        setTimeout(() => {
          if (streaming) connectWebSocket().catch(() => {});
        }, 1000);
      }
    };
  });
}

function scheduleNextFrame() {
  if (!streaming) return;
  if (typeof video.requestVideoFrameCallback === "function") {
    vfcHandle = video.requestVideoFrameCallback(() => {
      encodeAndSend();
      scheduleNextFrame();
    });
  } else {
    rafHandle = requestAnimationFrame(() => {
      encodeAndSend();
      scheduleNextFrame();
    });
  }
}

function encodeAndSend() {
  if (!streaming) return;
  const preset = getPreset();
  const minInterval = (1000 / preset.targetFps) * 0.85;
  const now = performance.now();

  // Safety release if an ack is ever delayed >180ms so stream never stalls
  if (inFlight >= 2 && (now - lastAckAt) > 180) {
    inFlight = 0;
  }

  if (
    !ws ||
    ws.readyState !== WebSocket.OPEN ||
    video.readyState < 2 ||
    video.videoWidth === 0 ||
    inFlight >= 2 ||
    ws.bufferedAmount > 48000 ||
    now - lastFrameSentAt < minInterval
  ) {
    return;
  }

  const vw = video.videoWidth;
  const vh = video.videoHeight;
  const scale = Math.min(1, preset.sendW / Math.max(vw, vh));
  const cw = Math.max(160, Math.round(vw * scale));
  const ch = Math.max(120, Math.round(vh * scale));

  if (canvas.width !== cw || canvas.height !== ch) {
    canvas.width = cw;
    canvas.height = ch;
  }

  ctx.drawImage(video, 0, 0, cw, ch);
  lastFrameSentAt = now;
  inFlight += 1;

  canvas.toBlob(
    (blob) => {
      if (!blob || !ws || ws.readyState !== WebSocket.OPEN) {
        inFlight = Math.max(0, inFlight - 1);
        return;
      }
      lastPayloadKB = blob.size / 1024;
      blob.arrayBuffer().then((buf) => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(buf);
        } else {
          inFlight = Math.max(0, inFlight - 1);
        }
      }).catch(() => {
        inFlight = Math.max(0, inFlight - 1);
      });
    },
    ENCODE_MIME,
    preset.q
  );
}

async function startStreaming() {
  btnStart.disabled = true;
  setVisualState("searching", "Starting Camera...");
  const camOk = await openCamera(currentDeviceId);
  if (!camOk) {
    btnStart.disabled = false;
    return;
  }

  try {
    setVisualState("searching", "Connecting to PC...");
    await connectWebSocket();
  } catch {
    showError("Could not connect to PC WebSocket. Ensure phone and PC are on the same Wi-Fi.");
    setVisualState("error", "Connection Failed");
    btnStart.disabled = false;
    return;
  }

  streaming = true;
  await requestWakeLock();
  btnStart.disabled = false;
  btnStart.textContent = "Stop Camera";
  btnStart.classList.add("streaming");
  setVisualState("searching", "Streaming - Step Into Frame");
  scheduleNextFrame();
}

function stopStreaming() {
  streaming = false;
  if (vfcHandle !== null && typeof video.cancelVideoFrameCallback === "function") {
    try { video.cancelVideoFrameCallback(vfcHandle); } catch {}
    vfcHandle = null;
  }
  if (rafHandle !== null) {
    cancelAnimationFrame(rafHandle);
    rafHandle = null;
  }
  if (ws) {
    try { ws.close(); } catch {}
    ws = null;
  }
  if (stream) {
    stream.getTracks().forEach((t) => t.stop());
    stream = null;
  }
  video.srcObject = null;
  releaseWakeLock();
  btnStart.textContent = "Start Kinect Camera";
  btnStart.classList.remove("streaming");
  fpsChip.textContent = "0 fps · 0 KB";
  setVisualState("", "Stopped");
}

async function flipFrontBack() {
  const targetFacing = facingMode === "user" ? "environment" : "user";
  facingMode = targetFacing;

  const candidates = cameras.filter((c) => c.facing === targetFacing);
  if (candidates.length > 0) {
    candidates.sort((a, b) => scoreWideLens(b) - scoreWideLens(a));
    await openCamera(candidates[0].deviceId);
    return;
  }
  await openCamera("");
}

async function cycleNextLens() {
  if (cameras.length <= 1) {
    await flipFrontBack();
    return;
  }
  const idx = cameras.findIndex((c) => c.deviceId === currentDeviceId);
  const next = cameras[(idx + 1) % cameras.length];
  await openCamera(next.deviceId);
}

btnStart.addEventListener("click", () => {
  if (streaming) stopStreaming();
  else startStreaming();
});

$("btn-flip").addEventListener("click", flipFrontBack);
$("btn-next-lens").addEventListener("click", cycleNextLens);

selLens.addEventListener("change", async (e) => {
  const devId = e.target.value;
  if (devId) await openCamera(devId);
});

selQuality.addEventListener("change", async () => {
  localStorage.setItem("dk_quality", selQuality.value);
  // Re-open active camera so 60fps <-> 30fps hardware frameRate constraint takes effect immediately
  if (streaming || stream) {
    await openCamera(currentDeviceId);
  }
});

rngZoom.addEventListener("input", async (e) => {
  const val = Number(e.target.value);
  zoomVal.textContent = `${val.toFixed(1)}x`;
  const track = stream?.getVideoTracks?.()[0];
  if (track) {
    try {
      await track.applyConstraints({ zoom: val });
    } catch {
      try {
        await track.applyConstraints({ advanced: [{ zoom: val }] });
      } catch {}
    }
  }
});

$("btn-dim").addEventListener("click", () => $("dim-overlay").classList.add("visible"));
$("dim-overlay").addEventListener("click", () => $("dim-overlay").classList.remove("visible"));

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && streaming) requestWakeLock();
});
