from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date as _date
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHIVE_DIR = REPO_ROOT / "archive"
TEMPLATES_DIR = REPO_ROOT / "templates"

load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class Config:
    gmail_user: str
    gmail_app_password: str
    email_to: str
    claude_bin: str

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            gmail_user=os.environ.get("GMAIL_USER", ""),
            gmail_app_password=os.environ.get("GMAIL_APP_PASSWORD", ""),
            email_to=os.environ.get("EMAIL_TO", ""),
            claude_bin=os.environ.get("CLAUDE_BIN", "claude"),
        )

    def require_email(self) -> None:
        missing = [
            k for k, v in {
                "GMAIL_USER": self.gmail_user,
                "GMAIL_APP_PASSWORD": self.gmail_app_password,
                "EMAIL_TO": self.email_to,
            }.items() if not v
        ]
        if missing:
            raise RuntimeError(
                f"Missing env vars: {', '.join(missing)}. "
                f"Copy .env.example to .env and fill it in."
            )


def archive_dir_for(d: _date) -> Path:
    out = ARCHIVE_DIR / d.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    return out
