"""Shared FastAPI dependency helpers and path parameter validators."""

from __future__ import annotations

from fastapi import HTTPException, Request

from pdf2html.config import Settings
from pdf2html.services.storage import StorageService, validate_doc_id
from pdf2html.services.translator import TranslationOrchestrator, TranslatorRegistry


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_storage(request: Request) -> StorageService:
    return request.app.state.storage


def get_registry(request: Request) -> TranslatorRegistry:
    return request.app.state.translator_registry


def get_orchestrator(request: Request) -> TranslationOrchestrator:
    return request.app.state.orchestrator


def validated_doc_id(doc_id: str) -> str:
    """Validate 12-char hex doc_id or raise HTTP 400."""
    try:
        return validate_doc_id(doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
