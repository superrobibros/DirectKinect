# DirectKinect

A lightweight native Windows **virtual Kinect v1 (`Kinect10.dll`)** emulator powered by your **PC webcam** or your **phone's camera over local Wi-Fi** — built for full-body rhythm dance games (including Legacy Lab).

## Highlights
- **Native Windows Desktop App**: Lightweight, vibrant dancefloor-inspired UI (`CustomTkinter`) with live 30+ FPS skeleton & glow-silhouette preview, center-stage position bar, and real-time tuning.
- **GPU-Accelerated Heavy Pose Tracking**: Uses **DirectML GPU** (`onnxruntime-directml`) for **BlazePose Heavy** (~10 ms / ~97 FPS capacity on an RTX 3050 GPU — works on NVIDIA, AMD, and Intel Windows GPUs with zero CUDA setup!), plus fast **Lite** and **Full** MediaPipe models.
- **60 FPS Wi-Fi Phone Camera Web App**: Scan the QR code inside DirectKinect from your phone on the same Wi-Fi — no mobile app install required.
  - Auto-generates a local self-signed HTTPS certificate with LAN IP SANs so iOS Safari and Android Chrome allow `getUserMedia()`.
  - **60 FPS Low-Delay Mode** with WebP/JPEG tight compression (~3–8 KB/frame), uncropped full-sensor FOV, multi-lens selector (`Front / Back`, `Next Lens`), hardware zoom slider, Screen Wake Lock, and battery-saving dim overlay.
- **Hands-Free Body Menu Control**: Navigate game menus from across the room without touching a keyboard, with built-in **Dance Mode Pause/Resume** and **game focus guard**.
- **Clean-Room x64 `Kinect10.dll` Bridge**: Open-source C++ virtual Kinect v1 sensor (`bridge/Kinect10.cpp`) outputting 20-joint 3D skeletons, 640×480 BGRA color frames, and 320×240 depth+player-index silhouettes at native 30 Hz Kinect v1 cadence, with 1-click install/update, automatic backup, restore, and optional **auto-start when the game launches** (zero background daemon overhead).

---

## Quick Start

### 1. Prerequisites
- Windows 10 / 11 (64-bit)
- Python 3.10+ (tested on Python 3.14)
- PC webcam **or** any smartphone on the same Wi-Fi network

### 2. Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Launch & Pick Your Pose Model
Double-click **`start.bat`** (opens cleanly with no console window) or run:
```powershell
.\.venv\Scripts\python.exe run.py
```
Pose models are **downloaded strictly on demand** inside the app — nothing is downloaded until you choose which model you want in **Dancefloor Calibration**:
- **Lite (~5.5 MB)**: Fastest CPU download & lowest resource usage
- **Full (~9.0 MB)**: Balanced accuracy on CPU
- **Heavy GPU (~52.6 MB)**: Highest accuracy, accelerated on Windows GPU via DirectML (~10 ms/frame)

You can also click **Remove** next to any downloaded model to reclaim disk space anytime.

### 4. Connect Your Game
1. In **Game Bridge (Kinect10.dll)**, browse to your game folder (e.g. Legacy Lab) and click **Install DirectKinect DLL** (with the game closed — any existing `Kinect10.dll` is automatically backed up).
   - Optionally toggle **Auto-start DirectKinect when game launches** so `Kinect10.dll` launches DirectKinect automatically whenever you open the game (with zero idle background process when you aren't playing).
2. Select **PC Webcam** or **Phone (Wi-Fi)**:
   - For **Phone (Wi-Fi)**, click **Firewall** once (or run `fix_firewall.bat`) to allow TCP port `8766` through Windows Defender Firewall, then scan the QR code and accept the local self-signed HTTPS warning (**Advanced → Proceed**).
3. Launch your game and dance!

---

## Hands-Free Body Menu Control

Choose between **Arrows**, **Hand Aim**, or **Air Trackpad** right inside **Body Menu Control**:

### Arrows Mode (0.5 s hold prevents accidental triggers)
| Gesture | Action | Notes |
|---|---|---|
| **Clap Hands** in front of chest | `Enter` | Edge-triggered (1 clap = 1 press) |
| **T-Pose** (both arms out to sides, 0.55 s) | `Backspace` | Back / Cancel (never collides with Clap) |
| **Extend Right / Left Arm** out (0.5 s) | `→` / `←` Arrow | Hold to keep scrolling |
| **Raise Right / Left Arm** up (0.5 s) | `↑` / `↓` Arrow | Keep the other hand down |

### Hand Aim Mode (Directional Cursor Halo)
| Gesture | Action |
|---|---|
| **Hold Out Right Hand** | Activates the floating Xbox Kinect hand cursor over the game |
| **Aim Hand Left / Right / Up / Down (0.5 s)** | Sends `←` / `→` / `↑` / `↓` Arrow Keys (repeats while aimed) |
| **Hold Hand Steady in Center (0.85 s)** or **Clap** | Sends `Enter` (Select) |
| **T-Pose** (both arms out to sides, 0.55 s) | Sends `Backspace` |

### Air Trackpad Mode (1:1 Hand-Drag Stepping + Dwell Click Anywhere!)
Feels like grabbing and sliding the song carousel or navigating a laptop trackpad in mid-air:
| Gesture | Action |
|---|---|
| **Lift Right Hand & Slide L / R / U / D** | Fires `←` / `→` / `↑` / `↓` 1:1 with every step of hand travel |
| **Hold Near Any Screen Edge** | Auto-scrolls continuously in that direction (`↓`/`↑`/`→`/`←`) |
| **Drop Hand & Re-Raise** | Clutches / repositions your hand without sending keys |
| **Hold Hand Still Anywhere (0.85 s)** or **Clap** | Sends `Enter` (Select) |
| **T-Pose** (both arms out to sides, 0.55 s) | Sends `Backspace` |

### Shared Dance Mode Controls
| Gesture / Key | Action |
|---|---|
| **Auto Dance Mode** (ON by default) | Automatically locks Dance Mode as soon as you start dancing (1.2 s right after `Enter`, or 2.0 s anytime) |
| **Both Hands Up** (head level, 0.8 s) or **`F8`** | Manually enter **Dance Mode** anytime |
| **Hold Both Hands HIGH & STILL** (above head, 2.0 s) | Safely resume Menu Control after a song (waving/dancing overhead never accidentally unlocks!) |
| Physical **`F8`** / **`Esc`** / **`Backspace`** | Instant resume Menu Control from Dance Mode |

---

## Building `Kinect10.dll` from Source
A pre-compiled x64 `bridge/Kinect10.dll` is included. To rebuild from [bridge/Kinect10.cpp](bridge/Kinect10.cpp) with Visual Studio 2022 Build Tools:
```cmd
cd bridge
build.bat
```

---

## Credits & Legal
- **Built with**: Google Antigravity & Gemini.
- **License**: Released under the [MIT License](LICENSE). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party library and model attributions.
- **Trademarks & Non-Affiliation**: DirectKinect is an independent, community-developed open-source interoperability project. It is **not affiliated with, endorsed by, or sponsored by Ubisoft Entertainment, Just Dance, Microsoft Corporation, or Kinect**. All trademarks and game names belong to their respective owners.
- **No Proprietary Assets**: This repository contains zero game files, copyrighted assets, or Microsoft SDK binaries/headers.
