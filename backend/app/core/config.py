"""Centralized application settings loaded from environment variables."""

from functools import lru_cache
import logging
import os
from pathlib import Path
from typing import List

from dotenv import load_dotenv
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger(__name__)


def _normalize_db_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = url.strip().strip('"').strip("'")
    if not cleaned:
        return None
    # Heroku/Render/Supabase sometimes use postgres:// which SQLAlchemy 2 rejects.
    if cleaned.startswith("postgres://"):
        cleaned = cleaned.replace("postgres://", "postgresql+psycopg2://", 1)
    # SQLAlchemy 2.1+ defaults plain postgresql:// to psycopg3 (psycopg); use installed psycopg2-binary.
    elif cleaned.startswith("postgresql://"):
        cleaned = cleaned.replace("postgresql://", "postgresql+psycopg2://", 1)
    return cleaned


class Settings(BaseModel):
    app_name: str = "Agentic Data Analyst"
    environment: str = Field(default_factory=lambda: os.getenv("ENVIRONMENT", "development"))
    log_level: str = Field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))

    # Database URLs (dual-role security model)
    ingest_db_url: str | None = Field(
        default_factory=lambda: _normalize_db_url(os.getenv("INGEST_DB_URL"))
        or _normalize_db_url(os.getenv("DATABASE_URL"))
    )
    readonly_db_url: str | None = Field(
        default_factory=lambda: _normalize_db_url(os.getenv("READONLY_DB_URL"))
        or _normalize_db_url(os.getenv("DATABASE_URL"))
    )

    # LLM settings
    llm_provider: str = Field(default_factory=lambda: os.getenv("LLM_PROVIDER", "auto").strip().lower())
    llm_timeout_seconds: float = Field(default_factory=lambda: float(os.getenv("LLM_TIMEOUT_SECONDS", "12")))
    gemini_api_key: str | None = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY") or None)
    llm_model: str = Field(default_factory=lambda: os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"))
    groq_api_key: str | None = Field(default_factory=lambda: os.getenv("GROQ_API_KEY") or None)
    groq_model: str = Field(default_factory=lambda: os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"))

    # Limits & guardrails
    max_upload_mb: int = Field(default_factory=lambda: int(os.getenv("MAX_UPLOAD_MB", "20")))
    max_upload_rows: int = Field(default_factory=lambda: int(os.getenv("MAX_UPLOAD_ROWS", "100000")))
    max_sql_rows: int = Field(default_factory=lambda: int(os.getenv("MAX_SQL_ROWS", "500")))
    sql_timeout_ms: int = Field(default_factory=lambda: int(os.getenv("SQL_TIMEOUT_MS", "5000")))
    max_agent_retries: int = Field(default_factory=lambda: int(os.getenv("MAX_AGENT_RETRIES", "2")))
    dataset_ttl_days: int = Field(default_factory=lambda: int(os.getenv("DATASET_TTL_DAYS", "30")))

    # Uploads temp directory
    upload_dir: Path = BASE_DIR / "uploads"

    # CORS
    allowed_origins: List[str] = Field(
        default_factory=lambda: [
            origin.strip()
            for origin in os.getenv(
                "ALLOWED_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173",
            ).split(",")
            if origin.strip()
        ]
    )

    @property
    def uses_separate_db_roles(self) -> bool:
        return bool(self.ingest_db_url and self.readonly_db_url and self.ingest_db_url != self.readonly_db_url)

    @property
    def is_postgres(self) -> bool:
        return bool(self.ingest_db_url and self.ingest_db_url.startswith("postgresql"))

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    if settings.ingest_db_url and not settings.uses_separate_db_roles and settings.is_postgres:
        logger.warning(
            "INGEST_DB_URL and READONLY_DB_URL are identical (or using DATABASE_URL fallback). "
            "Configure separate PostgreSQL roles for production using backend/sql/roles_setup.sql."
        )
    return settings
