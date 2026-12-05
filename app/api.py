"""Web server of the dashboard: a small JSON API plus the static page.

Routes
* ``GET /``                 the page (app/static/index.html, CSS and JavaScript)
* ``GET /api/dashboard``    everything the page shows, see app/data.py
* ``POST /api/feedback``    a message from the feedback form, see app/feedback.py
* ``GET /health``           for the container health check

Start locally with ``uvicorn app.api:app --port 8050``. In the container the
same app runs with two uvicorn workers behind Caddy.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config, data, feedback

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="Neckar Pegel", docs_url=None, redoc_url=None, openapi_url=None)

_cache: dict = {"at": 0.0, "value": None}
_cache_lock = threading.Lock()


def _cached_snapshot() -> dict:
    """Reuse one database answer for a few seconds, so many open pages cost one query."""
    with _cache_lock:
        if _cache["value"] is not None and time.monotonic() - _cache["at"] < config.CACHE_SECONDS:
            return _cache["value"]
    value = data.snapshot()
    value["refresh_seconds"] = config.REFRESH_SECONDS
    with _cache_lock:
        _cache.update(at=time.monotonic(), value=value)
    return value


@app.get("/api/dashboard")
def dashboard() -> JSONResponse:
    try:
        body = _cached_snapshot()
    except Exception:  # noqa: BLE001  (the page shows a friendly message instead)
        logger.exception("Could not load dashboard data")
        return JSONResponse({"error": "Daten können gerade nicht geladen werden."}, status_code=503,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


class FeedbackIn(BaseModel):
    category: str | None = Field(default=None, max_length=40)
    comment: str | None = Field(default=None, max_length=feedback.MAX_COMMENT + 100)
    email: str | None = Field(default=None, max_length=feedback.MAX_EMAIL + 10)
    website: str | None = Field(default=None, max_length=500)  # hidden honeypot field
    shown_level_cm: float | None = None
    shown_issued_at: str | None = Field(default=None, max_length=40)
    shown_observed_at: str | None = Field(default=None, max_length=40)


def _client_ip(request: Request) -> str:
    """Client address; behind Caddy the first entry of X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "")


@app.post("/api/feedback")
def send_feedback(body: FeedbackIn, request: Request) -> JSONResponse:
    context = {  # what the person saw when sending (no browser or device details)
        "observed_cm": body.shown_level_cm,
        "observed_at": body.shown_observed_at,
        "issued_at": body.shown_issued_at,
        "source": config.DATA_PROVIDER,
    }
    result = feedback.submit(body.category, body.comment, body.email, body.website, _client_ip(request), context)
    return JSONResponse({"ok": result.ok, "message": result.message}, status_code=200 if result.ok else 400)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
