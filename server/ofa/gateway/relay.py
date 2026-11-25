"""请求编排：把「选号 → 打开上游 → 401 刷新 → 失败换号 → 收尾记账」收成一处。

三种协议（chat / responses / messages）的**协议差异**在各自模块里，**共性**在这里：

- 请求体解析与客户端 IP；
- 会话键（用于上游 `X-Conversation-ID` 与账号粘性）；
- 换号重试上限（`gateway_max_attempts` = 首次 + 最多 2 次换号）；
- 401 用 refreshToken 刷新并原子写回 `account_secrets`；
- 收尾：释放池名额、写 `request_logs` + usage 聚合、更新密钥用量、埋点。

`ChatRelay` 是**一次性**对象：`open()` 成功或抛错后，调用方必须调 `finish()`。
流式响应的调用方在生成器的 `finally` 里调；非流式在拿到结果后调。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, AsyncIterator, Mapping

from fastapi import Request

from ..ids import iso_after
from ..runtime import Runtime
from ..security import dpapi
from ..security.redact import scrub
from . import errors
from . import upstream as gateway_upstream
from .auth import ApiKeyContext
from .logstore import RequestLogEntry, usage_from_upstream
from .pool import NoAccountAvailable, Selection

log = logging.getLogger(__name__)

STREAM_MEDIA_TYPE = 'text/event-stream'
#: 单帧 SSE 的缓冲上限（防畸形上游把内存吃光）；超限丢弃残留并记一次警告。
MAX_FRAME_BUFFER = 1 << 20

PROTOCOL_CHAT = 'chat'
PROTOCOL_RESPONSES = 'responses'
PROTOCOL_MESSAGES = 'messages'

#: 上游给「本次真实扣费」的字段名。2026-09 起腾讯在 SSE 末帧 `usage.credit` 里给；
#: 部分渠道回的是顶层 `credit` / `credits`，三种都认（缺失 ≠ 0，见 `credit_source`）。
CREDIT_KEYS = ('credit', 'credits')


def credit_number(raw: object) -> float | None:
    """把上游 credit 字段转成非负浮点；无法识别返回 None（不猜、不按 0 记）。"""
    if isinstance(raw, bool) or raw is None:
        return None
    value: float
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    else:
        return None
    if value != value or value in (float('inf'), float('-inf')):
        return None
    return value if value >= 0 else None


def extract_credit(payload: Mapping[str, Any]) -> float | None:
    """从一帧里取真实扣费：`usage.credit` > `usage.credits` > 顶层 `credit/credits`。"""
    usage = payload.get('usage')
    containers: list[Mapping[str, Any]] = []
    if isinstance(usage, Mapping):
        containers.append(usage)
    containers.append(payload)
    for container in containers:
        for key in CREDIT_KEYS:
            if key in container:
                value = credit_number(container[key])
                if value is not None:
                    return value
    return None


# ── 请求解析 ─────────────────────────────────────────────
async def read_json_body(request: Request) -> dict[str, Any]:
    """读取并校验请求体。非 JSON 对象一律 400（错误体由异常处理器按协议渲染）。"""
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - 任何解析失败都是客户端错误
        raise errors.invalid_request('Request body must be valid JSON.') from None
    if not isinstance(payload, dict):
        raise errors.invalid_request('Request body must be a JSON object.')
    return payload


def client_ip(request: Request) -> str:
    client = request.client
    return '' if client is None else str(client.host or '')


def session_key_for(model: str, chat_body: Mapping[str, Any], explicit: str = '') -> str:
    """会话键：显式会话头优先，否则用「模型 + 首条用户消息」的哈希。

    只存哈希，不保存 prompt 原文。用**转换后的 chat body** 计算，三种协议因此
    得到同一口径（同一段对话换协议也仍然粘同一个账号）。
    """
    if explicit:
        return hashlib.sha256(f'hdr\x1f{explicit}'.encode('utf-8')).hexdigest()[:32]
    messages = chat_body.get('messages')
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
            text = ''.join(
                str(part.get('text') or '')
                for part in content
                if isinstance(part, Mapping) and part.get('type') in (None, 'text')
            )
        else:
            text = json.dumps(content, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(f'{model}\x1f{text}'.encode('utf-8')).hexdigest()[:32]
    return ''


def sse_headers() -> dict[str, str]:
    return {
        'Cache-Control': 'no-cache',
        'Connection': 'keep-alive',
        # 关掉 nginx 之类的代理缓冲（本机直连也留着，方便用户挂反代）
        'X-Accel-Buffering': 'no',
    }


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
            payload = payload_from_block(block)
            if payload is not None:
                payloads.append(payload)
        if len(self._buffer) > self._limit:
            log.warning('SSE 单帧超过 %s 字节，已丢弃残留缓冲', self._limit)
            self._buffer = b''
        return payloads


def payload_from_block(block: bytes) -> str | None:
    data = []
    for line in block.split(b'\n'):
        if line.startswith(b'data:'):
            data.append(line[5:].lstrip())
    if not data:
        return None
    return b'\n'.join(data).decode('utf-8', 'replace')


# ── 错误映射（OpenAI 语义；Anthropic 侧再用 status/type 二次映射）──
def map_failure(failure: gateway_upstream.UpstreamFailure) -> errors.GatewayError:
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


# ── 编排 ────────────────────────────────────────────────
class ChatRelay:
    """一次上游调用的全生命周期（含换号与记账）。"""

    def __init__(
        self,
        runtime: Runtime,
        key: ApiKeyContext,
        *,
        protocol: str,
        model: str,
        client_ip: str = '',
        stream_requested: bool = False,
        model_alias: str | None = None,
    ) -> None:
        self.runtime = runtime
        self.key = key
        self.protocol = protocol
        self.model = model
        self.client_ip = client_ip
        self.stream_requested = stream_requested
        self.started = time.monotonic()

        self.selection: Selection | None = None
        self.upstream: gateway_upstream.UpstreamStream | None = None
        self.first_token_ms: int | None = None
        self.usage: dict[str, int] = {'prompt_tokens': 0, 'completion_tokens': 0, 'cached_tokens': 0}
        #: 上游明示的单请求扣费（None = 没给；与「扣了 0」是两回事）。
        self.credit: float | None = None
        self.credit_source = 'unknown'
        #: 请求里命中的别名（None = 没走别名）。日志只记真实模型，别名走响应头。
        self.model_alias = model_alias
        self.status_code = 200
        self.error_code = ''
        self.finished = False

    # ── 打开 ─────────────────────────────────────────────
    async def open(
        self,
        chat_body: Mapping[str, Any],
        *,
        variant: str | None = None,
        session_key: str = '',
        conversation_id: str = '',
    ) -> gateway_upstream.UpstreamStream:
        """选号并打开上游流；失败按分类换号，最终抛 `GatewayError`。"""
        attempts = max(1, int(self.runtime.settings.gateway_max_attempts))
        tried: set[str] = set()
        last_failure: gateway_upstream.UpstreamFailure | None = None
        session_key = session_key or session_key_for(self.model, chat_body)
        conversation_id = conversation_id or (f'ofa-{session_key}' if session_key else '')

        for _attempt in range(attempts):
            try:
                selection = self.runtime.gateway.pool.acquire(
                    session_key=session_key, variant=variant, model=self.model, exclude=tried
                )
            except NoAccountAvailable as exc:
                if last_failure is not None:
                    break  # 已经试过至少一个号：按最后一次失败的错误语义返回
                if variant:
                    raise errors.variant_not_allowed(variant) from None
                self._fail(503, 'no_account')
                raise errors.no_account_available(exc.detail) from None

            tried.add(selection.account_id)
            self.selection = selection
            try:
                secrets = self.runtime.store.get_secrets(selection.account_id) or {}
            except dpapi.DpapiError as exc:
                self.runtime.gateway.pool.release(selection.account_id, ok=False)
                self.runtime.gateway.pool.penalize(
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
                self.runtime.gateway.pool.release(selection.account_id, ok=False)
                self.runtime.gateway.pool.penalize(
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
                stream = await self._open_with_refresh(
                    selection, secrets, chat_body, conversation_id=conversation_id
                )
            except gateway_upstream.UpstreamFailure as failure:
                self.runtime.gateway.pool.release(selection.account_id, ok=False)
                needs_relogin = failure.kind == gateway_upstream.KIND_SESSION_DEAD
                self.runtime.gateway.pool.penalize(
                    selection.account_id,
                    failure.kind,
                    retry_after=failure.retry_after,
                    model=self.model,
                    status='need_relogin' if needs_relogin else None,
                    reason=failure.message,
                )
                last_failure = failure
                log.info(
                    '%s 上游失败 key=%s account=%s model=%s kind=%s status=%s',
                    self.protocol,
                    self.key.label,
                    selection.account_id,
                    self.model,
                    failure.kind,
                    failure.status,
                )
                if failure.is_request_level:
                    self.selection = selection
                    self.upstream = None
                    raise map_failure(failure) from None
                continue
            except Exception as exc:  # noqa: BLE001 - 未预期异常也要归到上游错误
                self.runtime.gateway.pool.release(selection.account_id, ok=False)
                log.warning(
                    '%s 上游异常 key=%s account=%s err=%s',
                    self.protocol,
                    self.key.label,
                    selection.account_id,
                    type(exc).__name__,
                )
                last_failure = gateway_upstream.UpstreamFailure(
                    gateway_upstream.KIND_TRANSPORT, 502, f'上游异常：{type(exc).__name__}'
                )
                continue

            self.upstream = stream
            return stream

        if last_failure is None:
            self._fail(503, 'no_account')
            raise errors.no_account_available()
        mapped = map_failure(last_failure)
        self._fail(mapped.status_code, last_failure.kind)
        raise mapped

    def _fail(self, status_code: int, error_code: str) -> None:
        self.status_code = status_code
        self.error_code = error_code

    async def _open_with_refresh(
        self,
        selection: Selection,
        secrets: dict[str, Any],
        body: Mapping[str, Any],
        *,
        conversation_id: str,
    ) -> gateway_upstream.UpstreamStream:
        """打开上游流；401 时刷新 token 并重试一次（同一账号）。"""
        try:
            return await self.runtime.gateway.upstream.open_chat(
                variant=selection.variant,
                secrets=secrets,
                body=body,
                conversation_id=conversation_id,
                client_ip=self.client_ip,
            )
        except gateway_upstream.UpstreamFailure as failure:
            if failure.kind not in (
                gateway_upstream.KIND_UNAUTHORIZED,
                gateway_upstream.KIND_SESSION_DEAD,
            ):
                raise
            refreshed = await self.runtime.gateway.upstream.refresh_token(
                variant=selection.variant, secrets=secrets
            )
            if refreshed is None:
                raise failure
            self._persist_refreshed_tokens(selection.account_id, secrets, refreshed)
            log.info('token 已刷新 account=%s variant=%s', selection.account_id, selection.variant)
            return await self.runtime.gateway.upstream.open_chat(
                variant=selection.variant,
                secrets=refreshed,
                body=body,
                conversation_id=conversation_id,
                client_ip=self.client_ip,
            )

    def _persist_refreshed_tokens(
        self, account_id: str, old: Mapping[str, Any], refreshed: Mapping[str, Any]
    ) -> None:
        """原子写回：refreshToken 未变才覆盖（并发刷新时后到者放弃）。"""
        expires_in = refreshed.get('expires_in')
        expires_at = iso_after(expires_in) if isinstance(expires_in, int) and expires_in > 0 else None
        payload = dict(refreshed)
        payload.pop('expires_in', None)
        if expires_at:
            payload['expires_at'] = expires_at
        try:
            written = self.runtime.store.update_tokens(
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

    # ── 运行期观测 ────────────────────────────────────────
    def now_ms(self) -> int:
        return int(max(0.0, (time.monotonic() - self.started) * 1000))

    def mark_first_token(self) -> None:
        if self.first_token_ms is None:
            self.first_token_ms = self.now_ms()

    def set_usage(self, usage: Mapping[str, object] | None) -> None:
        normalized = usage_from_upstream(usage)
        if any(normalized.values()):
            self.usage = normalized
        if isinstance(usage, Mapping):
            credit = extract_credit({'usage': usage})
            if credit is not None:
                self._set_credit(credit)

    def capture_frame(self, frame: Mapping[str, Any]) -> None:
        """从任意一帧里采集 usage 与真实扣费（末帧覆盖前帧）。"""
        if not isinstance(frame, Mapping):
            return
        usage = frame.get('usage')
        if isinstance(usage, Mapping) and usage:
            self.set_usage(usage)
        credit = extract_credit(frame)
        if credit is not None:
            self._set_credit(credit)

    def _set_credit(self, value: float) -> None:
        self.credit = value
        self.credit_source = 'usage'

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        """逐块透传上游字节（chat 协议用；不做解析）。"""
        if self.upstream is None:  # pragma: no cover - 只在调用方误用时发生
            return
        async for chunk in self.upstream.iter_bytes():
            if chunk.strip():
                self.mark_first_token()
            yield chunk

    async def iter_frames(self) -> AsyncIterator[dict[str, Any]]:
        """逐帧产出上游 JSON 对象（responses / messages 与聚合路径用）。"""
        if self.upstream is None:  # pragma: no cover
            return
        decoder = SSEDecoder()
        async for chunk in self.upstream.iter_bytes():
            if chunk.strip():
                self.mark_first_token()
            for payload in decoder.feed(chunk):
                if payload == '[DONE]':
                    continue
                try:
                    frame = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(frame, dict):
                    self.capture_frame(frame)
                    yield frame

    # ── 收尾 ─────────────────────────────────────────────
    async def finish(
        self,
        *,
        ok: bool = True,
        status_code: int | None = None,
        error_code: str = '',
    ) -> None:
        """释放名额 + 记账（幂等；异常一律不外抛）。"""
        if self.finished:
            return
        self.finished = True
        if status_code is not None:
            self.status_code = status_code
        if error_code:
            self.error_code = error_code
        if not ok and self.status_code == 200:
            self.status_code = 502
        total_ms = self.now_ms()
        # 收尾阶段吞掉一切异常（含客户端断连引发的 CancelledError）：
        # 这里已经在返回路径上，再抛只会把日志/计数丢在半路。
        try:
            if self.upstream is not None:
                await self.upstream.aclose()
        except BaseException:  # noqa: BLE001
            pass
        if self.selection is not None:
            try:
                self.runtime.gateway.pool.release(self.selection.account_id, ok=ok)
            except BaseException:  # noqa: BLE001
                pass
        try:
            self._record(ok=ok, total_ms=total_ms)
        except BaseException as exc:  # noqa: BLE001 - 记账失败不能影响响应
            log.warning('%s 记账失败 err=%s', self.protocol, type(exc).__name__)

    def _record(self, *, ok: bool, total_ms: int) -> None:
        gateway = self.runtime.gateway
        gateway.metrics.record(
            status_code=self.status_code,
            first_token_ms=self.first_token_ms,
            total_ms=total_ms,
            stream=self.stream_requested,
            error_kind=self.error_code if not ok else '',
        )
        total_tokens = int(self.usage.get('prompt_tokens', 0)) + int(self.usage.get('completion_tokens', 0))
        gateway.keys.record_usage(self.key, total_tokens)
        gateway.logs.record(
            RequestLogEntry(
                protocol=self.protocol,
                model=self.model,
                status_code=self.status_code,
                key_id=None if self.key.is_admin else self.key.key_id,
                account_id=self.selection.account_id if self.selection else None,
                first_token_ms=self.first_token_ms,
                total_ms=total_ms,
                prompt_tokens=int(self.usage.get('prompt_tokens', 0)),
                completion_tokens=int(self.usage.get('completion_tokens', 0)),
                cache_hit=1 if int(self.usage.get('cached_tokens', 0)) > 0 else 0,
                credit=float(self.credit or 0.0),
                credit_source=self.credit_source,
                client_ip=self.client_ip,
                error_code=self.error_code if not ok else '',
            )
        )
        log.info(
            '%s done key=%s account=%s model=%s alias=%s status=%s first_token_ms=%s total_ms=%s'
            ' in=%s out=%s credit=%s creditSource=%s',
            self.protocol,
            self.key.label,
            self.selection.account_id if self.selection else '-',
            self.model,
            self.model_alias or '-',
            self.status_code,
            self.first_token_ms,
            total_ms,
            int(self.usage.get('prompt_tokens', 0)),
            int(self.usage.get('completion_tokens', 0)),
            self.credit if self.credit is not None else 0,
            self.credit_source,
        )

    def response_headers(self, *, cache: str = 'no-store') -> dict[str, str]:
        """非流式响应的公共响应头：别名命中时告知客户端（日志只记真实模型）。"""
        headers = {'Cache-Control': cache}
        if self.model_alias:
            headers['X-OFA-Model-Alias'] = self.model_alias
        return headers

    def stream_headers(self) -> dict[str, str]:
        headers = sse_headers()
        if self.model_alias:
            headers['X-OFA-Model-Alias'] = self.model_alias
        return headers


def explicit_session_hint(request: Request, payload: Mapping[str, Any]) -> str:
    """客户端显式给出的会话标识（给了就优先用它粘账号/上游会话头）。"""
    for candidate in (
        request.headers.get('x-session-id'),
        payload.get('conversation_id'),
        payload.get('conversationId'),
        payload.get('session_id'),
        payload.get('prompt_cache_key'),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ''
