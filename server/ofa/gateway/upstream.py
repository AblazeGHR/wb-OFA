"""腾讯上游直连：`/v2/chat/completions` SSE、token 刷新、模型目录。

协议细节来自只读参考 `HanawaBanana/workbuddy2api`（MIT）的 `internal/upstream`：
- chat 出站恒为 `/v2/chat/completions`（国内 `copilot.tencent.com`，国际 `www.workbuddy.ai`）；
- **上游拒绝非流式**：请求体一律改写 `stream: true`，非流式由网关自己聚合；
- `stream_options.include_usage` 缺省补齐，末帧才带 `usage`；
- `tool_choice` 上游只认字符串，对象形态会 400 code=11101；
- `max_completion_tokens` 上游只认 `max_tokens`；
- `developer` 角色不在上游白名单（400 code=11128），改写为 `system`；
- 401 用 `refreshToken` 打 `/v2/plugin/auth/token/refresh`（`X-Refresh-Token` 只允许出现在这里）。

本模块只负责「发出请求 / 拿回字节流 / 分类错误」，不做选号，也不写库。
连接池：全进程一条 `httpx.AsyncClient`，聊天流用**逐请求** timeout（连接 3s / 读 300s），
其余接口沿用普通超时（连接 3s / 读 10s），两者共享同一个连接池。
"""
from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Iterable, Mapping

import httpx

from ..config import Settings
from ..tencent import realm

log = logging.getLogger(__name__)

CHAT_PATH = '/v2/chat/completions'
REFRESH_PATH = '/v2/plugin/auth/token/refresh'
# 模型目录候选路径（按 variant 顺序尝试，参考实现的双路探测简化为顺序探测）。
MODELS_PATHS: dict[str, tuple[str, ...]] = {
    realm.CN: ('/console/enterprises/personal/models', '/v3/config'),
    realm.AI: ('/v2/enterprises/personal/models', '/v3/config'),
}

# ── 错误分类 ─────────────────────────────────────────────
# kind 取值对齐参考实现的 `ErrKind`（只保留本片需要的子集，命名保持一致便于对读）。
KIND_NONE = 'none'
KIND_UNAUTHORIZED = 'unauthorized'
KIND_SESSION_DEAD = 'session_dead'
KIND_HARD_CREDIT = 'hard_credit'
KIND_SOFT_RATE = 'soft_rate'
KIND_ACCOUNT_FAULT = 'account_fault'
KIND_MODEL_BLOCKED = 'model_blocked'
KIND_PROMPT_TOO_LONG = 'prompt_too_long'
KIND_CONTENT_BLOCKED = 'content_blocked'
KIND_BAD_PARAMS = 'bad_params'
KIND_NOT_FOUND = 'not_found'
KIND_WAF_BLOCK = 'waf_block'
KIND_SERVER = 'server'
KIND_CLIENT = 'client'
KIND_TIMEOUT = 'timeout'
KIND_TRANSPORT = 'transport'

#: 请求级错误：同一 body 换账号结果不变 → 不冷却账号、不换号。
REQUEST_LEVEL_KINDS = frozenset(
    {KIND_PROMPT_TOO_LONG, KIND_CONTENT_BLOCKED, KIND_BAD_PARAMS, KIND_MODEL_BLOCKED}
)

_HARD_CREDIT_MARKERS = (
    'insufficient credit',
    'no credit',
    'credit exhausted',
    'credits exhausted',
    'out of credit',
    'quota exceeded',
    'quota exhaust',
    'payment required',
    'credit not enough',
    'not enough credit',
    '积分不足',
    '额度不足',
    '余额不足',
    '积分用完',
    '额度用尽',
    '没有积分',
)
_SOFT_RATE_MARKERS = (
    'rate limit',
    'rate-limiting',
    'rate-limited',
    'too many requests',
    'usage limit',
    '请求过于频繁',
    '限流',
)
_SESSION_DEAD_MARKERS = ('offline user session not found', '12153')
_ACCOUNT_FAULT_MARKERS = ('11140', 'request illegal', '14017', 'trial not activated')
_CONTENT_BLOCKED_MARKERS = (
    'blocked by security policy',
    'unapproved channel',
    'illegal api invocation',
)
_PROMPT_TOO_LONG_MARKERS = ('11115', 'prompt is too long', 'context length', 'maximum context')
_BAD_PARAMS_MARKERS = ('unmarshal chat params failed', '11101', '11148', 'tool calls and tool results do not match')


