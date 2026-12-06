"""Frozen desktop sidecar entry: one loopback origin serves the built page and the API.

Diagnostics on stderr stay ASCII-only: a Windows console may not be UTF-8, and the shell keeps only
a bounded local tail. Every user-facing sentence is produced by the Rust shell, not here.

Contract: projects/Project04-windows-desktop.md (fixed at fc25966).

Responsibilities of this entry (WorkBuddy ownership):
  1. read the launch secret and per-user data directory from the process environment (never argv);
  2. resolve the frozen resource root and fail fast when page assets or the nine
     migrations are missing
     (before any database file is created);
  3. bind 127.0.0.1:0 once and hand that very socket to uvicorn (single origin, no proxy, no CORS);
  4. build Settings with the *actual* dynamic origin and call the desktop bridge;
  5. print exactly one stdout JSON ready line, then keep stdout clean by redirecting it to stderr;
  6. shut down gracefully on one stdin JSON command or on stdin EOF.

The optional desktop bridge (`backend.app.desktop_bridge.create_desktop_app`) is owned by Codex
and is imported lazily so this module stays testable while that deliverable is in flight.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

PROTOCOL = 1
MIN_SECRET_BYTES = 32
HEALTH_HOST = "127.0.0.1"
SHUTDOWN_GRACE_SECONDS = 5

# Exit codes are stable so the shell can report a generic, non-leaking reason.
EXIT_SECRET_MISSING = 2
EXIT_DATA_DIR_MISSING = 3
EXIT_RESOURCE_MISSING = 4
EXIT_BIND_FAILED = 5
EXIT_BRIDGE_MISSING = 6
EXIT_SERVER_ERROR = 7
EXIT_SERVICE_FAILED = 8
# Data precheck refusal (R1: shared DesktopDataError -> fixed code 9). The Rust shell maps
# exactly this code to a fixed user-facing sentence; stderr never reaches the window.
EXIT_DATA_INCOMPATIBLE = 9
DATA_INCOMPATIBLE_REASON = (
    "desktop data did not pass the startup check (DESKTOP_DATA_INCOMPATIBLE); "
    "original files were not modified"
)

REQUIRED_MIGRATIONS = (
    "0001_core.sql",
    "0002_time_settings.sql",
    "0003_calendar_imports.sql",
    "0004_records.sql",
    "0005_record_revisions.sql",
    "0006_milestones.sql",
    "0007_record_analysis.sql",
    "0008_memories.sql",
    "0009_memory_context.sql",
)

RESOURCE_RELATIVE = {
    "index": ("frontend", "dist", "index.html"),
    "assets": ("frontend", "dist", "assets"),
}


class DesktopStartupError(RuntimeError):
    """Startup failure that the shell maps to a generic user-facing reason."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def bundle_root() -> Path:
    """Frozen resource root: ``sys._MEIPASS`` when frozen, otherwise the repository root."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[1]


def frontend_dir() -> Path:
    return bundle_root().joinpath("frontend", "dist")


def migrations_dir() -> Path:
    return bundle_root().joinpath("backend", "app", "migrations")


def missing_resources(frontend: Path, migrations: Path) -> list[str]:
    """Return the stable names of missing page/migration resources (empty means complete)."""
    missing: list[str] = []
    if not frontend.joinpath("index.html").is_file():
        missing.append("index.html")
    assets = frontend.joinpath("assets")
    if not assets.is_dir() or not any(assets.iterdir()):
        missing.append("assets")
    for name in REQUIRED_MIGRATIONS:
        if not migrations.joinpath(name).is_file():
            missing.append(name)
    return missing


def require_resources(frontend: Path, migrations: Path) -> None:
    """Fail before any database work so a packaging mistake never yields an empty schema."""
    missing = missing_resources(frontend, migrations)
    if missing:
        raise DesktopStartupError(
            EXIT_RESOURCE_MISSING,
            f"packaged resources incomplete ({len(missing)} missing); reinstall the application",
        )


def read_environment(environ: Mapping[str, str]) -> tuple[str, Path]:
    secret = environ.get("PGO_LAUNCH_SECRET", "")
    if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
        raise DesktopStartupError(
            EXIT_SECRET_MISSING, "launch secret missing or too short; reopen the application"
        )
    raw_dir = environ.get("PGO_DATA_DIR", "").strip()
    if not raw_dir:
        raise DesktopStartupError(
            EXIT_DATA_DIR_MISSING, "data directory not provided; reopen the application"
        )
    return secret, Path(raw_dir).expanduser()


def bind_loopback() -> tuple[socket.socket, int]:
    """Bind 127.0.0.1:0 once and keep that socket for the whole process lifetime."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind((HEALTH_HOST, 0))
        listener.listen(128)
        listener.setblocking(False)
    except OSError as cause:  # pragma: no cover - depends on host sockets
        listener.close()
        raise DesktopStartupError(EXIT_BIND_FAILED, "loopback port unavailable; retry") from cause
    return listener, int(listener.getsockname()[1])


def origin_for(port: int) -> str:
    return f"http://{HEALTH_HOST}:{port}"


