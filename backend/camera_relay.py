"""Send low-rate original MJPEG camera frames to AWS; no control commands."""
import asyncio,time
from urllib.parse import urlparse
import cv2,websockets,config
SOURCE=config.env("CAMERA_STREAM_URL",config.env("SOURCE_URL","http://127.0.0.1:8000").rstrip("/")+"/stream/mjpeg")
SERVER=config.env("SERVER_URL","").rstrip("/")
if not SERVER.startswith("https://"): raise SystemExit("SERVER_URL must be HTTPS")
URL="wss://"+urlparse(SERVER).netloc+"/ws/pc"
async def main():
    if len(config.INGEST_KEY)<16: raise SystemExit("Invalid INGEST_KEY")
    while True:
        cap=None
        try:
            cap=await asyncio.to_thread(cv2.VideoCapture,SOURCE)
            if not cap.isOpened(): raise RuntimeError("Stream unavailable")
            async with websockets.connect(URL,additional_headers={"X-Ingest-Key":config.INGEST_KEY},
                                          open_timeout=10,ping_interval=20) as ws:
                sent=0
                while True:
                    ok,frame=await asyncio.to_thread(cap.read)
                    if not ok: raise RuntimeError("Missing frame")
                    now=time.monotonic()
                    if now-sent<0.5: continue
                    h,w=frame.shape[:2]
                    if w>640: frame=cv2.resize(frame,(640,int(h*640/w)))
                    ok,jpeg=cv2.imencode(".jpg",frame,[cv2.IMWRITE_JPEG_QUALITY,70])
                    if not ok or jpeg.nbytes>1_000_000: continue
                    await asyncio.wait_for(ws.send(jpeg.tobytes()),timeout=10)
                    sent=now
        except (OSError,RuntimeError,asyncio.TimeoutError,websockets.exceptions.WebSocketException) as exc:
            print("Camera relay reconnecting:",type(exc).__name__)
        finally:
            if cap is not None: await asyncio.to_thread(cap.release)
        await asyncio.sleep(3)
if __name__=="__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: print("Stopped")