def _has_code(lower: str, code: str) -> bool:
    """业务 code 匹配：容忍 JSON 空白（`"code": 12153` 与 `"code":12153` 都命中）。"""
    compact = lower.replace(' ', '')
    return f'"code":{code}' in compact or f'"code":"{code}"' in compact


def _hit(lower: str, markers: Iterable[str]) -> bool:
    return any(marker in lower for marker in markers)


def classify(status: int, body: str) -> str:
    """把上游响应分类成池子可用的 kind。

    判定顺序自「严」到「宽」，理由见参考实现 `Classify` 的注释：账号级终态
    （session dead / account fault）等不来自愈，不能被 429 的限流语义掩盖；
    而 429 的 body 常混有「额度不足」措辞，必须先按状态码判成软限流，否则
    会把一个好号硬冷却一整天。
    """
    lower = (body or '').lower()
    if status in (400, 404) and _has_code(lower, '11102'):
        return KIND_MODEL_BLOCKED
    if status == 402:
        return KIND_HARD_CREDIT
    if _hit(lower, _SESSION_DEAD_MARKERS):
        return KIND_SESSION_DEAD
    if _hit(lower, _ACCOUNT_FAULT_MARKERS):
        return KIND_ACCOUNT_FAULT
    if status == 429 and _has_code(lower, '14018'):
        return KIND_HARD_CREDIT
    if status == 429:
        return KIND_SOFT_RATE
    if _hit(lower, _HARD_CREDIT_MARKERS):
        return KIND_HARD_CREDIT
    if _hit(lower, _SOFT_RATE_MARKERS):
        return KIND_SOFT_RATE
    if status in (400, 404, 413) and _hit(lower, _PROMPT_TOO_LONG_MARKERS):
        return KIND_PROMPT_TOO_LONG
    if status == 401:
        return KIND_UNAUTHORIZED
    if status == 404:
        return KIND_NOT_FOUND
    if status >= 500:
        return KIND_SERVER
    if status == 403 and 'code' not in lower:
        # 无业务信封的 403：APISIX/WAF 拦截页（HTML/空体），账号软冷却后重试。
        return KIND_WAF_BLOCK
    if status >= 400:
        if _hit(lower, _CONTENT_BLOCKED_MARKERS):
            return KIND_CONTENT_BLOCKED
        if _hit(lower, _BAD_PARAMS_MARKERS):
            return KIND_BAD_PARAMS
        return KIND_CLIENT
    return KIND_NONE


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """上游明示的重置时长：`retry-after`(秒) / `retry-after-ms` / `x-ratelimit-reset`(秒)。"""
    for name in ('retry-after-ms',):
        raw = (headers.get(name) or '').strip()
        if raw:
            try:
                return max(0.0, float(raw) / 1000.0)
            except ValueError:
                pass
    raw = (headers.get('retry-after') or '').strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    raw = (headers.get('x-ratelimit-reset') or '').strip()
    if raw:
        try:
            value = float(raw)
            # 毫秒时间戳与秒时间戳都出现过：>1e11 视为毫秒。
            return None if value <= 0 else max(0.0, value / 1000.0 if value > 1e11 else value)
        except ValueError:
            pass
    return None


