"""`POST /v1/chat/completions`：OpenAI 语义的流式/非流式转发。

要点：

- **流式真透传**：`stream=true` 时逐块 `yield` 上游字节，绝不整包缓冲；首字节延迟
  按第一块数据计时，结束时报总耗时。
- **非流式自己聚合**：上游只支持流式，网关把 SSE 的 delta 拼回 `chat.completion`，
  `tool_calls` 按 index 合并 `function.arguments`，`reasoning_content` 原样保留。
- **换号 / 401 刷新 / 记账**：全部交给 `relay.ChatRelay`（responses 与 messages
  两个协议共用同一条编排，见 `gateway/relay.py`）。

隐私：日志里只有 `key.prefix`、`account_id`、昵称与掩码 uid；请求/响应正文不落盘。
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, AsyncIterator, Mapping

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..api.deps import get_runtime
from ..runtime import Runtime
from ..security.redact import scrub
from . import errors
from . import upstream as gateway_upstream
from .auth import ApiKeyContext, require_api_key
from .relay import (
    PROTOCOL_CHAT,
    ChatRelay,
    SSEDecoder,
    client_ip,
    explicit_session_hint,
    read_json_body,
    sse_headers,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=['gateway'])

STREAM_MEDIA_TYPE = 'text/event-stream'


# ── 请求校验 ─────────────────────────────────────────────
def validate_chat_payload(payload: Mapping[str, Any]) -> tuple[str, bool]:
    model = payload.get('model')
    if not isinstance(model, str) or not model.strip():
        raise errors.invalid_request("Missing required parameter: 'model'.", param='model')
    messages = payload.get('messages')
    if not isinstance(messages, list) or not messages:
        raise errors.invalid_request("Missing required parameter: 'messages'.", param='messages')
    return model.strip(), bool(payload.get('stream'))


# ── 聚合（非流式 + responses 的非流式复用）────────────────
def _decode_delta_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(
            str(part.get('text') or '')
            for part in content
            if isinstance(part, Mapping) and part.get('type') in (None, 'text')
        )
    return ''


class CompletionAccumulator:
    """把 Chat SSE delta 拼成一条 `chat.completion`（tool_calls 按 index 合并）。"""

    def __init__(self, model: str) -> None:
        self.model = model
        self.id = ''
        self.created: int | None = None
        self.content: list[str] = []
        self.reasoning: list[str] = []
        self.tool_calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] = {}
        self.saw_data = False

    def feed_frame(self, frame: Mapping[str, Any]) -> None:
        if not isinstance(frame, Mapping):
            return
        if frame.get('error'):
            raise errors.upstream_error(str(frame.get('error'))[:300])
        self.saw_data = True
        if not self.id and isinstance(frame.get('id'), str):
            self.id = frame['id']
        if self.created is None and isinstance(frame.get('created'), int):
            self.created = frame['created']
        usage = frame.get('usage')
        if isinstance(usage, Mapping) and usage:
            self.usage = dict(usage)
        choices = frame.get('choices')
        if not isinstance(choices, list) or not choices:
            return
        choice = choices[0]
        if not isinstance(choice, Mapping):
            return
        if choice.get('finish_reason'):
            self.finish_reason = str(choice['finish_reason'])
        delta = choice.get('delta')
        if not isinstance(delta, Mapping):
            message = choice.get('message')
            delta = message if isinstance(message, Mapping) else None
        if not isinstance(delta, Mapping):
            return
        text = _decode_delta_content(delta.get('content'))
        if text:
            self.content.append(text)
        reasoning = delta.get('reasoning_content')
        if not isinstance(reasoning, str):
            reasoning = delta.get('reasoning')
        if isinstance(reasoning, str) and reasoning:
            self.reasoning.append(reasoning)
        calls = delta.get('tool_calls')
        if isinstance(calls, list):
            for position, call in enumerate(calls):
                if not isinstance(call, Mapping):
                    continue
                index = call.get('index')
                if not isinstance(index, int):
                    index = position
                entry = self.tool_calls.setdefault(
                    index, {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}}
                )
                if isinstance(call.get('id'), str) and call['id']:
                    entry['id'] = call['id']
                if isinstance(call.get('type'), str) and call['type']:
                    entry['type'] = call['type']
                function = call.get('function')
                if isinstance(function, Mapping):
                    name = function.get('name')
                    if isinstance(name, str) and name and not entry['function']['name']:
                        entry['function']['name'] = name
                    arguments = function.get('arguments')
                    if isinstance(arguments, str) and arguments:
                        entry['function']['arguments'] += arguments

    def feed_payload(self, payload: str) -> bool:
        """吃一帧原始载荷；返回 False 表示收到 `[DONE]`。"""
        if payload == '[DONE]':
            return False
        try:
            frame = json.loads(payload)
        except ValueError:
            return True
        self.feed_frame(frame)
        return True

    def build(self) -> dict[str, Any]:
        content = ''.join(self.content)
        message: dict[str, Any] = {'role': 'assistant', 'content': content or None}
        if self.reasoning:
            message['reasoning_content'] = ''.join(self.reasoning)
        if self.tool_calls:
            message['tool_calls'] = [self.tool_calls[index] for index in sorted(self.tool_calls)]
            message['content'] = content or None
        finish_reason = self.finish_reason or ('tool_calls' if self.tool_calls else 'stop')
        body: dict[str, Any] = {
            'id': self.id or f'chatcmpl-{uuid.uuid4().hex[:24]}',
            'object': 'chat.completion',
            'created': self.created if self.created is not None else int(time.time()),
            'model': self.model,
            'choices': [{'index': 0, 'message': message, 'finish_reason': finish_reason, 'logprobs': None}],
        }
        if self.usage:
            body['usage'] = self.usage
        return body


async def collect_accumulator(relay: ChatRelay) -> CompletionAccumulator:
    """把 relay 的上游流吃完并拼成 accumulator（不负责 finish）。"""
    accumulator = CompletionAccumulator(relay.model)
    try:
        async for frame in relay.iter_frames():
            accumulator.feed_frame(frame)
    finally:
        # 上游的 usage 在末帧（include_usage）；没给就保持 0，不编造。
        relay.set_usage(accumulator.usage)
    return accumulator


# ── 响应 ────────────────────────────────────────────────
def _error_event(message: str, code: str = 'upstream_error') -> bytes:
    payload = {'error': {'message': scrub(message), 'type': 'api_error', 'code': code}}
    return f'data: {json.dumps(payload, ensure_ascii=False)}\n\n'.encode('utf-8')


def _scan_chunk(relay: ChatRelay, chunk: bytes, decoder: SSEDecoder) -> None:
    """只解析可能带 usage/credit 的**帧**（末帧），不缓存响应体。

    判据必须落在解码后的帧上、而不是原始 chunk 上：一帧可能被 TCP 切成两块，
    按 chunk 判会把「前半块含 credit、后半块才是完整帧」这种情形漏掉
    （解码器里留着半帧，后续块不含关键字就再也不会被解析）。
    """
    for payload in decoder.feed(chunk):
        if payload == '[DONE]':
            continue
        if 'credit' not in payload and '"usage"' not in payload:
            continue
        try:
            frame = json.loads(payload)
        except ValueError:
            continue
        if isinstance(frame, dict):
            relay.capture_frame(frame)


def streaming_response(relay: ChatRelay) -> StreamingResponse:
    """chat 协议的原始字节透传响应。"""

    async def generate() -> AsyncIterator[bytes]:
        usage_decoder = SSEDecoder()
        ok = True
        try:
            async for chunk in relay.iter_bytes():
                _scan_chunk(relay, chunk, usage_decoder)
                yield chunk
        except Exception as exc:  # noqa: BLE001 - 已经回了 200，只能以 SSE 错误帧收尾
            ok = False
            log.warning(
                '流式中断 account=%s key=%s err=%s',
                relay.selection.account_id if relay.selection else '-',
                relay.key.label,
                type(exc).__name__,
            )
            if relay.selection is not None:
                relay.runtime.gateway.pool.penalize(
                    relay.selection.account_id,
                    gateway_upstream.KIND_TRANSPORT,
                    model=relay.model,
                    reason=f'stream aborted: {type(exc).__name__}',
                )
            yield _error_event('Upstream stream aborted; please retry.', 'upstream_stream_aborted')
            yield b'data: [DONE]\n\n'
        finally:
            await relay.finish(ok=ok, status_code=200 if ok else 502, error_code='' if ok else 'stream_aborted')

    return StreamingResponse(
        generate(), status_code=200, media_type=STREAM_MEDIA_TYPE, headers=relay.stream_headers()
    )


# ── 路由 ────────────────────────────────────────────────
@router.post('/chat/completions')
async def chat_completions(
    request: Request,
    runtime: Runtime = Depends(get_runtime),
    key: ApiKeyContext = Depends(require_api_key),
) -> Any:
    payload = await read_json_body(request)
    requested, stream_requested = validate_chat_payload(payload)
    # 别名只影响出站模型名：日志记真实模型，别名走响应头（X-OFA-Model-Alias）。
    model, model_alias = runtime.gateway.prefs.resolve(requested)
    runtime.gateway.keys.check_model_names(key, requested, model)
    variant = runtime.gateway.keys.check_variant(key)

    relay = ChatRelay(
        runtime,
        key,
        protocol=PROTOCOL_CHAT,
        model=model,
        model_alias=model_alias,
        client_ip=client_ip(request),
        stream_requested=stream_requested,
    )
    try:
        # 出站必须用真实模型：别名只影响客户端看到的请求名。
        await relay.open(
            {**payload, 'model': model},
            variant=variant,
            session_key=explicit_session_hint(request, payload),
        )
    except errors.GatewayError as exc:
        await relay.finish(ok=False, status_code=exc.status_code, error_code=exc.code or 'error')
        raise

    if stream_requested:
        return streaming_response(relay)

    try:
        accumulator = await collect_accumulator(relay)
    except errors.GatewayError as exc:
        await relay.finish(ok=False, status_code=exc.status_code, error_code=exc.code or 'error')
        raise
    await relay.finish(ok=True, status_code=200)
    return JSONResponse(accumulator.build(), headers=relay.response_headers())


