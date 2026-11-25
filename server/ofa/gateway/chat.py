"""`POST /v1/chat/completions`：OpenAI 语义的流式/非流式转发。

要点：

- **流式真透传**：`stream=true` 时逐块 `yield` 上游字节，绝不整包缓冲；首字节延迟
  按第一块数据计时，结束时报总耗时。
- **非流式自己聚合**：上游只支持流式，网关把 SSE 的 delta 拼回 `chat.completion`，
  `tool_calls` 按 index 合并 `function.arguments`，`reasoning_content` 原样保留。
- **换号**：单请求最多尝试 `gateway_max_attempts` 个账号（首次 + 最多 2 次换号）。
  只有「请求级错误」（上下文超限、内容审核、body 非法、模型不存在）才直接返回，
  其余错误给账号上冷却后换下一个。
- **401 刷新**：上游 401 时用 `refreshToken` 换新 token 并**原子**写回
  `account_secrets`，同一账号内重试一次；刷新失败则标记 `need_relogin` 并换号。

隐私：日志里只有 `key.prefix`、`account_id`、昵称与掩码 uid；请求/响应正文不落盘。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any, AsyncIterator, Mapping

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..api.deps import get_runtime
from ..ids import iso_after
from ..runtime import Runtime
from ..security import dpapi
from ..security.redact import scrub
from . import errors
from . import upstream as gateway_upstream
from .auth import ApiKeyContext, require_api_key
from .pool import NoAccountAvailable, Selection

log = logging.getLogger(__name__)

router = APIRouter(tags=['gateway'])

STREAM_MEDIA_TYPE = 'text/event-stream'
#: 单帧 SSE 的缓冲上限（防畸形上游把内存吃光）；超限丢弃残留并记一次警告。
MAX_FRAME_BUFFER = 1 << 20


# ── SSE 解析（只保留未完成的一帧，不缓存整包）─────────────
class SSEDecoder:
    """增量 SSE 解码：喂 chunk，出 `data:` 载荷字符串（`[DONE]` 原样返回）。"""

    def __init__(self, limit: int = MAX_FRAME_BUFFER) -> None:
        self._buffer = b''
        self._limit = limit

    def feed(self, chunk: bytes) -> list[str]:
        if not chunk:
            return []
        self._buffer += chunk.replace(b'\r\n', b'\n')
        payloads: list[str] = []
        while True:
            index = self._buffer.find(b'\n\n')
            if index < 0:
                break
            block, self._buffer = self._buffer[:index], self._buffer[index + 2 :]
            payload = _payload_from_block(block)
            if payload is not None:
                payloads.append(payload)
        if len(self._buffer) > self._limit:
            log.warning('SSE 单帧超过 %s 字节，已丢弃残留缓冲', self._limit)
            self._buffer = b''
        return payloads


def _payload_from_block(block: bytes) -> str | None:
    lines = block.split(b'\n')
    data = []
    for line in lines:
        if line.startswith(b'data:'):
            data.append(line[5:].lstrip())
    if not data:
        return None
    return b'\n'.join(data).decode('utf-8', 'replace')


def _first_data_offset(chunk: bytes) -> bool:
    """该块是否已经带来可展示的数据（用于首字延迟）。"""
    return bool(chunk.strip())


# ── 请求解析 ─────────────────────────────────────────────
async def _read_payload(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - 任何解析失败都是客户端错误
        raise errors.invalid_request('Request body must be valid JSON.') from None
    if not isinstance(payload, dict):
        raise errors.invalid_request('Request body must be a JSON object.')
    return payload


def _validate(payload: Mapping[str, Any]) -> tuple[str, bool]:
    model = payload.get('model')
    if not isinstance(model, str) or not model.strip():
        raise errors.invalid_request("Missing required parameter: 'model'.", param='model')
    messages = payload.get('messages')
    if not isinstance(messages, list) or not messages:
        raise errors.invalid_request("Missing required parameter: 'messages'.", param='messages')
    stream = bool(payload.get('stream'))
    return model.strip(), stream


def _session_key(request: Request, payload: Mapping[str, Any]) -> str:
    """会话键：显式会话头优先，否则用「模型 + 首条用户消息」的哈希。

    只存哈希，不保存 prompt 原文；同一会话的多轮请求因此能粘到同一账号。
    """
    explicit = (
        request.headers.get('x-session-id')
        or payload.get('conversation_id')
        or payload.get('conversationId')
        or payload.get('session_id')
    )
    if explicit:
        return hashlib.sha256(f'hdr\x1f{explicit}'.encode('utf-8')).hexdigest()[:32]
    messages = payload.get('messages')
    if not isinstance(messages, list):
        return ''
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        if str(message.get('role') or '') != 'user':
            continue
        content = message.get('content')
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = [
                str(part.get('text') or '')
                for part in content
                if isinstance(part, Mapping) and part.get('type') in (None, 'text')
            ]
            text = ''.join(parts)
        else:
            text = json.dumps(content, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(f'{payload.get("model")}\x1f{text}'.encode('utf-8')).hexdigest()[:32]
    return ''


def _client_ip(request: Request) -> str:
    client = request.client
    return '' if client is None else str(client.host or '')


# ── 打开上游（含 401 刷新）────────────────────────────────
async def _open_with_refresh(
    runtime: Runtime,
    selection: Selection,
    secrets: dict[str, Any],
    body: Mapping[str, Any],
    *,
    conversation_id: str,
    client_ip: str,
) -> tuple[gateway_upstream.UpstreamStream, dict[str, Any]]:
    """打开上游流；401 时刷新 token 并重试一次（同一账号）。"""
    try:
        stream = await runtime.gateway.upstream.open_chat(
            variant=selection.variant,
            secrets=secrets,
            body=body,
            conversation_id=conversation_id,
            client_ip=client_ip,
        )
        return stream, secrets
    except gateway_upstream.UpstreamFailure as failure:
        if failure.kind not in (gateway_upstream.KIND_UNAUTHORIZED, gateway_upstream.KIND_SESSION_DEAD):
            raise
        refreshed = await runtime.gateway.upstream.refresh_token(
            variant=selection.variant, secrets=secrets
        )
        if refreshed is None:
            raise failure
        _persist_refreshed_tokens(runtime, selection.account_id, secrets, refreshed)
        log.info('token 已刷新 account=%s variant=%s', selection.account_id, selection.variant)
        stream = await runtime.gateway.upstream.open_chat(
            variant=selection.variant,
            secrets=refreshed,
            body=body,
            conversation_id=conversation_id,
            client_ip=client_ip,
        )
        return stream, refreshed


def _persist_refreshed_tokens(
    runtime: Runtime, account_id: str, old: Mapping[str, Any], refreshed: Mapping[str, Any]
) -> None:
    """原子写回：refreshToken 未变才覆盖（并发刷新时后到者放弃）。"""
    expires_in = refreshed.get('expires_in')
    expires_at = iso_after(expires_in) if isinstance(expires_in, int) and expires_in > 0 else None
    payload = dict(refreshed)
    payload.pop('expires_in', None)
    if expires_at:
        payload['expires_at'] = expires_at
    try:
        written = runtime.store.update_tokens(
            account_id,
            secrets=payload,
            token_expires_at=expires_at,
            expect_refresh_token=str(old.get('refresh_token') or ''),
        )
    except dpapi.DpapiError as exc:
        log.warning('刷新后的凭据写回失败 account=%s err=%s', account_id, type(exc).__name__)
        return
    if not written:
        log.info('并发刷新已生效，本次不覆盖 account=%s', account_id)


# ── 错误映射 ─────────────────────────────────────────────
def _map_failure(failure: gateway_upstream.UpstreamFailure) -> errors.GatewayError:
    kind = failure.kind
    message = scrub(failure.message)
    if kind == gateway_upstream.KIND_HARD_CREDIT:
        return errors.GatewayError(
            429,
            message or 'Upstream account has no credits left.',
            type='insufficient_quota',
            code='insufficient_quota',
        )
    if kind == gateway_upstream.KIND_SOFT_RATE:
        return errors.rate_limited(message or 'Upstream is rate limiting requests; retry later.', failure.retry_after)
    if kind == gateway_upstream.KIND_MODEL_BLOCKED:
        return errors.GatewayError(
            404,
            message or 'The requested model is not available on this account.',
            code='model_not_found',
            param='model',
        )
    if kind == gateway_upstream.KIND_PROMPT_TOO_LONG:
        return errors.GatewayError(
            400,
            message or 'This model maximum context length exceeded.',
            code='context_length_exceeded',
            param='messages',
        )
    if kind == gateway_upstream.KIND_CONTENT_BLOCKED:
        return errors.GatewayError(400, message or 'Content blocked by upstream policy.', code='content_filter')
    if kind in (gateway_upstream.KIND_BAD_PARAMS, gateway_upstream.KIND_CLIENT):
        return errors.invalid_request(message or 'Upstream rejected the request.')
    if kind == gateway_upstream.KIND_TIMEOUT:
        return errors.upstream_timeout()
    if kind == gateway_upstream.KIND_SERVER:
        return errors.upstream_error(message or 'Upstream server error.')
    if kind == gateway_upstream.KIND_NOT_FOUND:
        return errors.GatewayError(
            404, message or 'Upstream endpoint not found.', code='model_not_found', param='model'
        )
    return errors.no_account_available(kind)


# ── 响应 ────────────────────────────────────────────────
def _sse_headers() -> dict[str, str]:
    return {
        'Cache-Control': 'no-cache',
        'Connection': 'keep-alive',
        # 关掉 nginx 之类的代理缓冲（本机直连也留着，方便用户挂反代）
        'X-Accel-Buffering': 'no',
    }


def _error_event(message: str, code: str = 'upstream_error') -> bytes:
    payload = {'error': {'message': scrub(message), 'type': 'api_error', 'code': code}}
    return f'data: {json.dumps(payload, ensure_ascii=False)}\n\n'.encode('utf-8')


def _streaming_response(
    runtime: Runtime,
    key: ApiKeyContext,
    selection: Selection,
    stream: gateway_upstream.UpstreamStream,
    *,
    model: str,
    started: float,
) -> StreamingResponse:
    async def generate() -> AsyncIterator[bytes]:
        first_token_ms: int | None = None
        usage: dict[str, Any] = {}
        usage_decoder = SSEDecoder()
        ok = True
        try:
            async for chunk in stream.iter_bytes():
                if first_token_ms is None and _first_data_offset(chunk):
                    first_token_ms = runtime.gateway.now_ms(started)
                usage = _merge_usage(usage, chunk, usage_decoder)
                yield chunk
        except Exception as exc:  # noqa: BLE001 - 已经回了 200，只能以 SSE 错误帧收尾
            ok = False
            log.warning(
                '流式中断 account=%s key=%s err=%s', selection.account_id, key.label, type(exc).__name__
            )
            runtime.gateway.pool.penalize(
                selection.account_id,
                gateway_upstream.KIND_TRANSPORT,
                model=model,
                reason=f'stream aborted: {type(exc).__name__}',
            )
            yield _error_event('Upstream stream aborted; please retry.', 'upstream_stream_aborted')
            yield b'data: [DONE]\n\n'
        finally:
            await stream.aclose()
            runtime.gateway.pool.release(selection.account_id, ok=ok)
            total_ms = runtime.gateway.now_ms(started)
            runtime.gateway.metrics.record(
                status_code=200 if ok else 502,
                first_token_ms=first_token_ms,
                total_ms=total_ms,
                stream=True,
                error_kind='' if ok else gateway_upstream.KIND_TRANSPORT,
            )
            key_service = runtime.gateway.keys
            key_service.record_usage(key, int(usage.get('total_tokens') or 0))
            log.info(
                'chat stream done key=%s account=%s model=%s first_token_ms=%s total_ms=%s ok=%s',
                key.label,
                selection.account_id,
                model,
                first_token_ms,
                total_ms,
                ok,
            )

    return StreamingResponse(
        generate(), status_code=200, media_type=STREAM_MEDIA_TYPE, headers=_sse_headers()
    )


def _merge_usage(usage: dict[str, Any], chunk: bytes, decoder: SSEDecoder) -> dict[str, Any]:
    """只在含 `usage` 的块上尝试解析（`include_usage` 的末帧），不缓存响应体。"""
    if b'"usage"' not in chunk:
        return usage
    for payload in decoder.feed(chunk):
        if payload == '[DONE]':
            continue
        try:
            frame = json.loads(payload)
        except ValueError:
            continue
        found = frame.get('usage') if isinstance(frame, dict) else None
        if isinstance(found, dict) and found:
            usage = found
    return usage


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


class _CompletionAccumulator:
    """把 SSE delta 拼成一条 `chat.completion`（tool_calls 按 index 合并）。"""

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

    def feed(self, payload: str) -> bool:
        """吃一帧；返回 False 表示收到 `[DONE]`。"""
        if payload == '[DONE]':
            return False
        try:
            frame = json.loads(payload)
        except ValueError:
            return True
        if not isinstance(frame, Mapping):
            return True
        if frame.get('error'):
            raise errors.upstream_error(scrub(str(frame.get('error'))))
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
            return True
        choice = choices[0]
        if not isinstance(choice, Mapping):
            return True
        if choice.get('finish_reason'):
            self.finish_reason = str(choice['finish_reason'])
        delta = choice.get('delta')
        if not isinstance(delta, Mapping):
            message = choice.get('message')
            delta = message if isinstance(message, Mapping) else None
        if not isinstance(delta, Mapping):
            return True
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
        return True

    def build(self) -> dict[str, Any]:
        message: dict[str, Any] = {'role': 'assistant', 'content': ''.join(self.content) or None}
        if self.reasoning:
            message['reasoning_content'] = ''.join(self.reasoning)
        if self.tool_calls:
            message['tool_calls'] = [self.tool_calls[index] for index in sorted(self.tool_calls)]
            message['content'] = ''.join(self.content) or None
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


async def _collect_completion(
    runtime: Runtime,
    key: ApiKeyContext,
    selection: Selection,
    stream: gateway_upstream.UpstreamStream,
    *,
    model: str,
    started: float,
) -> dict[str, Any]:
    decoder = SSEDecoder()
    accumulator = _CompletionAccumulator(model)
    first_token_ms: int | None = None
    ok = True
    done = False
    try:
        async for chunk in stream.iter_bytes():
            if done:
                break
            if first_token_ms is None and chunk.strip():
                first_token_ms = runtime.gateway.now_ms(started)
            for payload in decoder.feed(chunk):
                if not accumulator.feed(payload):
                    done = True
                    break
    except errors.GatewayError:
        ok = False
        raise
    except Exception as exc:  # noqa: BLE001
        ok = False
        runtime.gateway.pool.penalize(
            selection.account_id,
            gateway_upstream.KIND_TRANSPORT,
            model=model,
            reason=f'stream aborted: {type(exc).__name__}',
        )
        raise errors.upstream_error(f'Upstream stream aborted: {type(exc).__name__}') from None
    finally:
        await stream.aclose()
        runtime.gateway.pool.release(selection.account_id, ok=ok)
        total_ms = runtime.gateway.now_ms(started)
        runtime.gateway.metrics.record(
            status_code=200 if ok else 502,
            first_token_ms=first_token_ms,
            total_ms=total_ms,
            stream=False,
            error_kind='' if ok else gateway_upstream.KIND_TRANSPORT,
        )
        runtime.gateway.keys.record_usage(key, int(accumulator.usage.get('total_tokens') or 0))
        log.info(
            'chat done key=%s account=%s model=%s first_token_ms=%s total_ms=%s',
            key.label,
            selection.account_id,
            model,
            first_token_ms,
            total_ms,
        )
    return accumulator.build()


# ── 路由 ────────────────────────────────────────────────
@router.post('/chat/completions')
async def chat_completions(
    request: Request,
    runtime: Runtime = Depends(get_runtime),
    key: ApiKeyContext = Depends(require_api_key),
) -> Any:
    payload = await _read_payload(request)
    model, stream_requested = _validate(payload)
    runtime.gateway.keys.check_model(key, model)
    variant = runtime.gateway.keys.check_variant(key)
    session_key = _session_key(request, payload)
    client_ip = _client_ip(request)
    started = time.monotonic()
    # 会话头：同一会话的多个请求复用同一个上游 conversationId。
    conversation_id = f'ofa-{session_key}' if session_key else ''

    attempts = max(1, int(runtime.settings.gateway_max_attempts))
    tried: set[str] = set()
    last_failure: gateway_upstream.UpstreamFailure | None = None

    for _attempt in range(attempts):
        try:
            selection = runtime.gateway.pool.acquire(
                session_key=session_key, variant=variant, model=model, exclude=tried
            )
        except NoAccountAvailable as exc:
            if last_failure is not None:
                break  # 已经试过至少一个号：直接按最后一次失败的错误语义返回
            if variant:
                raise errors.variant_not_allowed(variant) from None
            runtime.gateway.metrics.record(
                status_code=503, first_token_ms=None, total_ms=runtime.gateway.now_ms(started),
                stream=stream_requested, error_kind='no_account',
            )
            raise errors.no_account_available(exc.detail) from None

        tried.add(selection.account_id)
        try:
            secrets = runtime.store.get_secrets(selection.account_id) or {}
        except dpapi.DpapiError as exc:
            runtime.gateway.pool.release(selection.account_id, ok=False)
            runtime.gateway.pool.penalize(
                selection.account_id,
                gateway_upstream.KIND_SESSION_DEAD,
                status='need_relogin',
                reason=f'credential decrypt failed: {type(exc).__name__}',
            )
            last_failure = gateway_upstream.UpstreamFailure(
                gateway_upstream.KIND_SESSION_DEAD, 401, '账号凭据无法解密'
            )
            continue
        if not str(secrets.get('access_token') or ''):
            runtime.gateway.pool.release(selection.account_id, ok=False)
            runtime.gateway.pool.penalize(
                selection.account_id,
                gateway_upstream.KIND_SESSION_DEAD,
                status='need_relogin',
                reason='missing access token',
            )
            last_failure = gateway_upstream.UpstreamFailure(
                gateway_upstream.KIND_SESSION_DEAD, 401, '账号缺少 accessToken'
            )
            continue

        try:
            upstream_stream, _secrets = await _open_with_refresh(
                runtime,
                selection,
                secrets,
                payload,
                conversation_id=conversation_id,
                client_ip=client_ip,
            )
        except gateway_upstream.UpstreamFailure as failure:
            runtime.gateway.pool.release(selection.account_id, ok=False)
            needs_relogin = failure.kind == gateway_upstream.KIND_SESSION_DEAD
            runtime.gateway.pool.penalize(
                selection.account_id,
                failure.kind,
                retry_after=failure.retry_after,
                model=model,
                status='need_relogin' if needs_relogin else None,
                reason=failure.message,
            )
            last_failure = failure
            log.info(
                'chat 上游失败 key=%s account=%s model=%s kind=%s status=%s',
                key.label,
                selection.account_id,
                model,
                failure.kind,
                failure.status,
            )
            if failure.is_request_level:
                raise _map_failure(failure) from None
            continue
        except Exception as exc:  # noqa: BLE001 - 未预期异常也要归到上游错误
            runtime.gateway.pool.release(selection.account_id, ok=False)
            log.warning(
                'chat 上游异常 key=%s account=%s err=%s', key.label, selection.account_id, type(exc).__name__
            )
            last_failure = gateway_upstream.UpstreamFailure(
                gateway_upstream.KIND_TRANSPORT, 502, f'上游异常：{type(exc).__name__}'
            )
            continue

        # 成功拿到流：后续错误只能在流内表达，不再换号。
        if stream_requested:
            return _streaming_response(
                runtime, key, selection, upstream_stream, model=model, started=started
            )
        return JSONResponse(
            await _collect_completion(
                runtime, key, selection, upstream_stream, model=model, started=started
            ),
            headers={'Cache-Control': 'no-store'},
        )

    # 所有尝试都失败
    if last_failure is None:
        raise errors.no_account_available()
    mapped = _map_failure(last_failure)
    runtime.gateway.metrics.record(
        status_code=mapped.status_code,
        first_token_ms=None,
        total_ms=runtime.gateway.now_ms(started),
        stream=stream_requested,
        error_kind=last_failure.kind,
    )
    raise mapped
