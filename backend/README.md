# Jaw AI backend (FastAPI + SQLite)

    PLC (Modbus TCP) ──read only──┐
                                  ├──> backend (PC, port 8000) ──> mobile app
    Camera + AI model ──ingest────┘

## 1. Backend start panna (Windows)
Python 3.11+ venum.

    cd backend
    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt
    copy .env.example .env

`.env` open panni `CHANGE` irukkura ellathayum maathunga (password: 8+ letters). Key generate panna:

    python -c "import secrets; print(secrets.token_hex(32))"

Run:

    uvicorn app:app --host 0.0.0.0 --port 8000

`SOURCE=sim` na **test values** varum (camera-la "SIM" nu kaattum). Idhu real plant data illa.

## 2. App-a connect panna
1. PC IP paarunga: `ipconfig` > IPv4 Address (e.g. 192.168.1.20). PC-yum phone-um **ore Wi-Fi**.
2. Project root-la `.env.local` file create pannunga:

       VITE_API_URL=http://192.168.1.20:8000

3. `npm ci` apparam `npm run sync`, Android Studio-la **debug** build run pannunga.
4. `.env`-la kudutha username / password-la login pannunga.

Connect aagalana: Windows Firewall-la port 8000 (Private network) allow pannunga. Phone browser-la `http://192.168.1.20:8000/docs` open aaganum.

Browser-la test panna (`npm run dev`): `.env.local`-la `VITE_API_URL=http://localhost:8000`.

## 3. Real PLC (`SOURCE=modbus`)
`modbus_map.example.json`-a `modbus_map.json` nu copy panni, unga PLC register address podunga. `.env`-la `MODBUS_HOST` podunga. Backend **read mattum** pannum.

| Name | Artham |
|---|---|
| running | 1 = crusher odudhu |
| hz | feeder VFD frequency |
| amps | motor current |
| auto | 1 = Auto, 0 = Manual |
| tonnes_total | belt weigher total (koodite pogum number) |

Server cloud-la irundhaa `SOURCE=push` use pannunga (`pc_sender.py` PLC-a plant PC-la padikkum).

## 4. Camera + AI model (plant PC)
`pc_sender.py` PLC + camera + AI-a ore WebSocket-la server-ku anuppum. Steps: [deploy/README.md](deploy/README.md) (4. Real data). `SOURCE=sim`-la idhu connect aagaadhu.

## Cloud
- AWS Lambda: [lambda/README.md](lambda/README.md)
- AWS EC2: [deploy/README.md](deploy/README.md)

## API
| Method | Path | Yaaru |
|---|---|---|
| POST | /api/auth/login | ellarum |
| GET | /api/live, /api/reports, /api/camera/frame | login pannavanga |
| PUT | /api/settings | admin |
| POST | /api/ingest/ai, /frame, /plc | `X-Ingest-Key` (simple scripts-ku) |
| WebSocket | /ws/pc | PC sender, `X-Ingest-Key` header |
| WebSocket | /ws/app | phone app, first message `{"token": ...}` |

## Theriya vendiyadhu
- Alerts, downtime, runtime, stops ellam backend **run aagumbodhu mattum** record aagum.
- Downtime shift time-kulla mattum (`SHIFT_START_HOUR` – `SHIFT_END_HOUR`).
- Downtime reason oru estimate: nikkum bodhu AI / current paatha nilai-ya vachu.
- Settings limits app alert-ku mattum; PLC-ku pogaadhu.
- Plant Wi-Fi-kulla `http` test-ku OK. Play Store release / internet-ku **HTTPS** venum. Port 8000-a internet-ku open pannaadheenga.
- `.env`, `jaw.db` GitHub-ku pogaadhu (repo public).

Test: `pip install httpx` apparam `python test_backend.py`
