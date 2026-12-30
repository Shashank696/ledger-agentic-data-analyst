"""FastAPI application entrypoint for Agentic Data Analyst."""

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.business_routes import router as business_router
from app.api.routes import router
from app.core.config import get_settings
from app.db.connection import ensure_readonly_grants
from app.db.models import init_db

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        init_db()
        logger.info("Metadata tables initialized successfully.")
        ensure_readonly_grants()
    except Exception as exc:
        logger.warning(
            "Database initialization skipped at startup (check backend/.env): %s", exc
        )
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Upload messy CSV/Excel data and ask plain-English questions backed by safe read-only SQL, analytics tools, and Plotly charts.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(business_router)
