
import asyncio
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from app.api.routes import router, processor
from app.api.notification_routes import (
    router as notification_router,
    record_run_notifications,
    record_run_failure_notification,
)
from app.api.report_routes import router as report_router
from app.utils.logging_config import logger
from app.config.settings import settings


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="AI Invoice Automation System - Phase 1"
)

# CORS: Allow frontend on different port. Restrict origins in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")
# Dashboard notifications
app.include_router(notification_router, prefix="/api")
# Report generation
app.include_router(report_router, prefix="/api")

_background_task = None


async def _background_processing_loop():
    """Poll inbox on fixed interval for automatic invoice processing."""
    interval_seconds = max(settings.background_processing_interval_minutes, 1) * 60
    logger.info(
        f"Background processing started - checking for new invoices every "
        f"{settings.background_processing_interval_minutes} minute(s)"
    )

    loop = asyncio.get_event_loop()

    while True:
        if processor.sync_paused:
            # Paused via POST /api/sync/stop - skip this cycle
            logger.debug("Background sync is paused - skipping this cycle")
        else:
            try:
                # Run sync in worker thread to avoid blocking event loop
                results = await loop.run_in_executor(None, processor.process_inbox)
                logger.info(f"Background processing run complete: {results}")
                # Dashboard notifications (never raises)
                await record_run_notifications(results)
            except Exception as e:
                logger.error(f"Background processing run failed: {str(e)}")
                await record_run_failure_notification(str(e))
                # Continue loop despite errors

        await asyncio.sleep(interval_seconds)


@app.on_event("startup")
async def startup_event():
    global _background_task
    logger.info(f"Starting {settings.app_name} v{settings.app_version}")

    if settings.enable_background_processing:
        _background_task = asyncio.create_task(_background_processing_loop())
    else:
        logger.info(
            "Background processing disabled. Set ENABLE_BACKGROUND_PROCESSING=true "
            "or use POST /api/process for manual runs."
        )


@app.on_event("shutdown")
async def shutdown_event():
    logger.info(f"Shutting down {settings.app_name}")
    if _background_task:
        _background_task.cancel()


@app.get("/")
async def root():
    return {
        "application": settings.app_name,
        "version": settings.app_version,
        "status": "running",
        "background_processing": settings.enable_background_processing,
        "background_processing_interval_minutes": settings.background_processing_interval_minutes,
        "description": "AI Invoice Automation System - Phase 1",
        "note": (
            "Background processing is running automatically."
            if settings.enable_background_processing
            else "Background processing disabled. Use POST /api/process or set "
                 "ENABLE_BACKGROUND_PROCESSING=true in .env."
        )
    }


# Serve built React UI from this process (no separate web server needed)
# Registered LAST - does not affect / route above
_ui_dist = Path(__file__).resolve().parent.parent / "invoice-ui" / "dist"
if _ui_dist.is_dir():
    logger.info(f"Serving built UI from {_ui_dist}")
    app.mount("/assets", StaticFiles(directory=_ui_dist / "assets"), name="ui-assets")

    @app.get("/{full_path:path}")
    async def _serve_ui(full_path: str):
        # SPA fallback: client-side routes handled by React Router
        return FileResponse(_ui_dist / "index.html")
else:
    logger.info(
        f"No built UI found at {_ui_dist} - only API served. Run "
        "`npm run build` in invoice-ui/ to serve UI from here."
    )