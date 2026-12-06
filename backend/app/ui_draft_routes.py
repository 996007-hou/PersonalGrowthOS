"""本机草稿 API：GET/POST /api/ui-drafts/{scope}。

会话、CSRF 与 Origin 由既有 /api 守卫中间件统一执行；本路由不再放开任何安全检查。
幂等由正文里的 request_id 承担：同 request_id 同正文回放原结果，不再加版本。
"""

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.ui_draft_store import SCHEMA_VERSION, UiDraftStore


class UiDraftWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=8, max_length=128)
    expected_version: int = Field(ge=0)
    schema_version: int = Field(ge=1)
    payload: Any = None


def ui_draft_router(store: UiDraftStore) -> APIRouter:
    router = APIRouter()

    @router.get("/api/ui-drafts/{scope}")
    def read_draft(scope: str):
        return store.read(scope)

    @router.post("/api/ui-drafts/{scope}")
    def write_draft(scope: str, body: UiDraftWrite, request: Request):
        # 会话/CSRF/Origin 已在守卫中间件校验；此处只做草稿协议本身。
        _ = request
        return store.write(
            scope,
            body.request_id,
            body.expected_version,
            body.schema_version,
            body.payload,
        )

    return router


__all__ = ["UiDraftWrite", "ui_draft_router", "SCHEMA_VERSION"]
