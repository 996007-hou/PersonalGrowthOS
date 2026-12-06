"""Same-origin desktop assets around the existing guarded API."""

import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from backend.app.config import Settings
from backend.app.database import MIGRATIONS
from backend.app.desktop_upgrade import inspect_desktop_database
from backend.app.main import create_desktop_api as create_app

REQUIRED_MIGRATIONS = {
    "0001_core.sql",
    "0002_time_settings.sql",
    "0003_calendar_imports.sql",
    "0004_records.sql",
    "0005_record_revisions.sql",
    "0006_milestones.sql",
    "0007_record_analysis.sql",
    "0008_memories.sql",
    "0009_memory_context.sql",
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self' ipc: http://ipc.localhost; img-src 'self' data: blob:; "
    "object-src 'none'; frame-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)


def create_desktop_app(settings: Settings, frontend_dir: Path) -> FastAPI:
    """Validate resources before touching the selected database; never serve a launch secret."""
    origin = urlsplit(settings.web_origin)
    if (
        origin.scheme != "http"
        or origin.hostname != "127.0.0.1"
        or not origin.port
        or origin.username
        or origin.password
        or origin.path
        or origin.query
        or origin.fragment
    ):
        raise RuntimeError("DESKTOP_ORIGIN_INVALID")
    frontend_dir = frontend_dir.resolve()
    if (
        not (frontend_dir / "index.html").is_file()
        or not (frontend_dir / "assets").is_dir()
        or not REQUIRED_MIGRATIONS.issubset({p.name for p in MIGRATIONS.glob("*.sql")})
    ):
        raise RuntimeError("DESKTOP_RESOURCES_MISSING")
    html = (frontend_dir / "index.html").read_text("utf-8")
    assets = re.findall(r'''(?:src|href)\s*=\s*["'](/assets/[^"']+)["']''', html)
    if not assets or any(
        not (frontend_dir / asset.removeprefix("/")).is_file() for asset in assets
    ):
        raise RuntimeError("DESKTOP_RESOURCES_MISSING")
    if 'name="pgo-launch-token"' in html or "name='pgo-launch-token'" in html:
        raise RuntimeError("DESKTOP_FRONTEND_CONTAINS_LAUNCH_TOKEN")
    html = html.replace(
        "<title>PersonalGrowthOS 开发环境</title>", "<title>PersonalGrowthOS</title>"
    )
    inspect_desktop_database(settings.database_path)
    try:
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(prefix=".pgo-write-probe-", dir=settings.database_path.parent):
            pass
    except OSError:
        raise RuntimeError("DATA_DIR_UNWRITABLE") from None

    application = create_app(settings)

    @application.middleware("http")
    async def desktop_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": CSP,
            }
        )
        return response

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    def desktop_index():
        return HTMLResponse(html)

    application.mount("/assets", StaticFiles(directory=frontend_dir / "assets"), name="assets")
    return application