class UpstreamFailure(RuntimeError):
    """上游失败（已分类）。`message` 不含 token，可直接进日志/错误体。"""

    def __init__(
        self,
        kind: str,
        status: int,
        message: str,
        *,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = int(status)
        self.message = message
        self.retry_after = retry_after

    @property
    def is_request_level(self) -> bool:
        """换账号也无济于事的错误（上下文超限、内容审核、body 解析失败）。"""
        return self.kind in REQUEST_LEVEL_KINDS

    def __repr__(self) -> str:
        return f'UpstreamFailure(kind={self.kind!r}, status={self.status})'


# ── 请求头 / 请求体 ──────────────────────────────────────
def new_message_id() -> str:
    return uuid.uuid4().hex


def chat_headers(
    variant: str,
    secrets: Mapping[str, Any],
    *,
    conversation_id: str = '',
    client_ip: str = '',
) -> dict[str, str]:
    """chat 出站头：realm 公共头 + 账号身份头 + 会话头族。

    与参考实现 `ChatHeaders` 同口径：缺省字段用 `X-No-*` 约定，
    **绝不**在 chat 请求里带 `X-Refresh-Token`。
    """
    token = str(secrets.get('access_token') or '')
    uid = str(secrets.get('uid') or '')
    headers = realm.headers(variant, token or None, uid or None)
    headers['Accept'] = 'application/json, text/event-stream'
    # SSE 不压缩：压缩会把多帧挤进一个 TCP 段，逐块透传的边界全糊掉。
    headers['Accept-Encoding'] = 'identity'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    else:
        headers['X-No-Authorization'] = '1'
    if uid:
        headers['X-User-Id'] = uid
    else:
        headers['X-No-User-Id'] = '1'

    enterprise = str(secrets.get('enterprise_id') or secrets.get('enterpriseId') or '')
    domain = str(secrets.get('domain') or '')
    if variant == realm.AI:
        # 国际版官方客户端形态：声明无企业 + 固定国际域（不回退登录会话的 domain）。
        headers['X-No-Enterprise-Id'] = '1'
        headers['X-Domain'] = 'www.workbuddy.ai'
    else:
        if enterprise:
            headers['X-Enterprise-Id'] = enterprise
        else:
            headers['X-No-Enterprise-Id'] = '1'
        if domain:
            headers['X-Domain'] = domain
        else:
            headers['X-No-Department-Info'] = '1'

    message_id = new_message_id()
    conv_id = conversation_id or f'ofa-{message_id}'
    headers['X-Conversation-ID'] = conv_id
    headers['X-Conversation-Request-ID'] = conv_id
    headers['X-Conversation-Message-ID'] = message_id
    headers['X-Request-ID'] = message_id
    headers['X-Root-Request-ID'] = conv_id
    headers['X-Trace-ID'] = conv_id
    headers['X-B3-TraceId'] = message_id
    headers['X-B3-SpanId'] = message_id[:16]
    headers['X-B3-Sampled'] = '1'
    if client_ip:
        headers['X-Forwarded-For'] = client_ip
    return headers


def refresh_headers(variant: str, secrets: Mapping[str, Any]) -> dict[str, str]:
    """refresh 端点专属头：`X-Refresh-Token` 只允许出现在这里。"""
    token = str(secrets.get('access_token') or '')
    uid = str(secrets.get('uid') or '')
    headers = realm.headers(variant, token or None, uid or None)
    headers['X-Refresh-Token'] = str(secrets.get('refresh_token') or '')
    enterprise = str(secrets.get('enterprise_id') or '')
    if enterprise:
        headers['X-Enterprise-Id'] = enterprise
    headers['X-Auth-Refresh-Source'] = 'plugin'
    return headers


def prepare_chat_body(payload: Mapping[str, Any]) -> dict[str, Any]:
    """改写客户端请求体以适配上游（就地语义等价于参考实现 `prepareBody`）。

    只做「让请求通过」的必要改写，不改写用户内容。
    """
    body: dict[str, Any] = dict(payload)
    # 上游拒绝非流式：恒为 true，聚合由网关负责。
    body['stream'] = True
    if 'stream_options' not in body:
        body['stream_options'] = {'include_usage': True}
    _translate_max_completion_tokens(body)
    _normalize_tool_choice(body)
    _normalize_roles(body)
    return body


def _translate_max_completion_tokens(body: dict[str, Any]) -> None:
    alias = body.pop('max_completion_tokens', None)
    if 'max_tokens' in body or alias is None:
        return
    if isinstance(alias, bool) or not isinstance(alias, int):
        return
    if alias > 0:
        body['max_tokens'] = alias


def _normalize_tool_choice(body: dict[str, Any]) -> None:
    """上游 `tool_choice` 只认字符串，对象形态会 400 code=11101。"""
    value = body.get('tool_choice')
    if isinstance(value, str):
        if value.strip().lower() == 'none':
            body.pop('tool_choice', None)
            body.pop('tools', None)
            body.pop('functions', None)
        return
    if not isinstance(value, Mapping):
        body.pop('tool_choice', None)
        return
    kind = str(value.get('type') or '').strip().lower()
    if kind == 'none':
        body.pop('tool_choice', None)
        body.pop('tools', None)
        body.pop('functions', None)
    elif kind in ('auto', 'required'):
        body['tool_choice'] = kind
    elif kind == 'function':
        function = value.get('function')
        name = str((function or {}).get('name') or value.get('name') or '') if isinstance(function, Mapping) else str(value.get('name') or '')
        body['tool_choice'] = name.strip() or 'auto'
    else:
        body.pop('tool_choice', None)


def _normalize_roles(body: dict[str, Any]) -> None:
    """`developer` 不在上游 role 白名单（400 code=11128），等价改写为 `system`。"""
    messages = body.get('messages')
    if not isinstance(messages, list):
        return
    changed = False
    normalized: list[Any] = []
    for item in messages:
        if isinstance(item, Mapping) and str(item.get('role') or '').strip().lower() == 'developer':
            replaced = dict(item)
            replaced['role'] = 'system'
            normalized.append(replaced)
            changed = True
        else:
            normalized.append(item)
    if changed:
        body['messages'] = normalized


# ── 流 ──────────────────────────────────────────────────
@dataclass
class UpstreamStream:
    """一条已建立的上游 SSE 响应；调用方负责 `aclose()`。"""

    response: httpx.Response
    status: int = 200
    content_type: str = ''
    synthetic: list[bytes] = field(default_factory=list)

    @property
    def is_synthetic(self) -> bool:
        return bool(self.synthetic)

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        """逐块产出上游字节，**不做任何缓冲/拼接**。"""
        if self.synthetic:
            for chunk in self.synthetic:
                yield chunk
            return
        async for chunk in self.response.aiter_bytes():
            if chunk:
                yield chunk

    async def aclose(self) -> None:
        if self.is_synthetic:
            return
        try:
            await self.response.aclose()
        except Exception:  # noqa: BLE001 - 关流失败不影响已完成的响应
            pass


async def _read_limited(response: httpx.Response, limit: int = 1 << 20) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            if not chunk:
                continue
            chunks.append(chunk)
            total += len(chunk)
            if total >= limit:
                break
    except httpx.HTTPError:
        # 错误体读到一半断了：返回已读部分，交给上层按状态码分类。
        pass
    return b''.join(chunks)[:limit]


class UpstreamClient:
    """上游客户端。测试可注入 `transport`（respx 会替换默认 transport）。"""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # ── 生命周期 ─────────────────────────────────────────
    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    self.settings.http_timeout_sec,
                    connect=self.settings.http_connect_timeout_sec,
                ),
                transport=self._transport,
                follow_redirects=False,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
                headers={'Accept-Encoding': 'gzip, deflate'},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _chat_timeout(self) -> dict[str, float | None]:
        """聊天流专用 timeout：连接 3s，读 300s（长流不能被 10s 掐断）。"""
        return httpx.Timeout(
            self.settings.gateway_read_timeout_sec,
            connect=self.settings.gateway_connect_timeout_sec,
            write=30.0,
            pool=self.settings.gateway_connect_timeout_sec,
        ).as_dict()

    # ── chat ────────────────────────────────────────────
    async def open_chat(
        self,
        *,
        variant: str,
        secrets: Mapping[str, Any],
        body: Mapping[str, Any],
        conversation_id: str = '',
        client_ip: str = '',
    ) -> UpstreamStream:
        """发出 chat 请求并把响应留在流式状态（不读 body）。失败抛 `UpstreamFailure`。"""
        url = f'{realm.chat_base(variant)}{CHAT_PATH}'
        request = self.client.build_request(
            'POST',
            url,
            json=prepare_chat_body(body),
            headers=chat_headers(
                variant, secrets, conversation_id=conversation_id, client_ip=client_ip
            ),
        )
        request.extensions['timeout'] = self._chat_timeout()
        try:
            response = await self.client.send(request, stream=True)
        except httpx.TimeoutException:
            raise UpstreamFailure(KIND_TIMEOUT, 504, '上游请求超时') from None
        except httpx.HTTPError as exc:
            # 只报异常类型：URL/头里可能有账号标识，不能进错误体。
            raise UpstreamFailure(KIND_TRANSPORT, 502, f'上游连接失败：{type(exc).__name__}') from None

        content_type = response.headers.get('content-type', '')
        if response.status_code >= 400:
            raw = await _read_limited(response)
            await response.aclose()
            text = raw.decode('utf-8', 'replace')
            kind = classify(response.status_code, text)
            raise UpstreamFailure(
                kind,
                response.status_code,
                _upstream_message(text, response.status_code),
                retry_after=retry_after_seconds(response.headers),
            )
        if 'text/event-stream' not in content_type.lower():
            raw = await _read_limited(response)
            await response.aclose()
            text = raw.decode('utf-8', 'replace')
            kind = classify(response.status_code, text)
            if kind != KIND_NONE:
                raise UpstreamFailure(kind, response.status_code, _upstream_message(text, response.status_code))
            # 200 + JSON 整包：当作一帧 SSE 交给上层聚合（上游偶发降级为非流式）。
            synthetic = [b'data: ' + raw.strip() + b'\n\n', b'data: [DONE]\n\n']
            return UpstreamStream(response=response, status=200, content_type=content_type, synthetic=synthetic)
        return UpstreamStream(
            response=response, status=response.status_code, content_type=content_type
        )

    # ── token refresh ───────────────────────────────────
    async def refresh_token(self, *, variant: str, secrets: Mapping[str, Any]) -> dict[str, Any] | None:
        """用 refreshToken 换新 accessToken。失败返回 None（调用方决定是否标 need_relogin）。"""
        refresh_token = str(secrets.get('refresh_token') or '')
        if not refresh_token:
            return None
        url = f'{realm.chat_base(variant)}{REFRESH_PATH}'
        try:
            response = await self.client.post(url, headers=refresh_headers(variant, secrets))
        except httpx.HTTPError as exc:
            log.info('token 刷新失败（传输层）variant=%s err=%s', variant, type(exc).__name__)
            return None
        if response.status_code >= 400:
            log.info(
                'token 刷新失败 variant=%s status=%s kind=%s',
                variant,
                response.status_code,
                classify(response.status_code, response.text),
            )
            return None
        try:
            envelope = response.json()
        except ValueError:
            return None
        data = envelope.get('data') if isinstance(envelope, dict) else None
        if not isinstance(data, Mapping):
            return None
        access_token = str(data.get('accessToken') or data.get('access_token') or '')
        if not access_token:
            return None
        updated = copy.deepcopy(dict(secrets))
        updated['access_token'] = access_token
        rotated = str(data.get('refreshToken') or data.get('refresh_token') or '')
        if rotated:
            updated['refresh_token'] = rotated
        domain = str(data.get('domain') or '')
        if domain:
            updated['domain'] = domain
        expires_in = data.get('expiresIn')
        updated['expires_in'] = expires_in if isinstance(expires_in, int) else None
        return updated

    # ── 模型目录 ─────────────────────────────────────────
    async def fetch_models(self, *, variant: str, secrets: Mapping[str, Any]) -> list[dict[str, Any]]:
        """探测上游模型目录；全部候选路径失败时抛 `UpstreamFailure`。"""
        token = str(secrets.get('access_token') or '')
        uid = str(secrets.get('uid') or '')
        headers = realm.headers(variant, token or None, uid or None)
        last: UpstreamFailure | None = None
        for path in MODELS_PATHS.get(variant, ()):  # 顺序探测，先企业端点后 /v3/config
            url = f'{realm.chat_base(variant)}{path}'
            try:
                response = await self.client.get(url, headers=headers)
            except httpx.TimeoutException:
                last = UpstreamFailure(KIND_TIMEOUT, 504, '模型目录请求超时')
                continue
            except httpx.HTTPError as exc:
                last = UpstreamFailure(KIND_TRANSPORT, 502, f'模型目录请求失败：{type(exc).__name__}')
                continue
            if response.status_code >= 400:
                last = UpstreamFailure(
                    classify(response.status_code, response.text),
                    response.status_code,
                    _upstream_message(response.text, response.status_code),
                )
                continue
            try:
                payload = response.json()
            except ValueError:
                last = UpstreamFailure(KIND_SERVER, 502, '模型目录响应不是 JSON')
                continue
            models = parse_models(payload)
            if models:
                return models
            last = UpstreamFailure(KIND_NOT_FOUND, 404, '模型目录为空')
        raise last or UpstreamFailure(KIND_NOT_FOUND, 404, '没有可用的模型目录路径')


