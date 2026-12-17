# Backend-a AWS EC2-la podradhu

    PLC + Camera + AI ─> plant PC (pc_sender.py) ══ WebSocket (wss) ══> EC2 FastAPI ══ WebSocket (wss) ══> phone app

## Selavu (mudhalla padinga)
- Pudhu AWS account-ku $100 credit (innum $100 varai earn pannalaam). **Free plan 6 maasam illa credit theerum varai**, apparam account close aagum (upgrade panna kaasu).
- Pazhaya account irundhaa indha free plan kedaikaadhu.
- Server + public IP + disk sendhu maasam sumaar $12–15 credit-la irundhu pogum (region-a poruthu).
- Sign up-ku card venum. Billing > Budgets-la alert podunga.

## 1. Server create (AWS console)
1. Region: **Asia Pacific (Mumbai)**.
2. EC2 > Launch instance: **Ubuntu 24.04**, **t3.micro** (free eligible nu irukkuradhu), 8 GB disk.
3. Key pair create panni `.pem` file-a safe-a vainga (GitHub-ku podaadheenga).
4. Security group: SSH 22 (**My IP** mattum), HTTP 80, HTTPS 443. **8000 open panna vendaam.**
5. Elastic IP ondru allocate panni instance-ku attach pannunga (illana stop/start panna address maarum).

## 2. Setup
EC2 console > instance > **Connect** > EC2 Instance Connect (adhukku SSH rule-la AWS-oda connect IP range venum), illana unga PC-la:

    ssh -i jaw-key.pem ubuntu@<public-ip>

Server-la:

    git clone https://github.com/ADhanaseelan/jaw-ai-app.git
    bash jaw-ai-app/backend/deploy/setup-ec2.sh

Admin password ketkum. Mudivula `https://....sslip.io` address varum. Browser-la `<address>/docs` open aaganum.

## 3. App
PC-la project root `.env.local`:

    VITE_API_URL=https://<unga-address>

`npm run sync`, apparam Android Studio-la run. Ippo phone endha network-la irundhaalum data varum.

Mudhalla `SOURCE=sim` (test values). Idhu work aana apparam real data.

## 4. Real data (PC sender)
Server-la `nano jaw-ai-app/backend/.env` > `SOURCE=push` > `sudo systemctl restart jaw-ai`.

Plant PC-la (`backend` folder):

    pip install -r requirements-sender.txt
    pip install opencv-python            (camera-ku)
    pip install ultralytics              (YOLO model use panna mattum)

`backend/.env`:

    SERVER_URL=https://<unga-address>
    INGEST_KEY=<server .env-la irukkura adhe key>
    MODBUS_HOST=<PLC IP>
    CAMERA_URL=rtsp://user:password@camera-ip:554/stream     (webcam-na 0)
    MODEL_PATH=best.pt                                       (venumna)

PLC-ku `modbus_map.json` (example-a copy pannunga). Apparam `python pc_sender.py`. `pc_sender.py`-la `CLASS_TO_STATE`-la unga model class names maathunga.

Link vittu pona thaane thirumba connect aagum. `modbus_map.json` illana PLC skip; `CAMERA_URL` illana camera skip.

## Update / log
    cd jaw-ai-app && git pull && sudo systemctl restart jaw-ai
    journalctl -u jaw-ai -f
