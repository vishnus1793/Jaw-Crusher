# Jaw Crusher Monitor

Edge monitoring for jaw crushers. The system uses a camera and a YOLO model to classify crusher feed, records machine data locally, and provides a web dashboard and Android app. Optional VFD control uses Modbus RTU.

## Requirements

- Python 3.11+
- IP camera with RTSP
- YOLO model weights at `weights/best.pt`
- Optional: Raspberry Pi and compatible Modbus VFD

## Setup

```bash
git clone https://github.com/vishnus1793/Jaw-Crusher-Monitor.git
cd Jaw-Crusher-Monitor
pip install -r requirements.txt
```

Create a `.env` file in the project root:

```dotenv
RTSP_URL=rtsp://<user>:<password>@<camera-ip>:<port>/<stream>
AUTH_PASS=<choose-a-password>
```

Set `VFD_ENABLED=true` and configure the VFD connection in `.env` only if you want VFD control.

## Run

```bash
python3 main.py
```

Open `http://localhost:8000` for the dashboard. The health endpoint is at `/health`.

## Live telemetry over the LAN

The monitor streams live telemetry as JSON over `/ws/camera`. Run the monitor on
the crusher computer, then connect a device on the same trusted LAN using that
computer's LAN IP address:

```bash
python3 telemetry_subscriber.py --url ws://192.168.1.50:8000/ws/camera
```

Replace `192.168.1.50` with the crusher computer's LAN IP. The subscriber prints
one JSON object per line and reconnects automatically if the connection drops.
You can also set `CRUSHER_WS_URL` instead of passing `--url`.

The WebSocket currently has no authentication. Keep it on a trusted LAN and do
not expose port 8000 directly to the internet. For a future EC2 deployment, point
`CRUSHER_WS_URL` at the reachable `wss://` endpoint (for example,
`wss://monitor.example.com/ws/camera`) and configure TLS and authentication at
the server or reverse proxy before exposing telemetry publicly.

## Tests

```bash
pytest
```

## License

MIT
