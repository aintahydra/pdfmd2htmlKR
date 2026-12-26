"""Translation provider discovery endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from pdf2html.api.deps import get_app_settings, get_registry
from pdf2html.config import Settings
from pdf2html.models.translation import ProviderStatus
from pdf2html.services.translator import TranslatorRegistry

router = APIRouter(prefix="/api", tags=["providers"])


class ProvidersResponse(BaseModel):
    """Response payload for GET /api/providers."""

    default_provider: str
    providers: list[ProviderStatus]


@router.get("/providers", response_model=ProvidersResponse)
async def list_providers(
    settings: Settings = Depends(get_app_settings),
    registry: TranslatorRegistry = Depends(get_registry),
) -> ProvidersResponse:
    """Probe all configured translation providers concurrently and return their status/models."""
    statuses = await registry.probe_all()
    return ProvidersResponse(
        default_provider=settings.default_provider,
        providers=statuses,
    )
