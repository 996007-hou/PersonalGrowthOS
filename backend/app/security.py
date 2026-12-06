"""Per-launch, same-origin browser session. No credential is written to disk."""

import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from fastapi import Request, Response

from backend.app.config import Settings
from backend.app.errors import AppError


class Sessions:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.entries: dict[str, tuple[str, datetime]] = {}
        self.restore_status_entries: dict[str, tuple[str, str, datetime]] = {}

    def invalidate_for_restore(self, request: Request, operation_id: str) -> None:
        """Old credentials can only read this restore's metadata for ten minutes."""
        session_id = request.cookies.get("pgo_session", "")
        initiating = self.entries.get(session_id)
        self.entries.clear()
        self.restore_status_entries.clear()
        if initiating:
            self.restore_status_entries[session_id] = (
                initiating[0], operation_id, datetime.now(UTC) + timedelta(minutes=10)
            )

    def authorize_restore_status(self, request: Request, operation_id: str) -> bool:
        self.check_source(request, require_origin=False)
        if request.method != "GET":
            return False
        entry = self.restore_status_entries.get(request.cookies.get("pgo_session", ""))
        return bool(
            entry and entry[1] == operation_id and entry[2] > datetime.now(UTC)
            and secrets.compare_digest(request.headers.get("X-PGO-CSRF", ""), entry[0])
        )

    def check_source(self, request: Request, *, require_origin: bool) -> None:
        if request.headers.get("host") != urlsplit(self.settings.web_origin).netloc:
            raise AppError("ORIGIN_DENIED", "请从本地启动页面访问。", 403)
        origin = request.headers.get("origin")
        if (require_origin or origin is not None) and origin != self.settings.web_origin:
            raise AppError("ORIGIN_DENIED", "请求来源不受信任。", 403)
        if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
            raise AppError("ORIGIN_DENIED", "请在本地应用页面操作。", 403)

    def start(self, request: Request, response: Response, launch_token: str) -> dict:
        self.check_source(request, require_origin=True)
        if not secrets.compare_digest(launch_token, self.settings.launch_secret):
            raise AppError("SESSION_REQUIRED", "启动凭据已失效，请重新打开启动页面。", 401)
        now = datetime.now(UTC)
        self.entries = {key: value for key, value in self.entries.items() if value[1] > now}
        self.restore_status_entries = {
            key: value for key, value in self.restore_status_entries.items() if value[2] > now
        }
        if len(self.entries) >= 64:
            raise AppError("SERVICE_UNAVAILABLE", "打开的会话过多，请重启本地应用。", 503)
        session_id, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.entries[session_id] = (csrf, now + timedelta(hours=8))
        response.set_cookie(
            "pgo_session", session_id, httponly=True, samesite="strict", path="/api", max_age=28800
        )
        response.headers["Cache-Control"] = "no-store"
        return {"csrf_token": csrf, "mode": "mock"}

    def authorize(self, request: Request) -> None:
        self.check_source(request, require_origin=request.method not in {"GET", "HEAD"})
        session = self.entries.get(request.cookies.get("pgo_session", ""))
        if not session or session[1] <= datetime.now(UTC):
            raise AppError("SESSION_REQUIRED", "本地会话已失效，请刷新启动页面。", 401)
        if not secrets.compare_digest(request.headers.get("X-PGO-CSRF", ""), session[0]):
            raise AppError("ACTION_DENIED", "操作凭据无效，请刷新启动页面。", 403)
