"""Local runtime settings. Launch credentials are never persisted."""

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    database_path: Path = ROOT / "data" / "pgo.sqlite3"
    web_origin: str = "http://127.0.0.1:5173"
    launch_secret: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    @classmethod
    def from_environment(cls) -> "Settings":
        return cls(
            database_path=Path(os.environ.get("PGO_DATA_DIR", ROOT / "data")) / "pgo.sqlite3",
            launch_secret=os.environ.get("PGO_LAUNCH_SECRET") or secrets.token_urlsafe(32),
        )
