# Mobile-only factory gateway setup

The existing factory web application, its FastAPI server, database and website remain unchanged.
This gateway **reads** the existing factory REST API and sends snapshots through the existing
AWS WebSocket receiver for the Jaw AI Android app.
Camera preview frames are forwarded separately at a controlled rate; they never enter the offline telemetry queue.

## Flow

Original factory REST API (read-only) -> `cloud_sync.py` -> `sync_queue.db` ->
`cloud_sender.py` -> AWS `/ws/sync` -> Android `/ws/app`.

Live preview: factory `/api/snapshot` -> `cloud_sender.py` (JPEG, 1 FPS default)
-> authenticated AWS `/ws/sync` binary message -> ephemeral per-plant camera cache
-> authorized Android `/ws/app` binary JPEG. This is a low-FPS preview,
**not** WebRTC or an archived video stream.

The factory application **must stay running** for new readings. An internet outage stops
remote live updates, but queued snapshots remain on disk for transmission when connectivity
returns. Cloud receiving and app authorization must be configured separately.

## Factory Windows CMD (run in backend directory)

Install gateway dependencies from `requirements-sender.txt` using a suitable Python environment.
Set configuration in the gateway process environment (or a private `backend/.env`; never commit
credentials):

```cmd
set "SOURCE_URL=http://127.0.0.1:8000"
set "SERVER_URL=https://YOUR-AWS-HTTPS-DOMAIN"
set "SYNC_INTERVAL=10"
set "ALLOW_HTTP_LAN=true"
python cloud_sync.py
```

Use a **second CMD window**, with the same private `SERVER_URL` and `INGEST_KEY` values:

```cmd
set "CAMERA_RELAY=true"
set "CAMERA_INTERVAL=1.0"
python cloud_sender.py
```

If the original API runs on a *different factory LAN computer*, for example
`http://192.168.18.111:8000`, set that address as `SOURCE_URL` and explicitly set
`ALLOW_HTTP_LAN=true` **only on a trusted private LAN**. Prefer HTTPS on the LAN
when available. The original web application's public ports should not be opened
to the internet.

If the original factory REST API requires bearer authorization, set `SOURCE_AUTH_TOKEN`
privately; do not hardcode or commit the token.

## Safety and data guarantees

- A successful `/api/v1/live` response is required to queue a snapshot.
- Each of the other original API endpoints has an independent success/failure status.
  Failed endpoint data is **not** invented.
- Pending snapshots are stored in local SQLite before an upload is attempted.
- Camera JPEG previews are **not queued or saved** for offline delivery; only fresh frames are forwarded.
- JPEG is capped at 350 KB per frame, authenticated with the existing ingest key, and expires after five seconds in server memory.
- The current proof-of-concept authorizes preview only for the existing admin / plant-001 account. Extend per-plant authorization before multi-user deployment.
- The ephemeral camera cache assumes a single AWS application worker; for multi-worker deployments use a shared authorized camera channel instead.
- The sender marks a snapshot as synced **only after a matching server ACK**.
- The original factory website and its existing backend are unchanged. The mobile-only AWS receiver, sender, and mobile client must all be deployed together.
- GitHub code updates do not deploy themselves: update the gateway process on
  the factory PC and restart it after backing up the local code. Verify that the AWS
  service really runs a compatible `/ws/sync` receiver before relying on remote mobile data.

## Verification

1. Run the existing factory application; verify its read-only `/api/v1/live` returns JSON.
2. Run `cloud_sync.py`; look for "Mobile sync snapshot queued".
3. Disable factory internet (leave the LAN working). Queue pending count should rise.
4. Re-enable internet; run/observe `cloud_sender.py`; look for matching ACK and pending count dropping.
5. On the factory LAN check `curl -f http://192.168.18.111:8000/api/snapshot -o camera-test.jpg` returns a valid JPEG.
6. Update the cloud mobile backend and restart its **single worker**. Restart `cloud_sender.py` with `SOURCE_URL`, `ALLOW_HTTP_LAN`, `SERVER_URL`, and the same private `INGEST_KEY` set.
7. Log into Jaw AI mobile with the authorized admin account, and verify the Dashboard preview and Camera page show fresh pictures.
8. Stop the factory camera: both views must switch to offline within seconds; restoring it should resume preview.
9. Check offline telemetry queue preservation; no JPEG camera images should appear in SQLite.
10. For Android builds after changing `src/api.js`, run `npm run build` then `npx cap sync android` and rebuild APK.

**Do not** delete the local SQLite queue or reset the deployed AWS database during testing.
Plant-specific authorization, production security review and full end-to-end verification
remain separate tasks.
