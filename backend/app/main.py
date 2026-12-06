"""Local API. Public health, guarded business routes, and atomic proposal commands."""

import asyncio
import re
import sqlite3
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from anyio import CancelScope
from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from backend.app.adjustment_models import CreateAdjustmentProposal
from backend.app.adjustment_service import AdjustmentService
from backend.app.ai_credentials import Credentials
from backend.app.ai_credentials_routes import ai_credentials_router
from backend.app.ai_ledger import AiLedger
from backend.app.ai_material import AiMaterial
from backend.app.ai_provider import DeepSeekTransport
from backend.app.ai_routes import ai_router
from backend.app.ai_service import AiService
from backend.app.budget_models import CreateBudgetProposal
from backend.app.budget_service import BudgetService
from backend.app.calendar_import_models import CreateCalendarImport
from backend.app.calendar_import_service import CalendarImportService
from backend.app.config import Settings
from backend.app.daily_models import CreateDailyProposal
from backend.app.daily_service import DailyService
from backend.app.database import Database
from backend.app.errors import AppError
from backend.app.history_models import CreateCompensationProposal
from backend.app.history_service import HistoryService
from backend.app.maintenance_routes import maintenance_router
from backend.app.maintenance_service import MaintenanceService
from backend.app.maintenance_storage import MaintenanceStorage
from backend.app.memory_context_models import MemoryContextPreview, MemoryContextVerify
from backend.app.memory_context_service import MemoryContextService
from backend.app.memory_models import ChangeMemoryProposal, CreateMemoryProposal
from backend.app.memory_service import MemoryService
from backend.app.milestone_models import (
    CreateEvidenceProposal,
    CreateMilestoneProposal,
    CreateReviewProposal,
)
from backend.app.milestone_service import MilestoneService
from backend.app.models import (
    ConfirmProposal,
    CreateGoalProposal,
    GoalLifecycle,
    GoalStatus,
    LocalDate,
    ReplaceProposal,
    StartSession,
    TaskStatus,
)
from backend.app.pdf_timetable import pdf_timetable_router
from backend.app.progress import ProgressService
from backend.app.record_analysis_service import (
    RecordAnalysisService,
    RunRecordAnalysis,
    StartRecordAnalysis,
)
from backend.app.record_models import (
    AnalyzeRecord,
    CreateRecord,
    CreateRecordProposal,
    CreateRecordRevision,
)
from backend.app.record_progress_service import progress as record_progress
from backend.app.record_recognition import analyze as analyze_record
from backend.app.record_revision_service import RecordRevisionService
from backend.app.record_service import RecordService
from backend.app.recovery_models import CreateRecoveryProposal, DiagnoseRecovery
from backend.app.recovery_service import RecoveryService
from backend.app.search_service import SearchService
from backend.app.security import Sessions
from backend.app.service import Service
from backend.app.time_models import CreateTimeProposal
from backend.app.time_service import TimeService, user_week_preset
from backend.app.ui_draft_routes import ui_draft_router
from backend.app.ui_draft_store import UiDraftStore


class HealthResponse(BaseModel):
    status: str
    project: str
    stage: str


def health() -> HealthResponse:
    return HealthResponse(status="ok", project="PersonalGrowthOS", stage="environment-bootstrap")


