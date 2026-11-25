"""`POST /v1/messages` + `/v1/messages/count_tokens`：Anthropic Messages ↔ 上游 Chat。

请求方向（Anthropic → Chat）：

- `system`（字符串或 text 块数组）→ 首条 system；
- `messages[].content` 的 `tool_result` 属于**上一轮调用**，必须拆成独立的
  `role: tool` 消息并排在本次普通内容**之前**（参考实现曾把文本排前面，导致
  tool 消息紧跟一条 user 消息，上游工具配对校验直接失败——这里不重复该缺陷）；
- `tool_use` → assistant 的 `tool_calls`；`input` 对象序列化成 `arguments` 字符串；
- `thinking` / `redacted_thinking` 历史块：上游 chat 协议没有 Anthropic 的
  thinking 通道，但有等价的 `reasoning_content` 字段，因此按**透传**处理（把客户端
  自己给回的明文挂到 assistant 的 `reasoning_content` 上，不新增、不改写）；
- `thinking` 参数（`{type,budget_tokens}`）与 `output_config.effort` 映射成
  `reasoning_effort`，避免「设了档位却没用」；无法映射的形态丢弃并记 debug。

响应方向（Chat SSE → Anthropic SSE）：

`message_start` → `content_block_start` → `content_block_delta`×N →
`content_block_stop` → `message_delta` → `message_stop`。工具调用走
`input_json_delta`；`stream=false` 返回一次性 JSON（**不是** SSE）。

**已知缺口（明确丢弃，不伪造）**：上游 `reasoning_content` 不翻译成 Anthropic
`thinking` 块——thinking 块需要 `signature` 供下一轮回传，我们算不出可信签名，
伪造会让客户端在第二轮被上游拒绝。丢弃时打 debug 并累加
`metrics.notes['thinking_dropped']`。需要思考过程的客户端请改用 `/v1/chat/completions`
的 `reasoning_content`。
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, AsyncIterator, Mapping

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..api.deps import get_runtime
from ..runtime import Runtime
from . import errors
from .auth import ApiKeyContext, require_api_key
from .chat import CompletionAccumulator, collect_accumulator
from .relay import (
    PROTOCOL_MESSAGES,
    ChatRelay,
    client_ip,
    explicit_session_hint,
    read_json_body,
    sse_headers,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=['gateway'])

STREAM_MEDIA_TYPE = 'text/event-stream'

STOP_REASONS = {
    'stop': 'end_turn',
    'tool_calls': 'tool_use',
    'function_call': 'tool_use',
    'length': 'max_tokens',
    'content_filter': 'end_turn',
}

EFFORT_MAP = {'low': 'low', 'medium': 'medium', 'high': 'high', 'xhigh': 'xhigh', 'max': 'max'}


# ── 请求：Anthropic → Chat ───────────────────────────────
def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping) and block.get('type') == 'text':
                parts.append(str(block.get('text') or ''))
        return ''.join(parts)
    return ''


def _image_part(source: object) -> dict[str, Any] | None:
    """Anthropic image source → chat 的 image_url part（不认识的形态跳过）。"""
    if not isinstance(source, Mapping):
        return None
    kind = source.get('type')
    if kind == 'base64':
        media = str(source.get('media_type') or 'image/png')
        data = str(source.get('data') or '')
        if not data:
            return None
        return {'type': 'image_url', 'image_url': {'url': f'data:{media};base64,{data}'}}
    if kind == 'url':
        url = str(source.get('url') or '')
        if url:
            return {'type': 'image_url', 'image_url': {'url': url}}
    return None


def _convert_assistant(blocks: list[Any]) -> dict[str, Any]:
    """assistant 内容块 → 一条 chat assistant 消息。"""
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    reasoning: list[str] = []
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        kind = block.get('type')
        if kind == 'text':
            texts.append(str(block.get('text') or ''))
        elif kind == 'tool_use':
            tool_calls.append(
                {
                    'id': str(block.get('id') or f'call_{uuid.uuid4().hex[:12]}'),
                    'type': 'function',
                    'function': {
                        'name': str(block.get('name') or ''),
                        # Anthropic 的 input 是对象，chat 的 arguments 必须是字符串
                        'arguments': json.dumps(block.get('input') or {}, ensure_ascii=False),
                    },
                }
            )
        elif kind in ('thinking', 'redacted_thinking'):
            # 透传客户端自己给回的推理明文（不新增内容）；拿不到明文就不挂字段。
            text = block.get('thinking')
            if not isinstance(text, str) or not text:
                text = block.get('data')
            if isinstance(text, str) and text:
                reasoning.append(text)
        # 其他（document 等）忽略
    message: dict[str, Any] = {'role': 'assistant'}
    content = ''.join(texts)
    message['content'] = content or None
    if tool_calls:
        message['tool_calls'] = tool_calls
    if reasoning:
        message['reasoning_content'] = ''.join(reasoning)
    return message


def _convert_user(blocks: list[Any]) -> list[dict[str, Any]]:
    """user 内容块 → 消息列表：工具结果在前，普通内容在后（顺序即协议）。"""
    tool_messages: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    texts: list[str] = []
    tool_images: list[dict[str, Any]] = []

    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        kind = block.get('type')
        if kind == 'text':
            value = str(block.get('text') or '')
            if value:
                texts.append(value)
        elif kind == 'image':
            part = _image_part(block.get('source'))
            if part:
                parts.append(part)
        elif kind == 'tool_result':
            raw = block.get('content')
            result_text = _text_of(raw)
            if isinstance(raw, list):
                for sub in raw:
                    if isinstance(sub, Mapping) and sub.get('type') == 'image':
                        part = _image_part(sub.get('source'))
                        if part:
                            tool_images.append(part)
            if not result_text:
                result_text = '[图片]' if tool_images else ''
            tool_messages.append(
                {
                    'role': 'tool',
                    'tool_call_id': str(block.get('tool_use_id') or ''),
                    'content': result_text,
                }
            )
    messages = list(tool_messages)
    # 工具结果里的图片不能塞进 role:tool（content 只能是字符串），
    # 提升到紧随其后的 user 消息里，与人类上传的图片同等对待。
    images = tool_images + parts
    if images:
        content_parts: list[dict[str, Any]] = []
        if texts:
            content_parts.append({'type': 'text', 'text': ''.join(texts)})
        messages.append({'role': 'user', 'content': content_parts + images})
    elif texts:
        messages.append({'role': 'user', 'content': ''.join(texts)})
    return messages


def _convert_tools(tools: object) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(tools, list):
        return result
    for tool in tools:
        if not isinstance(tool, Mapping):
            continue
        if isinstance(tool.get('function'), Mapping):
            result.append(dict(tool))
            continue
        function: dict[str, Any] = {'name': str(tool.get('name') or '')}
        if 'description' in tool:
            function['description'] = tool['description']
        if 'input_schema' in tool:
            function['parameters'] = tool['input_schema']
        result.append({'type': 'function', 'function': function})
    return result


def _convert_tool_choice(choice: object) -> object:
    if isinstance(choice, str):
        return choice
    if not isinstance(choice, Mapping):
        return choice
    kind = str(choice.get('type') or '')
    if kind == 'auto':
        return 'auto'
    if kind == 'any':
        return 'required'
    if kind == 'none':
        return 'none'
    if kind == 'tool':
        return {'type': 'function', 'function': {'name': str(choice.get('name') or '')}}
    return choice


def _reasoning_effort(body: Mapping[str, Any]) -> str | None:
    """`output_config.effort` 优先，其次 `thinking.budget_tokens` 分档。"""
    effort: str | None = None
    config = body.get('output_config')
    if isinstance(config, Mapping):
        raw = config.get('effort')
        if isinstance(raw, str) and raw.strip().lower() in EFFORT_MAP:
            effort = EFFORT_MAP[raw.strip().lower()]
    if effort is None:
        thinking = body.get('thinking')
        budget = thinking.get('budget_tokens') if isinstance(thinking, Mapping) else None
        if isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0:
            if budget < 4096:
                effort = 'low'
            elif budget < 16384:
                effort = 'medium'
            elif budget < 65536:
                effort = 'high'
            else:
                effort = 'max'
    return effort


def to_chat_request(body: Mapping[str, Any]) -> dict[str, Any]:
    """Anthropic Messages 请求体 → Chat Completions 请求体（上游恒流式）。"""
    model = str(body.get('model') or '').strip()
    out: dict[str, Any] = {'model': model, 'stream': True}
    messages: list[dict[str, Any]] = []

    system = body.get('system')
    if isinstance(system, str) and system.strip():
        messages.append({'role': 'system', 'content': system})
    elif isinstance(system, list):
        text = _text_of(system)
        if text.strip():
            messages.append({'role': 'system', 'content': text})

    for raw in body.get('messages') or []:
        if not isinstance(raw, Mapping):
            continue
        role = str(raw.get('role') or '')
        content = raw.get('content')
        if isinstance(content, str):
            messages.append({'role': role, 'content': content})
            continue
        if not isinstance(content, list):
            continue
        if role == 'assistant':
            if content:
                messages.append(_convert_assistant(content))
        else:
            messages.extend(_convert_user(content))

    out['messages'] = messages
    tools = _convert_tools(body.get('tools'))
    if tools:
        out['tools'] = tools
    if 'tool_choice' in body:
        out['tool_choice'] = _convert_tool_choice(body['tool_choice'])
    if isinstance(body.get('max_tokens'), int):
        out['max_tokens'] = body['max_tokens']
    if isinstance(body.get('temperature'), (int, float)):
        out['temperature'] = body['temperature']
    if isinstance(body.get('top_p'), (int, float)):
        out['top_p'] = body['top_p']
    stops = body.get('stop_sequences')
    if isinstance(stops, list) and stops:
        out['stop'] = [str(item) for item in stops if isinstance(item, str)]
    effort = _reasoning_effort(body)
    if effort:
        out['reasoning_effort'] = effort
    if isinstance(body.get('thinking'), Mapping):
        # 请求里的 thinking 参数本身没有 chat 等价物（只有 effort 可映射）；
        # 明确记一条 debug，便于排障时知道档位是从哪来的。
        log.debug('anthropic: thinking param mapped to reasoning_effort=%s', effort or '-')
    return out


def validate_payload(body: Mapping[str, Any]) -> tuple[str, bool]:
    model = body.get('model')
    if not isinstance(model, str) or not model.strip():
        raise errors.invalid_request("Missing required parameter: 'model'.", param='model')
    messages = body.get('messages')
    if not isinstance(messages, list) or not messages:
        raise errors.invalid_request("Missing required parameter: 'messages'.", param='messages')
    return model.strip(), bool(body.get('stream'))


# ── 响应：Chat → Anthropic ───────────────────────────────
def usage_fields(usage: Mapping[str, Any] | None) -> dict[str, int]:
    """Anthropic 口径：`input_tokens` **不含**缓存，缓存单列（相加不重复计数）。"""
    data = usage if isinstance(usage, Mapping) else {}
    prompt = _as_int(data.get('prompt_tokens'))
    completion = _as_int(data.get('completion_tokens'))
    hit = _as_int(data.get('prompt_cache_hit_tokens'))
    write = _as_int(data.get('prompt_cache_write_tokens'))
    if not hit:
        details = data.get('prompt_tokens_details')
        if isinstance(details, Mapping):
            hit = _as_int(details.get('cached_tokens'))
    return {
        'input_tokens': max(0, prompt - hit - write),
        'cache_read_input_tokens': hit,
        'cache_creation_input_tokens': write,
        'output_tokens': completion,
    }


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _event(name: str, payload: dict[str, Any]) -> bytes:
    body = {'type': name, **payload}
    return f'event: {name}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n'.encode('utf-8')


def to_message_object(accumulator: CompletionAccumulator, model: str, msg_id: str | None = None) -> dict[str, Any]:
    """非流式：聚合后的 chat.completion → Anthropic Message。"""
    message = accumulator.build()['choices'][0]['message']
    content: list[dict[str, Any]] = []
    text = message.get('content')
    if isinstance(text, str) and text:
        content.append({'type': 'text', 'text': text})
    for call in message.get('tool_calls') or []:
        function = call.get('function') or {}
        arguments = function.get('arguments')
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) and arguments else {}
        except ValueError:
            parsed = {'_raw': arguments}
        content.append(
            {
                'type': 'tool_use',
                'id': str(call.get('id') or f'toolu_{uuid.uuid4().hex[:12]}'),
                'name': str(function.get('name') or ''),
                'input': parsed if isinstance(parsed, Mapping) else {},
            }
        )
    finish = accumulator.finish_reason or 'stop'
    return {
        'id': msg_id or f'msg_{uuid.uuid4().hex[:24]}',
        'type': 'message',
        'role': 'assistant',
        'content': content,
        'model': model,
        'stop_reason': STOP_REASONS.get(finish, 'end_turn'),
        'stop_sequence': None,
        'usage': usage_fields(accumulator.usage),
    }


class AnthropicStreamTranslator:
    """Chat SSE 帧 → Anthropic Messages SSE 事件（逐帧增量）。"""

    def __init__(self, model: str, *, thinking_dropped: int = 0) -> None:
        self.model = model
        self.msg_id = f'msg_{uuid.uuid4().hex[:24]}'
        self.started = False
        self.finished = False
        self.next_index = 0
        self.usage: dict[str, Any] = {}
        self.finish_reason: str | None = None
        self.saw_tool = False

        self.text_index: int | None = None
        self.text_open = False
        self.tools: dict[int, dict[str, Any]] = {}
        self.thinking_dropped = thinking_dropped

    def start(self) -> list[bytes]:
        if self.started:
            return []
        self.started = True
        return [
            _event(
                'message_start',
                {
                    'message': {
                        'id': self.msg_id,
                        'type': 'message',
                        'role': 'assistant',
                        'model': self.model,
                        'content': [],
                        'stop_reason': None,
                        'stop_sequence': None,
                        'usage': {'input_tokens': 0, 'output_tokens': 0},
                    }
                },
            )
        ]

    def _open_text(self) -> list[bytes]:
        self.text_index = self.next_index
        self.next_index += 1
        self.text_open = True
        return [
            _event(
                'content_block_start',
                {'index': self.text_index, 'content_block': {'type': 'text', 'text': ''}},
            )
        ]

    def _close_text(self) -> list[bytes]:
        if not self.text_open or self.text_index is None:
            return []
        self.text_open = False
        return [_event('content_block_stop', {'index': self.text_index})]

    def _close_tools(self) -> list[bytes]:
        out: list[bytes] = []
        for seq in sorted(self.tools):
            state = self.tools[seq]
            if state.get('closed'):
                continue
            state['closed'] = True
            out.append(_event('content_block_stop', {'index': state['index']}))
        return out

    def _open_tool(self, seq: int, call_id: str, name: str) -> list[bytes]:
        index = self.next_index
        self.next_index += 1
        self.tools[seq] = {'index': index, 'id': call_id, 'name': name, 'args': '', 'closed': False}
        self.saw_tool = True
        return [
            _event(
                'content_block_start',
                {
                    'index': index,
                    'content_block': {
                        'type': 'tool_use',
                        'id': call_id,
                        'name': name,
                        'input': {},
                    },
                },
            )
        ]

    def feed(self, frame: Mapping[str, Any]) -> list[bytes]:
        if self.finished:
            return []
        out: list[bytes] = []
        if not self.started:
            out += self.start()
        if frame.get('model'):
            self.model = str(frame['model'])
        usage = frame.get('usage')
        if isinstance(usage, Mapping) and usage:
            self.usage = dict(usage)

        choices = frame.get('choices')
        if not isinstance(choices, list) or not choices:
            return out
        choice = choices[0] if isinstance(choices[0], Mapping) else {}
        delta = choice.get('delta')
        if not isinstance(delta, Mapping):
            delta = choice.get('message') if isinstance(choice.get('message'), Mapping) else {}

        reasoning = delta.get('reasoning_content') or delta.get('reasoning')
        if isinstance(reasoning, str) and reasoning:
            # 明确丢弃：没有可信 signature，伪造 thinking 块会让下一轮回放被拒。
            self.thinking_dropped += len(reasoning)
            log.debug('anthropic: reasoning_content dropped (%d chars)', len(reasoning))

        text = delta.get('content')
        if isinstance(text, str) and text:
            if self.tools:
                out += self._close_tools()
            if not self.text_open:
                out += self._open_text()
            out.append(
                _event(
                    'content_block_delta',
                    {
                        'index': self.text_index,
                        'delta': {'type': 'text_delta', 'text': text},
                    },
                )
            )

        calls = delta.get('tool_calls')
        if isinstance(calls, list):
            for position, call in enumerate(calls):
                if not isinstance(call, Mapping):
                    continue
                seq = call.get('index')
                if not isinstance(seq, int):
                    seq = position
                function = call.get('function') if isinstance(call.get('function'), Mapping) else {}
                if seq not in self.tools:
                    out += self._close_text()
                    # 新工具块开始前，先关掉上一个（Anthropic 的块是顺序的）
                    out += self._close_tools()
                    out += self._open_tool(
                        seq,
                        str(call.get('id') or f'toolu_{uuid.uuid4().hex[:12]}'),
                        str(function.get('name') or ''),
                    )
                state = self.tools[seq]
                if isinstance(call.get('id'), str) and call['id']:
                    state['id'] = call['id']
                if isinstance(function.get('name'), str) and function['name'] and not state['name']:
                    state['name'] = function['name']
                arguments = function.get('arguments')
                if isinstance(arguments, str) and arguments:
                    state['args'] += arguments
                    out.append(
                        _event(
                            'content_block_delta',
                            {
                                'index': state['index'],
                                'delta': {'type': 'input_json_delta', 'partial_json': arguments},
                            },
                        )
                    )

        finish = choice.get('finish_reason')
        if finish:
            # 只记录，不立刻收尾：usage 在末帧（choices 为空）才到，提前收尾会丢。
            self.finish_reason = str(finish)
        return out

    def finish(self) -> list[bytes]:
        if self.finished:
            return []
        self.finished = True
        out: list[bytes] = []
        if not self.started:
            out += self.start()
        out += self._close_text()
        out += self._close_tools()
        reason = self.finish_reason
        if reason is None and self.saw_tool:
            reason = 'tool_calls'
        out.append(
            _event(
                'message_delta',
                {
                    'delta': {
                        'stop_reason': STOP_REASONS.get(str(reason), 'end_turn'),
                        'stop_sequence': None,
                    },
                    # 累计 usage：input_tokens 只有在末尾才拿得到真实值
                    'usage': usage_fields(self.usage),
                },
            )
        )
        out.append(_event('message_stop', {}))
        return out

    def failed(self, message: str) -> list[bytes]:
        """流中失败：发 Anthropic 形状的 error 事件后收尾。"""
        if self.finished:
            return []
        self.finished = True
        return [
            _event(
                'error',
                {'error': {'type': 'api_error', 'message': message[:300]}},
            )
        ]


# ── 路由 ────────────────────────────────────────────────
@router.post('/messages')
async def create_message(
    request: Request,
    runtime: Runtime = Depends(get_runtime),
    key: ApiKeyContext = Depends(require_api_key),
) -> Any:
    payload = await read_json_body(request)
    requested, stream_requested = validate_payload(payload)
    model, model_alias = runtime.gateway.prefs.resolve(requested)
    runtime.gateway.keys.check_model_names(key, requested, model)
    variant = runtime.gateway.keys.check_variant(key)

    chat_body = to_chat_request({**payload, 'model': model})
    relay = ChatRelay(
        runtime,
        key,
        protocol=PROTOCOL_MESSAGES,
        model=model,
        model_alias=model_alias,
        client_ip=client_ip(request),
        stream_requested=stream_requested,
    )
    try:
        await relay.open(
            chat_body, variant=variant, session_key=explicit_session_hint(request, payload)
        )
    except errors.GatewayError as exc:
        await relay.finish(ok=False, status_code=exc.status_code, error_code=exc.code or 'error')
        raise

    if stream_requested:
        return StreamingResponse(
            _translate_stream(relay),
            status_code=200,
            media_type=STREAM_MEDIA_TYPE,
            headers=relay.stream_headers(),
        )

    try:
        accumulator = await collect_accumulator(relay)
    except errors.GatewayError as exc:
        await relay.finish(ok=False, status_code=exc.status_code, error_code=exc.code or 'error')
        raise
    body = to_message_object(accumulator, model)
    await relay.finish(ok=True, status_code=200)
    return JSONResponse(body, headers=relay.response_headers())


async def _translate_stream(relay: ChatRelay) -> AsyncIterator[bytes]:
    translator = AnthropicStreamTranslator(relay.model)
    ok = True
    try:
        for event in translator.start():
            yield event
        async for frame in relay.iter_frames():
            for event in translator.feed(frame):
                yield event
        for event in translator.finish():
            yield event
    except GeneratorExit:
        ok = False
        raise
    except Exception as exc:  # noqa: BLE001
        ok = False
        log.warning(
            'messages 流中断 account=%s key=%s err=%s',
            relay.selection.account_id if relay.selection else '-',
            relay.key.label,
            type(exc).__name__,
        )
        for event in translator.failed('Upstream stream aborted; please retry.'):
            yield event
    finally:
        relay.set_usage(translator.usage)
        if translator.thinking_dropped:
            relay.runtime.gateway.metrics.note('thinking_dropped')
            log.debug(
                'anthropic: dropped %d chars of reasoning_content (no signature support)',
                translator.thinking_dropped,
            )
        await relay.finish(
            ok=ok,
            status_code=200 if ok else 502,
            error_code='' if ok else 'stream_aborted',
        )


# ── count_tokens（保守估算）───────────────────────────────
def estimate_tokens(text: str) -> int:
    """按字符类别估算 token：CJK 约 1 字符 1 token，其余约 4 字符 1 token。

    高估是安全方向：客户端按估算留余量，低估会让真实请求在发出去时被上游以
    「上下文过长」拒绝，而用户看不出是估算接口给了错数字。
    """
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        cp = ord(ch)
        if (
            0x3000 <= cp <= 0x9FFF
            or 0xAC00 <= cp <= 0xD7AF
            or 0xF900 <= cp <= 0xFAFF
            or 0xFF00 <= cp <= 0xFFEF
            or 0x20000 <= cp <= 0x2FA1F
        ):
            cjk += 1
        else:
            other += 1
    return cjk + (other + 3) // 4


@router.post('/messages/count_tokens')
async def count_tokens(
    request: Request,
    runtime: Runtime = Depends(get_runtime),
    key: ApiKeyContext = Depends(require_api_key),
) -> Any:
    """粗略估算输入 token 数（**估算**，不是上游分词器的真实值）。"""
    payload = await read_json_body(request)
    model = payload.get('model')
    if not isinstance(model, str) or not model.strip():
        raise errors.invalid_request("Missing required parameter: 'model'.", param='model')
    model = model.strip()
    # count_tokens 也要接受别名（客户端计数时用的就是别名），但只做白名单校验，
    # 不发上游、不改写实际模型。
    real_model, _alias = runtime.gateway.prefs.resolve(model)
    runtime.gateway.keys.check_model_names(key, model, real_model)

    total = 0
    blocks = 0
    system = payload.get('system')
    if system:
        blocks += 1
        total += estimate_tokens(system if isinstance(system, str) else _text_of(system))
    messages = payload.get('messages')
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, Mapping):
                continue
            blocks += 1
            total += estimate_tokens(_text_of(message.get('content')))
    tools = payload.get('tools')
    if isinstance(tools, list):
        for tool in tools:
            if isinstance(tool, Mapping):
                blocks += 1
                total += estimate_tokens(json.dumps(tool, ensure_ascii=False))
    # 每块 4 token 的结构开销：消息/工具边界在真实分词里都要额外占位（宁可高估）。
    estimated = max(1, total + blocks * 4)
    return JSONResponse(
        {
            'input_tokens': estimated,
            # 明确标注这是估算值：调用方据此留余量，而不是当成真实用量记账。
            'estimated': True,
            'estimator': 'char-class-v1',
        },
        headers={'Cache-Control': 'no-store', 'X-OFA-Token-Estimate': '1'},
    )
