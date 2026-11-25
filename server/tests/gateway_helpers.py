"""网关测试公共工具：上游 URL、SSE 响应构造、帧构造。

只被 `test_gateway_*` 使用；不放 fixture（fixture 在 conftest）。
"""
from __future__ import annotations

import json
from typing import Any, Iterable

import httpx

CN_BASE = 'https://copilot.tencent.com'
AI_BASE = 'https://www.workbuddy.ai'
CN_CHAT = f'{CN_BASE}/v2/chat/completions'
AI_CHAT = f'{AI_BASE}/v2/chat/completions'
CN_REFRESH = f'{CN_BASE}/v2/plugin/auth/token/refresh'
CN_MODELS = f'{CN_BASE}/console/enterprises/personal/models'
CN_V3 = f'{CN_BASE}/v3/config'
AI_MODELS = f'{AI_BASE}/v2/enterprises/personal/models'

SSE_HEADERS = {'content-type': 'text/event-stream'}


class ChunkStream(httpx.AsyncByteStream):
    """按给定分块产出响应体（respx 需要异步流才能保留块边界）。"""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self.chunks = list(chunks)
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def sse_response(*chunks: bytes, status: int = 200) -> httpx.Response:
    return httpx.Response(status, headers=SSE_HEADERS, stream=ChunkStream(chunks))


def frame(payload: dict[str, Any]) -> bytes:
    return f'data: {json.dumps(payload, ensure_ascii=False)}\n\n'.encode('utf-8')


DONE = b'data: [DONE]\n\n'


def delta_frame(
    content: str | None = None,
    *,
    reasoning: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
    model: str = 'glm-5.2',
    completion_id: str = 'chatcmpl-up-1',
) -> bytes:
    delta: dict[str, Any] = {}
    if content is not None:
        delta['content'] = content
    if reasoning is not None:
        delta['reasoning_content'] = reasoning
    if tool_calls is not None:
        delta['tool_calls'] = tool_calls
    return frame(
        {
            'id': completion_id,
            'object': 'chat.completion.chunk',
            'created': 1_700_000_000,
            'model': model,
            'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish_reason}],
        }
    )


def usage_frame(prompt: int = 11, completion: int = 7) -> bytes:
    return frame(
        {
            'id': 'chatcmpl-up-1',
            'object': 'chat.completion.chunk',
            'created': 1_700_000_000,
            'model': 'glm-5.2',
            'choices': [],
            'usage': {
                'prompt_tokens': prompt,
                'completion_tokens': completion,
                'total_tokens': prompt + completion,
            },
        }
    )


def json_error(status: int, body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(status, json=body)
