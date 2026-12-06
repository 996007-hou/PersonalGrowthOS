"""Run the two local development servers and stop the owned children on exit."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check_port(port: int) -> None:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            raise SystemExit(f"Port {port} is in use; close its service first.") from error


def main() -> None:
    node = shutil.which("node")
    vite = ROOT / "frontend/node_modules/vite/bin/vite.js"
    if not node or not vite.is_file():
        raise SystemExit("Frontend dependencies are missing; run scripts/setup.ps1 first.")
    for port in (8000, 5173):
        check_port(port)
    children: list[subprocess.Popen] = []
    environment = os.environ.copy()
    environment["PGO_LAUNCH_SECRET"] = secrets.token_urlsafe(32)
    try:
        children.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "backend.app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                ],
                cwd=ROOT,
                env=environment,
            )
        )
        children.append(subprocess.Popen([node, str(vite)], cwd=ROOT / "frontend", env=environment))
        print("Development URL: http://127.0.0.1:5173", flush=True)
        print("Press Ctrl+C to stop both servers.", flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(0.5)
        raise SystemExit("A development server stopped. Check the output above.")
    except KeyboardInterrupt:
        print("\nStopping development servers.", flush=True)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()
