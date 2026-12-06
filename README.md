# CamBridge

Turn a smartphone browser camera into a virtual webcam on Windows over local Wi-Fi. No mobile app, no cloud servers, and no internet connection required.

## How It Works

1. `main.py` starts a local HTTPS and WebSocket server (FastAPI + Uvicorn) on port `8443`, using a self-signed TLS certificate generated automatically by `cert_gen.py` so mobile browsers allow `getUserMedia()`.
2. A random 4-digit session PIN is generated on every launch and encoded into a terminal QR code (`https://<LAN_IP>:8443/?pin=<PIN>`).
3. Your phone's browser captures camera frames onto an offscreen canvas, compresses them as JPEG, and streams them over WebSocket with backpressure so stale frames are dropped rather than queued.
4. Python decodes each frame with OpenCV, letterboxes it to `1280x720` @ `30 FPS`, and feeds it to `pyvirtualcam` for Google Meet, Zoom, or Microsoft Teams.

## Requirements

- Windows 10/11 with Python 3.11+
- A virtual camera driver:
  - **OBS Studio** (recommended): install OBS once to register `OBS Virtual Camera`. You do not need to keep OBS open.
  - Alternatively, `Unity Video Capture` if already installed on your system.
- Phone and laptop connected to the same Wi-Fi network (or laptop connected to your phone's hotspot).

## Setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Usage

1. Start the server:
   ```powershell
   python main.py
   ```
2. Scan the QR code printed in the terminal with your phone (or open the printed `https://<LAN_IP>:8443/?pin=<PIN>` URL).
3. Accept the one-time self-signed certificate warning in your phone's browser:
   - **Android (Chrome):** Advanced -> Proceed to `<LAN_IP>` (unsafe)
   - **iOS (Safari):** Show Details -> visit this website -> Visit Website
4. Tap **Start Camera** and grant camera permission. Rotate your phone to landscape for full `1280x720` resolution.
5. In Google Meet, Zoom, or Microsoft Teams, select **OBS Virtual Camera** (or **Unity Video Capture**) as your camera.

### Controls

- **Phone UI:**
  - Switch front/back camera (`Flip`)
  - Select resolution (`480p`, `720p`, `1080p`) and adjust JPEG quality
  - Toggle phone flashlight (`Flash`, shown when supported by the back camera)
  - Keep phone screen awake during calls (`Awake`)
  - Live telemetry pill showing resolution, FPS, bitrate (Mbps), and dropped frames
- **Laptop preview window (`CamBridge Preview`):**
  - `m` — toggle horizontal mirror/flip
  - `f` — toggle `Fit` (letterbox) vs `Fill` (center-crop to remove black bars)
  - `z` — cycle digital zoom (`1.0x`, `1.25x`, `1.5x`)
  - `+` / `-` — adjust brightness (`0` to reset zoom and brightness)
  - `q` — quit cleanly

## Project Structure

```text
.
├── main.py             # FastAPI/Uvicorn server, OpenCV frame pipeline, pyvirtualcam loop
├── cert_gen.py         # Self-signed TLS certificate generator (cert.pem / key.pem)
├── requirements.txt    # Python dependencies
└── static/
    └── index.html      # Mobile browser camera UI and WebSocket streamer
```

## Troubleshooting

- **Phone cannot reach the URL ("took too long to respond"):**
  Windows Defender Firewall often blocks inbound connections on port `8443` or has a `Block` rule for `python.exe` on Public networks. Set your Wi-Fi to **Private** and allow port `8443` in an Administrator PowerShell:
  ```powershell
  New-NetFirewallRule -DisplayName "CamBridge 8443" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow
  ```
  If your router has client/AP isolation enabled (common on campus or guest Wi-Fi), connect your laptop to your phone's mobile hotspot instead.
- **Virtual camera shows a black screen in Chrome or Google Meet:**
  If you are using `Unity Video Capture` instead of `OBS Virtual Camera`, install OBS Studio so `pyvirtualcam` uses `OBS Virtual Camera`, which handles WebRTC resolution negotiation reliably.
- **Network changed (new LAN IP):**
  Delete `cert.pem` and `key.pem` and restart `main.py` so a fresh certificate is generated for the new IP.
