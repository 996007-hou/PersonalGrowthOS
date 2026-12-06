"""Maintenance request models and fixed limits (R1 §3.2)."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

PAGE_SIZE = 7
MAX_DATABASE_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_BYTES = 65 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024
MAX_ACTIVE_STAGINGS = 8
MAX_COMPRESSION_RATIO = 200
PREVIEW_SECONDS = 600
APP_VERSION = "0.1.0"
BACKUP_FORMAT = "PersonalGrowthOS-backup"
EXPORT_FORMAT = "PersonalGrowthOS-export"
FORMAT_VERSION = 1

ExportScope = Literal["goals", "records", "facts", "memories"]
ArtifactKind = Literal["export", "backup", "safety"]


class Artifact(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    kind: ArtifactKind
    filename: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(strict=True, ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: str = Field(min_length=1, max_length=64)


class ExportRequest(BaseModel):
    scopes: list[ExportScope] = Field(min_length=1, max_length=4)
    expected_revision: int = Field(strict=True, ge=0)


class BackupRequest(BaseModel):
    expected_revision: int = Field(strict=True, ge=0)


class RestoreConfirmRequest(BaseModel):
    request_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: int = Field(strict=True, ge=0)
    # Strictly boolean True; the number 1 and truthy strings are rejected.
    acknowledge_replace: bool = Field(strict=True)
    acknowledge_history: bool = Field(strict=True)

    @model_validator(mode="after")
    def require_explicit_true(self):
        if self.acknowledge_replace is not True or self.acknowledge_history is not True:
            raise ValueError("acknowledge_replace 与 acknowledge_history 必须为 true")
        return self
