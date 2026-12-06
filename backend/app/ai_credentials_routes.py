"""H02 local credential routes. Owner: WorkBuddy; main.py (Codex-owned) mounts the router.

Scope: store / clear the provider key in the local secure store and nothing else. These routes are
deliberately outside the budget stage — they never create a preparation, never touch the AI ledger,
never contact the network, and are not part of the generic Idempotency-Key receipt flow.

Trusted-session / Origin / CSRF protection comes from the existing main middleware exactly like
every other router. Responses never contain the submitted key or any part of it; errors use fixed
copy (the shared validation handler only reports field locations).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from backend.app.ai_service import AiService
from backend.app.errors import AppError


class CredentialSave(BaseModel):
    """Body for POST /api/ai/credential.

    ``key`` stays unstripped on purpose: whitespace or control characters must be rejected, not
    silently repaired. Nothing here is ever logged or echoed. ``extra="forbid"`` means an unexpected
    field is a schema rejection instead of being silently dropped.
    """

    model_config = ConfigDict(extra="forbid")

    key: Annotated[str, Field(max_length=4096)]
    expected_generation: Annotated[str, Field(max_length=64)]


class CredentialClear(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_generation: Annotated[str, Field(max_length=64)]


def canonical_generation(value: str) -> str:
    """Accept only the store's own generation form: canonical text of a UUID version 4.

    The storage module enforces the same rule (`ai_credentials._valid_generation`), so the route
    rejects with the identical code and fixed copy instead of letting a request pass here only to
    fail later with a different message.
    """
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError) as cause:
        raise AppError(
            "AI_CREDENTIAL_INVALID", "凭据配置身份无效，请刷新设置。", 422
        ) from cause
    if str(parsed) != value or parsed.version != 4:
        raise AppError("AI_CREDENTIAL_INVALID", "凭据配置身份无效，请刷新设置。", 422)
    return value


def _status_payload(status: dict) -> dict:
    """Only the three agreed fields leave this module."""
    return {
        "has_credential": bool(status.get("has_credential")),
        "credential_generation": str(status.get("credential_generation")),
        "supported": bool(status.get("supported")),
    }


def ai_credentials_router(service: AiService) -> APIRouter:
    router = APIRouter(prefix="/api/ai", tags=["ai-credentials"])

    @router.get("/credential")
    def get_credential():
        return _status_payload(service.credential_status())

    @router.post("/credential")
    def save_credential(body: CredentialSave):
        generation = canonical_generation(body.expected_generation)
        return _status_payload(service.save_credential(body.key, generation))

    @router.post("/credential/clear")
    def clear_credential(body: CredentialClear):
        generation = canonical_generation(body.expected_generation)
        return _status_payload(service.clear_credential(generation))

    return router
