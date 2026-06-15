"""
app/main.py
"""
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from app.core.config import settings
from app.core.database import create_tables

logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {settings.APP_NAME} [{settings.APP_ENV}]")
    try:
        await create_tables()
        logger.info("DB tables ready")
    except Exception as e:
        logger.error(f"DB error: {e}")
    try:
        from app.services.rag_service import get_rag
        await get_rag().ensure_collection()
        get_rag().embed(["warmup"])
        logger.info("Qdrant + embeddings ready")
    except Exception as e:
        logger.warning(f"Qdrant/embedding unavailable: {e}")
    logger.info(f"API ready → {settings.BACKEND_URL}{settings.API_PREFIX}/docs")
    yield
    logger.info("Shutdown")


app = FastAPI(
    title="VoicePlatform API",
    description="Multi-Tenant AI Calling SaaS — Pluggable LLM, TTS, STT, Telephony",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(CORSMiddleware,
    allow_origins=[settings.FRONTEND_URL, "http://localhost:3000"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=500)

from app.api.routes import router
app.include_router(router, prefix=settings.API_PREFIX)

@app.get("/", include_in_schema=False)
async def root():
    return {"service": settings.APP_NAME, "docs": "/docs", "health": f"{settings.API_PREFIX}/health"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.PORT, reload=settings.DEBUG)
