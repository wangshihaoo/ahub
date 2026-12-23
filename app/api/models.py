"""Dynamic model catalog from the configured OpenAI API key."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.deps import get_openai_service
from app.schemas import ModelInfo
from app.services.openai_service import OpenAIService

router = APIRouter(prefix="/api/models", tags=["models"])


@router.get("", response_model=list[ModelInfo])
async def list_models(service: OpenAIService = Depends(get_openai_service)):
    return await service.list_models()
