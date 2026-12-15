"""FastAPI application entry point."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from .api import router as api_router

ROOT = Path(__file__).resolve().parents[2]
app = FastAPI(title="SafarLink Express", version="0.1.0")
app.include_router(api_router)
app.mount("/assets", StaticFiles(directory=ROOT / "frontend" / "assets"), name="assets")


@app.get("/", include_in_schema=False)
async def homepage():
    return FileResponse(ROOT / "frontend" / "index.html")


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Confirm that the API can respond without requiring database services."""
    return {"status": "ok"}
