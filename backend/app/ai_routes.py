"""AI-foundation routes; main.py (Codex-owned) mounts the returned router.

Ownership: WorkBuddy. Trusted-session/CSRF enforcement stays with the main
middleware exactly like every other router. ``revision_provider`` is a zero-arg
callable supplying the current business revision, since AiService itself does
not hold the database.
"""

from typing import Annotated, Callable
from uuid import UUID

from fastapi import APIRouter, Depends, Header

from backend.app.ai_models import (
    BudgetPlanSave,
    JobCancelRequest,
    JobSendRequest,
    LiveStageRequest,
    PreparationRequest,
)
from backend.app.ai_service import AiService
from backend.app.errors import AppError


async def request_key(
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> str:
    return key


Key = Annotated[str, Depends(request_key)]


def ai_router(service: AiService, *, revision_provider: Callable[[], int]) -> APIRouter:
    router = APIRouter(prefix="/api/ai", tags=["ai"])

    def current_revision() -> int:
        try:
            return int(revision_provider())
        except (OSError, ValueError) as cause:
            raise AppError(
                "AI_LEDGER_UNAVAILABLE", "本机资料暂时无法读取，请稍后重试。", 503
            ) from cause

    @router.get("/settings")
    def get_settings():
        return service.settings(current_revision())

    @router.get("/budget-stage")
    def get_budget_stage():
        return service.live_snapshot()

    @router.post("/budget-stage")
    def post_budget_stage(body: LiveStageRequest, key: Key):
        return service.transition_live_stage(key, body, current_revision())

    @router.post("/settings")
    def post_settings(body: BudgetPlanSave, key: Key):
        return service.save_budget(key, body, current_revision())

    @router.post("/preparations")
    def post_preparation(body: PreparationRequest):
        return service.prepare(body)

    @router.post("/jobs/{job_id}/send")
    def send_job(job_id: UUID, body: JobSendRequest, key: Key):
        return service.send(str(job_id), key, body)

    @router.get("/jobs/{job_id}")
    def job_status(job_id: UUID):
        return service.status(str(job_id), current_revision())

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: UUID, body: JobCancelRequest, key: Key):
        return service.cancel(str(job_id), key, body, current_revision())

    return router
