"""Built-in agent tool manifest."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import Settings
from app.deps import get_settings_dep
from app.schemas import ToolInfo
from app.services.tools import ToolExecutor

router = APIRouter(prefix="/api/tools", tags=["tools"])


@router.get("", response_model=list[ToolInfo])
def list_tools(settings: Settings = Depends(get_settings_dep)):
    return ToolExecutor(settings, include_knowledge=True).tool_infos()
