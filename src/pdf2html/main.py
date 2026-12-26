"""FastAPI application entry point, router wiring, static serving, and CLI runner."""

from __future__ import annotations

import argparse
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from pdf2html import __version__
from pdf2html.api.documents import router as documents_router
from pdf2html.api.providers import router as providers_router
from pdf2html.api.translate import router as translate_router
from pdf2html.config import Settings, get_settings
from pdf2html.services.storage import StorageService
from pdf2html.services.translator import TranslationOrchestrator, TranslatorRegistry


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application with all API routers and static UI."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        cfg.ensure_directories()
        yield

    app = FastAPI(
        title="pdf2html",
        version=__version__,
        description="Local PDF & Markdown to Korean HTML translator and dual-mode browser renderer.",
        lifespan=lifespan,
    )

    storage = StorageService(cfg)
    registry = TranslatorRegistry(cfg)
    orchestrator = TranslationOrchestrator(storage, registry, cfg)

    app.state.settings = cfg
    app.state.storage = storage
    app.state.translator_registry = registry
    app.state.orchestrator = orchestrator

    @app.get("/api/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.include_router(providers_router)
    app.include_router(documents_router)
    app.include_router(translate_router)

    web_dir = cfg.web_dir_path
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    else:

        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        async def root_placeholder() -> HTMLResponse:
            return HTMLResponse(
                content=(
                    "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
                    "<title>pdf2html</title></head><body>"
                    "<h1>pdf2html API Server</h1>"
                    "<p>Web UI files not found in <code>web/</code> yet. "
                    "Visit <a href='/docs'>/docs</a> or <a href='/api/health'>/api/health</a>.</p>"
                    "</body></html>"
                )
            )

    return app


app = create_app()


def run() -> None:
    """CLI entry point for launching the local pdf2html server."""
    parser = argparse.ArgumentParser(
        prog="pdf2html",
        description="Serve the local PDF & Markdown to Korean HTML web UI.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to a custom TOML configuration file (default: ./config.toml if present)",
    )
    parser.add_argument("--host", default=None, help="Bind host (overrides config.toml)")
    parser.add_argument(
        "--port", type=int, default=None, help="Bind port (overrides config.toml)"
    )
    parser.add_argument(
        "--reload", action="store_true", help="Enable auto-reload for development"
    )
    args = parser.parse_args()

    if args.config:
        os.environ["PDF2HTML_CONFIG"] = args.config
        get_settings.cache_clear()

    cfg = get_settings()
    host = args.host or cfg.host
    port = args.port or cfg.port

    uvicorn.run(
        "pdf2html.main:app",
        host=host,
        port=port,
        reload=args.reload,
    )


if __name__ == "__main__":
    run()
