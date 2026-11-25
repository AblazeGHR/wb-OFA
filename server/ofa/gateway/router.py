"""`/v1` 路由汇总。`main.create_app()` 以 `prefix='/v1'` 挂载。

三种协议的端点都在这里：Chat Completions、Responses、Messages（含 count_tokens）。
各自模块只关心协议转换，选号/换号/记账统一在 `gateway/relay.py`。
"""
from __future__ import annotations

from fastapi import APIRouter

from . import anthropic, chat, models, responses

router = APIRouter()
router.include_router(chat.router)
router.include_router(responses.router)
router.include_router(anthropic.router)
router.include_router(models.router)

__all__ = ['router']
