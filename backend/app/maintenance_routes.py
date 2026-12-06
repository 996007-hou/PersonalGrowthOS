"""Maintenance routes; main.py (Codex-owned) mounts the returned router."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.app.errors import AppError
from backend.app.maintenance_models import (
    MAX_UPLOAD_BYTES,
    BackupRequest,
    ExportRequest,
    RestoreConfirmRequest,
)
from backend.app.maintenance_service import MaintenanceService


async def request_key(
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> str:
    return key


Key = Annotated[str, Depends(request_key)]


def file_operation(operation, *args):
    try:
        return operation(*args)
    except OSError:
        raise AppError(
            "MAINTENANCE_UNAVAILABLE",
            "本机文件暂时无法读写，请保留所选文件并重试；若已确认恢复，请查询这次恢复。", 503,
        ) from None


def maintenance_router(service: MaintenanceService) -> APIRouter:
    router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])

    @router.get("")
    def listing(page: int = Query(default=1, ge=1, le=100000)):
        return file_operation(service.listing, page)

    @router.post("/export")
    def export(body: ExportRequest, key: Key):
        return file_operation(service.export, key, body)

    @router.post("/backup")
    def backup(body: BackupRequest, key: Key):
        return file_operation(service.backup, key, body)

    @router.get("/artifacts/{artifact_id}")
    def artifact(artifact_id: UUID):
        meta, payload = file_operation(service.download, str(artifact_id))
        return Response(
            content=payload,
            media_type=meta["media_type"],
            headers={
                "Content-Disposition": f'attachment; filename="{meta["filename"]}"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/restore-preview")
    async def restore_preview(
        request: Request,
        request_id: Annotated[UUID, Query()],
        expected_revision: Annotated[int, Query(ge=0)],
    ):
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != (
            "application/octet-stream"
        ):
            raise AppError("VALIDATION_ERROR", "请选择ZIP备份文件进行校验。", 415)
        length = request.headers.get("content-length")
        if length is not None:
            if not length.isdecimal():
                raise AppError("VALIDATION_ERROR", "文件上传长度无效，请重新选择文件。", 422)
            if len(length) > 12 or int(length) > MAX_UPLOAD_BYTES:
                raise AppError("UPLOAD_TOO_LARGE", "备份文件超过65MiB上传上限。", 413)
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > MAX_UPLOAD_BYTES:
                raise AppError("UPLOAD_TOO_LARGE", "备份文件超过65MiB上传上限。", 413)
            payload.extend(chunk)
        if length is not None and len(payload) != int(length):
            raise AppError("VALIDATION_ERROR", "文件上传未完成，请保留文件并重试。", 422)
        return await run_in_threadpool(
            file_operation, service.restore_preview, str(request_id),
            expected_revision, bytes(payload),
        )

    @router.post("/restores/{operation_id}/confirm")
    def restore_confirm(operation_id: UUID, body: RestoreConfirmRequest, key: Key):
        return file_operation(service.restore_confirm, str(operation_id), key, body)

    @router.get("/restores/{operation_id}/status")
    def restore_status(operation_id: UUID):
        return file_operation(service.restore_status, str(operation_id))

    return router