def _upstream_message(text: str, status: int) -> str:
    """错误体摘要：截断 + 抹掉可能的凭据痕迹，绝不整段落日志。"""
    from ..security.redact import scrub

    cleaned = scrub(text or '')[:300].replace('\n', ' ').strip()
    if not cleaned:
        return f'上游返回 HTTP {status}'
    return f'上游返回 HTTP {status}：{cleaned}'


def parse_models(payload: Any) -> list[dict[str, Any]]:
    """解析模型目录（企业端点 `data.agents[cli].models` + `/v3/config` 的 `data.models`）。"""
    data = payload.get('data') if isinstance(payload, Mapping) else None
    if not isinstance(data, Mapping):
        data = payload if isinstance(payload, Mapping) else {}
    raw_models = data.get('models')
    entries: dict[str, Mapping[str, Any]] = {}
    if isinstance(raw_models, list):
        for item in raw_models:
            if isinstance(item, Mapping) and item.get('id'):
                entries[str(item['id'])] = item
    agents = data.get('agents')
    ordered: list[str] = []
    if isinstance(agents, list):
        for agent in agents:
            if isinstance(agent, Mapping) and str(agent.get('name') or '') == 'cli':
                models = agent.get('models')
                if isinstance(models, list):
                    ordered = [str(item) for item in models if isinstance(item, str)]
                break
    ids = ordered or list(entries.keys())
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for model_id in ids:
        if not model_id or model_id in seen:
            continue
        entry = entries.get(model_id, {})
        if entry.get('disabled'):
            continue
        seen.add(model_id)
        result.append(
            {
                'id': model_id,
                'name': str(entry.get('name') or model_id),
                'contextWindow': _int_or_none(entry.get('maxInputTokens') or entry.get('contextWindow')),
                'maxOutputTokens': _int_or_none(entry.get('maxOutputTokens')),
            }
        )
    return result


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return int(value) if value > 0 else None