def request_key(
    value: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> str:
    return value


Key = Annotated[str, Depends(request_key)]
_DEFAULT_CREDENTIALS = object()


def create_app(
    settings: Settings | None = None, *, ai_transport=None, ai_credentials=_DEFAULT_CREDENTIALS,
) -> FastAPI:
    settings = settings or Settings.from_environment()
    database, sessions = Database(settings.database_path), Sessions(settings)
    service = Service(database)
    time_service = TimeService(service)
    progress_service = ProgressService(service)
    record_service = RecordService(service)
    milestone_service = MilestoneService(service)
    memory_service = MemoryService(service)
    memory_context_service = MemoryContextService(service)
    maintenance_storage = MaintenanceStorage(database)
    maintenance_service = MaintenanceService(database, maintenance_storage)
    ai_ledger = AiLedger(database.path.parent / "ai-runtime.sqlite3")
    # 本机 UI 草稿独立存放，不进业务 schema、不进 AI 材料、不进凭据存储。
    ui_drafts = UiDraftStore(database.path.parent / "ui-drafts.sqlite3")
    credentials = (
        Credentials(database.path.parent.resolve())
        if ai_credentials is _DEFAULT_CREDENTIALS else ai_credentials
    )
    ai_service = AiService(
        ai_ledger, AiMaterial(database), transport=ai_transport, credentials=credentials,
    )
    api_gate = asyncio.Lock()
    analysis_inflight = 0
    ai_inflight = 0
    handled_restore_operation_id: str | None = None

    @asynccontextmanager
    async def lifespan(_app):
        database.initialize()
        maintenance_service.recover()
        try:
            ai_ledger.recover()
        except (AppError, OSError):
            # Damaged optional AI metadata must disable AI operations without
            # preventing the existing local workspace from opening.
            pass
        yield
        sessions.entries.clear()
        sessions.restore_status_entries.clear()

    application = FastAPI(
        title="PersonalGrowthOS",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.database = database
    application.state.maintenance = maintenance_service
    application.state.ai = ai_service
    application.state.ai_ledger = ai_ledger
    application.state.ai_credentials = credentials
    application.include_router(ai_credentials_router(ai_service))
    application.include_router(maintenance_router(maintenance_service))
    application.include_router(ai_router(ai_service, revision_provider=database.revision))
    application.include_router(ui_draft_router(ui_drafts))
    application.include_router(pdf_timetable_router())

    def failure(error: AppError) -> JSONResponse:
        try:
            current_revision = database.revision()
        except (sqlite3.DatabaseError, OSError):
            current_revision = None
        return JSONResponse(
            status_code=error.status,
            content={
                "error": {"code": error.code, "message": error.message, "details": error.details},
                "revision": current_revision,
            },
            headers={"Cache-Control": "no-store"},
        )

    @application.exception_handler(AppError)
    async def app_error(_request, error):
        return failure(error)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_request, error):
        if _request.url.path in {"/api/ai/credential", "/api/ai/credential/clear"}:
            # Even a submitted field name may contain a secret. Never include
            # validation locations or values for these two credential writes.
            return failure(AppError("VALIDATION_ERROR", "凭据请求格式不正确，请核对输入。"))
        # Do not echo input values (especially launch credentials or private text).
        fields = [".".join(map(str, item["loc"])) for item in error.errors()]
        return failure(
            AppError("VALIDATION_ERROR", "输入格式不正确，请检查字段。", details={"fields": fields})
        )

    @application.exception_handler(sqlite3.DatabaseError)
    async def storage_error(_request, _error):
        return failure(AppError("STORAGE_UNAVAILABLE", "保存失败，请保留输入并重试。", 503))

    async def finish_admitted_request(request, call_next):
        operation = asyncio.create_task(call_next(request))
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            # An aborted HTTP caller must not release the gate while its
            # admitted worker is still able to commit. Finish that worker
            # before guard.finally invalidates the initiating session.
            with CancelScope(shield=True):
                try:
                    await operation
                except Exception:
                    pass
            raise

    @application.middleware("http")
    async def guard(request: Request, call_next):
        nonlocal handled_restore_operation_id, ai_inflight
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if path == "/api/health":
            response = await call_next(request)
        elif re.fullmatch(r"/api/ai/jobs/[^/]+/send", path):
            async with api_gate:
                try:
                    sessions.authorize(request)
                except AppError as error:
                    return failure(error)
                ai_inflight += 1
            try:
                # Keep the reservation alive until the admitted sync worker
                # finishes, including when its original HTTP caller cancels.
                response = await finish_admitted_request(request, call_next)
            finally:
                ai_inflight -= 1
        elif re.fullmatch(r"/api/record-analysis/[^/]+/run", path):
            # Recognition deliberately releases its database read transaction
            # while computing and rechecks material on return. Keep ordinary
            # requests available; the route reserves an in-flight slot below.
            async with api_gate:
                try:
                    sessions.authorize(request)
                except AppError as error:
                    return failure(error)
            response = await call_next(request)
        else:
            # Authorize after acquiring the gate: requests queued before a
            # restore must not keep their old permission to write afterwards.
            async with api_gate:
                try:
                    if path != "/api/session":
                        status = re.fullmatch(
                            r"/api/maintenance/restores/([0-9a-f-]{36})/status", path
                        )
                        if not (
                            status and sessions.authorize_restore_status(request, status[1])
                        ):
                            sessions.authorize(request)
                    if (analysis_inflight or ai_inflight) and re.fullmatch(
                        r"/api/maintenance/restores/[^/]+/confirm", path
                    ):
                        raise AppError(
                            "RESTORE_BUSY",
                            "识别或AI处理仍在进行，结束后请重新校验备份再恢复。", 409
                        )
                    response = await finish_admitted_request(request, call_next)
                except AppError as error:
                    response = failure(error)
                finally:
                    applied = maintenance_storage.last_applied_operation_id
                    if applied and applied != handled_restore_operation_id:
                        # Also runs if receipt persistence or the HTTP response
                        # fails after the database transaction has committed.
                        sessions.invalidate_for_restore(request, applied)
                        handled_restore_operation_id = applied
                        ai_service.invalidate_preparations()
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    application.get("/api/health", response_model=HealthResponse)(health)

    @application.post("/api/session")
    def start_session(body: StartSession, request: Request, response: Response):
        return sessions.start(request, response, body.launch_token)

    @application.get("/api/goals")
    def goals(deleted: bool = False):
        return service.goals(deleted=deleted)

    @application.get("/api/availability")
    def availability():
        return service.availability()

    @application.get("/api/search")
    def search(
        query: str = Query(default="", max_length=120),
        goals_offset: int = Query(default=0, ge=0, le=1000000),
        tasks_offset: int = Query(default=0, ge=0, le=1000000),
        records_offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=7, ge=1, le=50),
    ):
        return SearchService(service).search(
            query, goals_offset, tasks_offset, records_offset, limit
        )

    @application.get("/api/goals/{goal_id}/milestones")
    def milestones(goal_id: UUID, offset: int = Query(0, ge=0), limit: int = Query(7, ge=1, le=50)):
        return milestone_service.listing(str(goal_id), offset, limit)

    @application.get("/api/goals/{goal_id}/milestone-facts")
    def milestone_facts(
        goal_id: UUID, offset: int = Query(0, ge=0), limit: int = Query(7, ge=1, le=50)
    ):
        return milestone_service.facts(str(goal_id), offset, limit)

    @application.get("/api/milestones/{milestone_id}")
    def milestone_detail(
        milestone_id: UUID,
        history_offset: int = Query(0, ge=0),
        limit: int = Query(7, ge=1, le=50),
    ):
        return milestone_service.detail(str(milestone_id), history_offset, limit)

    @application.post("/api/goals/{goal_id}/milestone-proposals")
    def milestone_definition(goal_id: UUID, body: CreateMilestoneProposal, key: Key):
        return milestone_service.definition_preview(key, str(goal_id), body)

    @application.post("/api/milestones/{milestone_id}/evidence-proposals")
    def milestone_evidence(milestone_id: UUID, body: CreateEvidenceProposal, key: Key):
        return milestone_service.existing_preview(key, str(milestone_id), "evidence", body)

    @application.post("/api/milestones/{milestone_id}/review-proposals")
    def milestone_review(milestone_id: UUID, body: CreateReviewProposal, key: Key):
        return milestone_service.existing_preview(key, str(milestone_id), "review", body)

    @application.get("/api/records")
    def records(
        query: str = Query(default="", max_length=120),
        goal_id: UUID | None = None,
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=7, ge=1, le=50),
        fact_date: LocalDate | None = None,
        undated_only: bool = False,
        pending_only: bool = False,
    ):
        if fact_date and undated_only:
            raise AppError("VALIDATION_ERROR", "请单独选择明确日期或未知日期。")
        return record_service.listing(
            query,
            str(goal_id) if goal_id else None,
            offset,
            limit,
            fact_date,
            undated_only,
            pending_only,
        )

    @application.get("/api/record-progress")
    def records_progress(from_date: LocalDate, goal_id: UUID | None = None):
        return record_progress(service, from_date, str(goal_id) if goal_id else None)

    @application.post("/api/records")
    def save_record(body: CreateRecord, key: Key):
        return record_service.save(key, body)

    @application.get("/api/records/{record_id}")
    def record_detail(record_id: UUID):
        return record_service.detail(str(record_id))

    @application.post("/api/records/{record_id}/proposals")
    def record_proposal(record_id: UUID, body: CreateRecordProposal, key: Key):
        return record_service.preview(key, str(record_id), body)

    @application.post("/api/records/{record_id}/revision-proposals")
    def record_revision(record_id: UUID, body: CreateRecordRevision, key: Key):
        return RecordRevisionService(service).preview(key, str(record_id), body)

    @application.post("/api/records/{record_id}/analyze")
    def record_analyze(record_id: UUID, body: AnalyzeRecord):
        return analyze_record(service, str(record_id), body)

    @application.post("/api/records/{record_id}/analysis-requests")
    def start_record_analysis(record_id: UUID, body: StartRecordAnalysis, key: Key):
        return RecordAnalysisService(service).start(key, str(record_id), body)

    @application.post("/api/record-analysis/{request_id}/run")
    async def run_record_analysis(
        request_id: UUID, body: RunRecordAnalysis, key: Key, request: Request,
    ):
        nonlocal analysis_inflight
        async with api_gate:
            # Recheck after middleware admission: a restore could have
            # completed before this handler acquired the gate.
            sessions.authorize(request)
            analysis_inflight += 1
        try:
            # AnyIO waits for its worker on cancellation, so the reservation
            # cannot end while the worker is still able to write a result.
            return await run_in_threadpool(
                RecordAnalysisService(service).run, key, str(request_id), body
            )
        finally:
            # Runs on the same event loop, with no await: cancellation must
            # not leave the reservation stuck while waiting to reacquire.
            analysis_inflight -= 1

    @application.get("/api/time-settings")
    def time_settings():
        return time_service.settings()

    @application.post("/api/calendar-import-proposals")
    def calendar_import(body: CreateCalendarImport, key: Key):
        return CalendarImportService(service).preview(key, body)

    @application.get("/api/time-presets/user-week7")
    def time_preset():
        return {"source": user_week_preset()}

    @application.get("/api/time-calendar")
    def time_calendar(from_date: str, until_date: str):
        from datetime import date

        try:
            start, end = date.fromisoformat(from_date), date.fromisoformat(until_date)
            if start.isoformat() != from_date or end.isoformat() != until_date:
                raise ValueError("Use ISO dates")
        except ValueError as error:
            raise AppError("VALIDATION_ERROR", "请填写 YYYY-MM-DD 日期。") from error
        return time_service.calendar(start, end)

    @application.post("/api/time-proposals")
    def time_proposal(body: CreateTimeProposal, key: Key):
        return time_service.preview(key, body)

    @application.post("/api/time-budget-proposals")
    def time_budget_proposal(body: CreateBudgetProposal, key: Key):
        return BudgetService(service).preview(key, body)

    @application.post("/api/plan-adjustment-proposals")
    def plan_adjustment_proposal(body: CreateAdjustmentProposal, key: Key):
        return AdjustmentService(service).preview(key, body)

    @application.post("/api/plan-recovery-diagnosis")
    def plan_recovery_diagnosis(body: DiagnoseRecovery):
        return RecoveryService(service).diagnose(body)

    @application.post("/api/plan-recovery-proposals")
    def plan_recovery_proposal(body: CreateRecoveryProposal, key: Key):
        return RecoveryService(service).preview(key, body)

    @application.get("/api/goals/{goal_id}/plan")
    def goal_plan(goal_id: UUID):
        return service.goal_plan(str(goal_id))

    @application.get("/api/goals/{goal_id}/history")
    def goal_history(
        goal_id: UUID,
        offset: int = Query(0, ge=0, le=1000000),
        limit: int = Query(7, ge=1, le=50),
    ):
        return HistoryService(service).history(str(goal_id), offset, limit)

    @application.get("/api/goals/{goal_id}/history/{action_id}")
    def goal_history_detail(goal_id: UUID, action_id: UUID):
        return HistoryService(service).detail(str(goal_id), str(action_id))

    @application.post("/api/goals/{goal_id}/history/{action_id}/compensation-proposals")
    def goal_compensation(
        goal_id: UUID, action_id: UUID, body: CreateCompensationProposal, key: Key
    ):
        return HistoryService(service).preview(key, str(goal_id), str(action_id), body)

    @application.post("/api/goals/{goal_id}/daily-proposals")
    def daily_proposal(goal_id: UUID, body: CreateDailyProposal, key: Key):
        return DailyService(service).preview(key, str(goal_id), body)

    @application.post("/api/tasks/{task_id}/status")
    def task_status(task_id: UUID, body: TaskStatus, key: Key):
        return progress_service.task_status(key, str(task_id), body)

    @application.post("/api/goals/{goal_id}/status")
    def goal_status(goal_id: UUID, body: GoalStatus, key: Key):
        return progress_service.goal_status(key, str(goal_id), body)

    @application.post("/api/goals/{goal_id}/delete")
    def delete_goal(goal_id: UUID, body: GoalLifecycle, key: Key):
        return progress_service.delete_goal(key, str(goal_id), body)

    @application.post("/api/goals/{goal_id}/restore")
    def restore_goal(goal_id: UUID, body: GoalLifecycle, key: Key):
        return progress_service.restore_goal(key, str(goal_id), body)

    @application.post("/api/goal-proposals")
    def create_goal_proposal(body: CreateGoalProposal, key: Key):
        return service.create_goal_proposal(key, body)

    @application.post("/api/proposals/{proposal_id}/replace")
    def replace_proposal(proposal_id: UUID, body: ReplaceProposal, key: Key):
        return service.replace_proposal(key, str(proposal_id), body)

    @application.get("/api/proposals/{proposal_id}")
    def saved_proposal(proposal_id: UUID):
        return service.proposal(str(proposal_id))

    @application.post("/api/proposals/{proposal_id}/confirm")
    def confirm_proposal(proposal_id: UUID, body: ConfirmProposal, key: Key):
        return service.confirm_proposal(key, str(proposal_id), body)

    @application.post("/api/proposals/{proposal_id}/reject")
    def reject_proposal(proposal_id: UUID, key: Key):
        return service.reject_proposal(key, str(proposal_id))

    @application.get("/api/records/{record_id}/memory-candidates")
    def memory_candidates(record_id: UUID):
        return memory_service.candidates(str(record_id))

    @application.post("/api/records/{record_id}/memory-proposals")
    def create_memory_preview(record_id: UUID, body: CreateMemoryProposal, key: Key):
        return memory_service.create_preview(key, str(record_id), body)

    @application.get("/api/memories")
    def memories(
        state: Literal["confirmed", "needs_review", "deleted"] = "confirmed",
        offset: Annotated[int, Query(ge=0, le=10000)] = 0,
        limit: Annotated[int, Query(ge=1, le=7)] = 7,
    ):
        return memory_service.listing(state, offset, limit)

    @application.get("/api/memories/{memory_id}")
    def memory_detail(
        memory_id: UUID,
        offset: Annotated[int, Query(ge=0, le=10000)] = 0,
        limit: Annotated[int, Query(ge=1, le=7)] = 7,
    ):
        return memory_service.detail(str(memory_id), offset, limit)

    @application.post("/api/memories/{memory_id}/proposals")
    def change_memory_preview(memory_id: UUID, body: ChangeMemoryProposal, key: Key):
        return memory_service.change_preview(key, str(memory_id), body)

    # Read-only context selection: no idempotency key, no command, no writes.
    @application.post("/api/memory-context/preview")
    def memory_context_preview(body: MemoryContextPreview):
        return memory_context_service.preview(body)

    @application.post("/api/memory-context/verify")
    def memory_context_verify(body: MemoryContextVerify):
        return memory_context_service.verify(body)

    return application


def create_desktop_api(settings: Settings) -> FastAPI:
    """Wire the desktop provider without contacting it until an explicit send."""
    credentials = Credentials(settings.database_path.parent.resolve())
    return create_app(
        settings,
        ai_credentials=credentials,
        ai_transport=DeepSeekTransport(credentials),
    )


app = create_app()
