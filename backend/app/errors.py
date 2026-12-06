"""Safe errors intended for the local interface."""

from typing import Any


class AppError(Exception):
    def __init__(
        self, code: str, message: str, status: int = 422, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}