def ready_line(port: int) -> str:
    return json.dumps(
        {"protocol": PROTOCOL, "event": "ready", "pid": os.getpid(), "port": port},
        separators=(",", ":"),
        sort_keys=True,
    )


def publish_ready(port: int, stream: Any = None) -> None:
    """Write the single protocol line, then deflect every later stdout write to stderr.

    Contract: stdout carries exactly one JSON line; library noise, warnings and third-party prints
    must never share it. Redirecting ``sys.stdout`` keeps later accidental output harmless, and the
    shell additionally ignores non-JSON lines.
    """
    target = stream if stream is not None else sys.stdout
    target.write(ready_line(port) + "\n")
    target.flush()
    if stream is None:
        sys.stdout = sys.stderr


def parse_command(line: str) -> bool:
    """True when the line is a well-formed shutdown command for this protocol."""
    text = line.strip()
    if not text:
        return False
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return False
    if not isinstance(value, dict):
        return False
    if value.get("protocol") != PROTOCOL:
        return False
    return value.get("command") == "shutdown"


def watch_stdin(server: Any, stream: Any = None) -> None:
    """Set ``should_exit`` on one shutdown line or on EOF (parent process gone)."""
    source = stream if stream is not None else sys.stdin
    try:
        for line in source:
            if parse_command(line):
                break
    except (OSError, ValueError):
        pass  # broken pipe behaves like EOF
    server.should_exit = True


def load_bridge() -> Callable[..., Any]:
    """Import the Codex-owned bridge lazily so the missing dependency is a clear failure."""
    try:
        from backend.app.desktop_bridge import create_desktop_app
    except ImportError as cause:
        raise DesktopStartupError(
            EXIT_BRIDGE_MISSING, "desktop service component missing; reinstall the application"
        ) from cause
    return create_desktop_app


def build_settings(secret: str, data_dir: Path, port: int):
    from backend.app.config import Settings

    return Settings(
        database_path=data_dir / "pgo.sqlite3",
        web_origin=origin_for(port),
        launch_secret=secret,
    )


def serve(app: Any, listener: socket.socket, port: int) -> None:
    """Run a single-process uvicorn on the pre-bound socket and publish readiness once."""
    import uvicorn

    config = uvicorn.Config(
        app,
        log_level="info",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )
    server = uvicorn.Server(config)

    def reporter() -> None:
        for _ in range(200):  # 20s at 0.1s; the shell enforces the same timeout
            if server.started:
                publish_ready(port)
                return
            if server.should_exit:
                return
            threading.Event().wait(0.1)

    thread = threading.Thread(target=reporter, name="pgo-ready", daemon=True)
    thread.start()
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=watch_stdin, args=(server,), name="pgo-stdin", daemon=True).start()

    server.run(sockets=[listener])
    if not server.started:
        raise DesktopStartupError(EXIT_SERVER_ERROR, "desktop service failed to start; retry")


def is_data_incompatible(failure: BaseException) -> bool:
    """True only for the shared data-precheck refusal type.

    The Codex-owned module is imported lazily so this entry keeps working (and the older
    fake-bridge tests keep passing) before/without that deliverable; any other RuntimeError
    stays a generic service failure. Import failures are swallowed on purpose: a missing
    module simply means the exception cannot be this type.
    """
    try:
        from backend.app.desktop_upgrade import DesktopDataError
    except (ImportError, AttributeError):
        return False
    return isinstance(failure, DesktopDataError)


def run() -> int:
    """Full startup sequence; returns a process exit code and never echoes secrets."""
    try:
        secret, data_dir = read_environment(os.environ)
        require_resources(frontend_dir(), migrations_dir())
        listener, port = bind_loopback()
    except DesktopStartupError as failure:
        print(f"desktop sidecar: {failure.reason}", file=sys.stderr, flush=True)
        return failure.code
    try:
        settings = build_settings(secret, data_dir, port)
        create_desktop_app = load_bridge()
        app = create_desktop_app(settings, frontend_dir())
        serve(app, listener, port)
    except DesktopStartupError as failure:
        print(f"desktop sidecar: {failure.reason}", file=sys.stderr, flush=True)
        return failure.code
    except RuntimeError as failure:
        if is_data_incompatible(failure):
            # Fixed ASCII reason only: no path, no SQL, no user data, no internal codes.
            print(f"desktop sidecar: {DATA_INCOMPATIBLE_REASON}", file=sys.stderr, flush=True)
            return EXIT_DATA_INCOMPATIBLE
        # Never echo the bridge's internal reason code or any of its detail: the shell turns the
        # exit code into a generic user-facing message.
        print(
            "desktop sidecar: desktop service failed to start; retry", file=sys.stderr, flush=True
        )
        return EXIT_SERVICE_FAILED
    return 0


def main(argv: list[str] | None = None) -> int:
    del argv  # no CLI surface: every input arrives through the environment or stdin
    return run()


if __name__ == "__main__":  # pragma: no cover - exercised through tests/test_desktop_entry.py
    raise SystemExit(main())
