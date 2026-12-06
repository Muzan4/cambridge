"""
main.py — CamBridge server, OpenCV frame processor, and pyvirtualcam output.

Runs an offline HTTPS + WebSocket server (FastAPI/Uvicorn) in a background thread
and feeds decoded phone camera frames into a Windows virtual webcam (OBS Virtual Camera)
on the main thread with a live OpenCV preview and keyboard controls.
"""

from collections import deque
from pathlib import Path
import secrets
import socket
import threading
import time

import cv2
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
import numpy as np
import pyvirtualcam
import qrcode
import uvicorn

from cert_gen import ensure_certificates

# Virtual camera output configuration
OUTPUT_WIDTH = 1280
OUTPUT_HEIGHT = 720
OUTPUT_FPS = 30
SERVER_PORT = 8443
FRAME_TIMEOUT_SEC = 2.0

BASE_DIR = Path(__file__).resolve().parent
STATIC_INDEX = BASE_DIR / "static" / "index.html"
CERT_PATH = BASE_DIR / "cert.pem"
KEY_PATH = BASE_DIR / "key.pem"

# Generate a fresh 4-digit session PIN on every launch
SESSION_PIN = f"{secrets.randbelow(10000):04d}"


def get_lan_ip() -> str:
    """Detect the laptop's local LAN IPv4 address completely offline."""
    try:
        # UDP connect() queries the OS routing table without sending any packets
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass

    return "127.0.0.1"


def print_qr_banner(url: str, pin: str) -> None:
    """Print pairing URL, PIN, and a scannable ASCII QR code to the terminal."""
    print("\n" + "=" * 58)
    print("  CamBridge — Offline Wi-Fi Virtual Webcam")
    print("=" * 58)
    print(f"  Pairing URL : {url}")
    print(f"  Session PIN : {pin}")
    print("  Controls    : [m] Mirror/Flip  |  [q] Quit")
    print("-" * 58)

    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.make(fit=True)
    qr.print_ascii(invert=True)
    print("=" * 58 + "\n")


