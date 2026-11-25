"""`/v1` 路由汇总。`main.create_app()` 以 `prefix='/v1'` 挂载。

本片只注册 Chat Completions 与 Models；Responses / Anthropic Messages 在后续片接入，
接入时同样挂在这里，保持「/v1 一个出口」的结构。
"""
from __future__ import annotations

from fastapi import APIRouter

from . import chat, models

router = APIRouter()
router.include_router(chat.router)
router.include_router(models.router)

__all__ = ['router']
