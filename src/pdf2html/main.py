"""FastAPI application entry point and CLI runner."""

from __future__ import annotations

import argparse
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI

from pdf2html import __version__
from pdf2html.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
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
    app.state.settings = cfg

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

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
    parser.add_argument("--port", type=int, default=None, help="Bind port (overrides config.toml)")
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