def resize_and_pad(frame: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    """Resize frame to fit target dimensions while preserving aspect ratio (letterbox)."""
    src_h, src_w = frame.shape[:2]
    if src_w == target_w and src_h == target_h:
        return frame

    scale = min(target_w / src_w, target_h / src_h)
    new_w = max(1, int(src_w * scale))
    new_h = max(1, int(src_h * scale))

    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = cv2.resize(frame, (new_w, new_h), interpolation=interp)

    canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    x_offset = (target_w - new_w) // 2
    y_offset = (target_h - new_h) // 2
    canvas[y_offset : y_offset + new_h, x_offset : x_offset + new_w] = resized
    return canvas


def make_placeholder_frame(width: int, height: int, url: str, pin: str) -> np.ndarray:
    """Create a dark placeholder frame shown while waiting for a phone connection."""
    frame = np.full((height, width, 3), (30, 23, 15), dtype=np.uint8)  # Dark slate (BGR)

    title = "CamBridge - Waiting for Phone Connection..."
    subtitle = f"Open {url.split('?')[0]}  |  PIN: {pin}"

    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, _), _ = cv2.getTextSize(title, font, 1.0, 2)
    (sw, _), _ = cv2.getTextSize(subtitle, font, 0.7, 1)

    cv2.putText(
        frame,
        title,
        ((width - tw) // 2, height // 2 - 15),
        font,
        1.0,
        (248, 250, 252),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        frame,
        subtitle,
        ((width - sw) // 2, height // 2 + 30),
        font,
        0.7,
        (148, 163, 184),
        1,
        cv2.LINE_AA,
    )
    return frame


class FrameState:
    """Thread-safe container for the latest decoded phone frame and stream telemetry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._last_rx_time: float = 0.0
        self._connected: bool = False
        self._src_resolution: tuple[int, int] = (0, 0)
        self._rx_timestamps: deque[float] = deque(maxlen=60)

    def set_connected(self, connected: bool) -> None:
        with self._lock:
            self._connected = connected
            if not connected:
                self._latest_frame = None
                self._rx_timestamps.clear()

    def update_frame(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        with self._lock:
            self._latest_frame = frame
            self._last_rx_time = now
            self._connected = True
            self._src_resolution = (frame.shape[1], frame.shape[0])
            self._rx_timestamps.append(now)

    def get_snapshot(self) -> tuple[np.ndarray | None, bool, float, tuple[int, int]]:
        """Return (latest_frame, is_active, rx_fps, src_resolution)."""
        now = time.monotonic()
        with self._lock:
            is_active = (
                self._connected
                and self._latest_frame is not None
                and (now - self._last_rx_time) <= FRAME_TIMEOUT_SEC
            )
            # Count frames received in the last 1.0 second
            cutoff = now - 1.0
            while self._rx_timestamps and self._rx_timestamps[0] < cutoff:
                self._rx_timestamps.popleft()
            rx_fps = float(len(self._rx_timestamps))
            frame = self._latest_frame if is_active else None
            return frame, is_active, rx_fps, self._src_resolution


frame_state = FrameState()
app = FastAPI(title="CamBridge")


@app.get("/")
async def index() -> FileResponse:
    """Serve the single-file mobile camera UI."""
    return FileResponse(STATIC_INDEX)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Authenticate session PIN and receive JPEG frames from the phone."""
    provided_pin = websocket.query_params.get("pin", "")
    if not secrets.compare_digest(provided_pin, SESSION_PIN):
        print(f"[Auth] Rejected WebSocket connection with invalid PIN.")
        await websocket.close(code=1008, reason="Invalid session PIN")
        return

    await websocket.accept()
    client_ip = websocket.client.host if websocket.client else "unknown"
    print(f"[WS] Phone connected from {client_ip}")
    frame_state.set_connected(True)

    try:
        while True:
            jpeg_bytes = await websocket.receive_bytes()
            np_buf = np.frombuffer(jpeg_bytes, dtype=np.uint8)
            decoded = cv2.imdecode(np_buf, cv2.IMREAD_COLOR)
            if decoded is not None:
                frame_state.update_frame(decoded)
    except WebSocketDisconnect:
        print(f"[WS] Phone disconnected ({client_ip})")
    except Exception as exc:
        print(f"[WS] Stream error ({client_ip}): {exc}")
    finally:
        frame_state.set_connected(False)


def draw_preview_hud(
    preview: np.ndarray,
    is_active: bool,
    rx_fps: float,
    src_res: tuple[int, int],
    mirror: bool,
) -> np.ndarray:
    """Overlay status telemetry onto the local OpenCV preview window only."""
    hud = preview.copy()
    status = "CONNECTED" if is_active else "WAITING"
    color = (34, 197, 94) if is_active else (0, 165, 255)
    res_str = f"{src_res[0]}x{src_res[1]}" if is_active else "N/A"
    mirror_str = "ON" if mirror else "OFF"

    text = (
        f"Status: {status} | In: {res_str} @ {rx_fps:.0f} FPS | "
        f"Out: {OUTPUT_WIDTH}x{OUTPUT_HEIGHT} | Mirror [m]: {mirror_str} | Quit [q]"
    )

    cv2.rectangle(hud, (0, 0), (hud.shape[1], 36), (15, 23, 42), -1)
    cv2.putText(
        hud,
        text,
        (12, 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        color,
        1,
        cv2.LINE_AA,
    )
    return hud


def main() -> None:
    lan_ip = get_lan_ip()
    ensure_certificates(lan_ip, CERT_PATH, KEY_PATH)

    pairing_url = f"https://{lan_ip}:{SERVER_PORT}/?pin={SESSION_PIN}"
    print_qr_banner(pairing_url, SESSION_PIN)

    # Run Uvicorn HTTPS server in a daemon thread so OpenCV/pyvirtualcam owns the main thread
    config = uvicorn.Config(
        app=app,
        host="0.0.0.0",
        port=SERVER_PORT,
        ssl_certfile=str(CERT_PATH),
        ssl_keyfile=str(KEY_PATH),
        log_level="warning",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # Main thread handles exit

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    placeholder = make_placeholder_frame(OUTPUT_WIDTH, OUTPUT_HEIGHT, pairing_url, SESSION_PIN)
    mirror = False
    window_name = "CamBridge Preview"

    print(f"[Cam] Starting virtual webcam ({OUTPUT_WIDTH}x{OUTPUT_HEIGHT} @ {OUTPUT_FPS} FPS)...")
    try:
        # PixelFormat.BGR avoids an extra BGR->RGB conversion on every frame
        with pyvirtualcam.Camera(
            width=OUTPUT_WIDTH,
            height=OUTPUT_HEIGHT,
            fps=OUTPUT_FPS,
            fmt=pyvirtualcam.PixelFormat.BGR,
        ) as cam:
            print(f"[Cam] Virtual camera active: {cam.device}")

            while True:
                raw_frame, is_active, rx_fps, src_res = frame_state.get_snapshot()

                if raw_frame is not None:
                    out_frame = resize_and_pad(raw_frame, OUTPUT_WIDTH, OUTPUT_HEIGHT)
                    if mirror:
                        out_frame = cv2.flip(out_frame, 1)
                else:
                    out_frame = placeholder

                # Send clean frame (without HUD) to Google Meet / Zoom / Teams
                cam.send(out_frame)

                # Show scaled preview with HUD on laptop screen
                preview = cv2.resize(out_frame, (960, 540), interpolation=cv2.INTER_AREA)
                preview_hud = draw_preview_hud(preview, is_active, rx_fps, src_res, mirror)
                cv2.imshow(window_name, preview_hud)

                key = cv2.waitKey(1) & 0xFF
                if key == ord("m"):
                    mirror = not mirror
                    print(f"[UI] Mirror toggled: {'ON' if mirror else 'OFF'}")
                elif key == ord("q"):
                    print("[UI] Quitting CamBridge...")
                    break

                cam.sleep_until_next_frame()
    except KeyboardInterrupt:
        print("\n[UI] Interrupted by user.")
    finally:
        server.should_exit = True
        cv2.destroyAllWindows()
        print("[CamBridge] Shutdown complete.")


if __name__ == "__main__":
    main()
