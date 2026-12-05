import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import get_settings
from app.core.metrics import router as metrics_router
from app.core.observability import RequestIdMiddleware, configure_logging
from app.core.tracing import setup_tracing
from app.db import engine, init_db
from app.features import feature_routers, load_models, start_workers, stop_workers

load_models()

configure_logging()


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Applies Alembic migrations on startup unless DB_AUTO_MIGRATE=false (see app.db.init_db).
    if len(get_settings().jwt_secret) < 32:
        logging.warning("JWT_SECRET is short or default; set a random 32+ char value in .env before deploying.")
    await init_db()
    start_workers()  # e.g. knowledge ingestion; each checks its own *_WORKER_ENABLED setting
    yield
    await stop_workers()


settings = get_settings()
app = FastAPI(title=f"{settings.app_name} API", version="0.1.0", lifespan=lifespan)

# Auth is bearer-token based (no cookies), so permissive CORS is safe and lets the widget
# run on customer sites. Per-widget origin allowlists are enforced in the widget router.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id"],
)
app.add_middleware(RequestIdMiddleware)  # outermost: every response gets the ID
setup_tracing(app, engine)  # only with OTEL_EXPORTER_OTLP_ENDPOINT set

app.include_router(metrics_router)  # GET /metrics, 404 unless METRICS_ENABLED

for feature_router in feature_routers():
    app.include_router(feature_router, prefix="/api")


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok"}


@app.get("/demo/widget", include_in_schema=False)
async def widget_demo():
    """Tiny test page for the web widget: /demo/widget?key=wk_..."""
    return FileResponse("static/widget-demo.html")
