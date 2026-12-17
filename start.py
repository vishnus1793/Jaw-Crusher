
import subprocess
import sys
import os

ROOT = os.path.dirname(os.path.abspath(__file__))

commands = [
    {
        "name": "FastAPI Server",
        "cwd": ROOT,
        "cmd": [
            sys.executable, "-m", "uvicorn",
            "main:app",
            "--host", "0.0.0.0",
            "--port", "8000"
        ]
    },
    {
        "name": "Cloud Sync",
        "cwd": os.path.join(ROOT, "backend"),
        "cmd": [sys.executable, "cloud_sync.py"]
    },
    {
        "name": "Cloud Sender",
        "cwd": os.path.join(ROOT, "backend"),
        "cmd": [sys.executable, "cloud_sender.py"]
    }
]

processes = []

try:
    for item in commands:
        print(f"Starting {item['name']}...")
        process = subprocess.Popen(
            item["cmd"],
            cwd=item["cwd"]
        )
        processes.append(process)

    print("\nAll services started!")
    print("FastAPI: http://localhost:8000")
    print("API Docs: http://localhost:8000/docs")
    print("\nPress Ctrl+C to stop all services.")

    for process in processes:
        process.wait()

except KeyboardInterrupt:
    print("\nStopping all services...")

finally:
    for process in processes:
        if process.poll() is None:
            process.terminate()

    for process in processes:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()

    print("All services stopped.")

