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


def parse_sse_events(raw: bytes) -> list[tuple[str, dict[str, Any]]]:
    """把带 `event:` 行的 SSE 响应体解析成 [(事件名, 载荷)]。

    chat 协议的裸 `data:` 帧（无 event 行）返回事件名为空串，便于两类断言共存。
    """
    events: list[tuple[str, dict[str, Any]]] = []
    text = raw.decode('utf-8', 'replace').replace('\r\n', '\n')
    for block in text.split('\n\n'):
        if not block.strip():
            continue
        name = ''
        data_lines: list[str] = []
        for line in block.split('\n'):
            if line.startswith('event:'):
                name = line[6:].strip()
            elif line.startswith('data:'):
                data_lines.append(line[5:].lstrip())
        if not data_lines:
            continue
        payload = '\n'.join(data_lines)
        if payload == '[DONE]':
            events.append((name, {'done': True}))
            continue
        try:
            events.append((name, json.loads(payload)))
        except ValueError:
            continue
    return events


def event_names(raw: bytes) -> list[str]:
    return [name for name, _payload in parse_sse_events(raw)]
