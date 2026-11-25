"""`POST /v1/responses`：OpenAI Responses API ↔ 上游 Chat Completions。

协议映射（字段与事件名对齐官方文档，参考 workbuddy-manager 的 `responses.py`）：

- 请求：`instructions` → system；`input`（字符串或 item 数组）→ messages；
  `function_call` item 合并进**同一条** assistant 消息的 `tool_calls`；
  `function_call_output` → `role: tool`；`tools` 扁平结构 → chat 嵌套结构；
  `max_output_tokens` → `max_tokens`；`reasoning.effort` → `reasoning_effort`。
- 响应：`response.created` → `response.in_progress` → `output_item.added` →
  `content_part.added` → `output_text.delta`×N → `output_text.done` →
  `content_part.done` → `output_item.done` → `response.completed`；工具调用走
  `function_call_arguments.delta` / `.done`。每个事件都带 `event:` 行与
  `sequence_number`（只给 `data:` 会让解析器拿不到类型而整帧跳过）。
- `stream=false` 返回一次性 JSON（`object: "response"`），不返回 SSE。

**已知不支持（显式报错，不静默）**：`previous_response_id`。本服务不落会话状态，
拿不到上一轮的 output，硬拼会给出错误的上下文；因此直接 400
`previous_response_not_supported`，让客户端改用完整 input 重发。
`reasoning` item / 上游 `reasoning_content` 也**不**翻译成 reasoning 输出项
（缺 `encrypted_content` 凭据，伪造会被下一轮回放打回），只丢弃并记 debug。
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
from . import errors
from .auth import ApiKeyContext, require_api_key
from .chat import CompletionAccumulator, collect_accumulator
from .relay import (
    PROTOCOL_RESPONSES,
    ChatRelay,
    client_ip,
    explicit_session_hint,
    read_json_body,
    sse_headers,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=['gateway'])

STREAM_MEDIA_TYPE = 'text/event-stream'


# ── 请求：Responses → Chat ───────────────────────────────
def text_of_parts(content: object) -> tuple[str, list[dict[str, Any]]]:
    """从 Responses 的 content parts 取 (文本, 图片 parts)。

    支持 `input_text` / `output_text` / `text` / `input_image`；未知类型忽略。
    """
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return '', []
    texts: list[str] = []
    images: list[dict[str, Any]] = []
    for part in content:
        if isinstance(part, str):
            texts.append(part)
            continue
        if not isinstance(part, Mapping):
            continue
        kind = part.get('type')
        if kind in (None, 'input_text', 'output_text', 'text'):
            value = part.get('text')
            if isinstance(value, str):
                texts.append(value)
        elif kind in ('input_image', 'image_url'):
            url = part.get('image_url')
            if isinstance(url, Mapping):
                url = url.get('url')
            if isinstance(url, str) and url:
                images.append({'type': 'image_url', 'image_url': {'url': url}})
    return ''.join(texts), images


def _content_for_chat(content: object) -> Any:
    text, images = text_of_parts(content)
    if images:
        return ([{'type': 'text', 'text': text}] if text else []) + images
    return text


def _tool_output_text(output: object) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        text, _ = text_of_parts(output)
        return text if text else json.dumps(output, ensure_ascii=False)
    if output is None:
        return ''
    return json.dumps(output, ensure_ascii=False)


def _convert_tools(tools: object) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(tools, list):
        return result
    for tool in tools:
        if not isinstance(tool, Mapping):
            continue
        if tool.get('type') not in (None, 'function'):
            continue
        if isinstance(tool.get('function'), Mapping):
            result.append(dict(tool))  # 已经是 chat 形态
            continue
        function: dict[str, Any] = {'name': str(tool.get('name') or '')}
        for key in ('description', 'parameters', 'strict'):
            if key in tool:
                function[key] = tool[key]
        result.append({'type': 'function', 'function': function})
    return result


def _convert_tool_choice(choice: object) -> object:
    if isinstance(choice, str):
        return choice
    if isinstance(choice, Mapping):
        kind = str(choice.get('type') or '')
        if kind == 'function':
            name = choice.get('name')
            if not name and isinstance(choice.get('function'), Mapping):
                name = choice['function'].get('name')
            return {'type': 'function', 'function': {'name': str(name or '')}}
        if kind in ('auto', 'required', 'none'):
            return kind
    return choice


def _convert_input(items: list[Any]) -> list[dict[str, Any]]:
    """Responses input item 数组 → chat messages。

    两个必须做对的点（参考实现的已知缺陷都在这）：
    1. 连续的 `function_call` 合并进**同一条** assistant 消息——拆成多条会让上游
       在「上一个工具结果还没回」的校验上直接 400；
    2. `function_call_output` 必须在 assistant 之后**立刻**转成 `role: tool`，
       中间不能插用户消息，否则工具配对顺序错乱。
    """
    messages: list[dict[str, Any]] = []
    pending_text: str | None = None
    pending_calls: list[dict[str, Any]] = []

    def flush_assistant() -> None:
        nonlocal pending_text, pending_calls
        if pending_text is None and not pending_calls:
            return
        message: dict[str, Any] = {'role': 'assistant', 'content': pending_text or None}
        if pending_calls:
            message['tool_calls'] = list(pending_calls)
        messages.append(message)
        pending_text = None
        pending_calls = []

    for item in items:
        if not isinstance(item, Mapping):
            continue
        kind = item.get('type')
        role = item.get('role')

        if kind == 'function_call':
            arguments = item.get('arguments')
            pending_calls.append(
                {
                    'id': str(item.get('call_id') or item.get('id') or f'call_{uuid.uuid4().hex[:12]}'),
                    'type': 'function',
                    'function': {
                        'name': str(item.get('name') or ''),
                        'arguments': arguments
                        if isinstance(arguments, str)
                        else json.dumps(arguments or {}, ensure_ascii=False),
                    },
                }
            )
            continue

        flush_assistant()

        if kind == 'function_call_output':
            messages.append(
                {
                    'role': 'tool',
                    'tool_call_id': str(item.get('call_id') or ''),
                    'content': _tool_output_text(item.get('output')),
                }
            )
            continue

        if kind == 'reasoning':
            # 不伪造 reasoning 输出项，也不把凭据缺失的 item 传上游（见模块文档）。
            log.debug('responses: reasoning item dropped (no encrypted_content support)')
            continue

        if kind in (None, 'message') and role:
            mapped_role = 'system' if role == 'developer' else str(role)
            content = _content_for_chat(item.get('content'))
            if mapped_role == 'assistant':
                pending_text = (pending_text or '') + (content if isinstance(content, str) else '')
                continue
            messages.append({'role': mapped_role, 'content': content})
            continue

        if role:  # 未知 type 但带 role：按普通消息兜底
            messages.append({'role': str(role), 'content': _content_for_chat(item.get('content'))})

    flush_assistant()
    return messages


def to_chat_request(body: Mapping[str, Any]) -> dict[str, Any]:
    """Responses 请求体 → Chat Completions 请求体（上游恒流式）。"""
    model = str(body.get('model') or '').strip()
    out: dict[str, Any] = {'model': model, 'stream': True}

    messages: list[dict[str, Any]] = []
    instructions = body.get('instructions')
    if isinstance(instructions, str) and instructions.strip():
        messages.append({'role': 'system', 'content': instructions})
    elif isinstance(instructions, list):
        text, _ = text_of_parts(instructions)
        if text:
            messages.append({'role': 'system', 'content': text})

    raw_input = body.get('input')
    if isinstance(raw_input, str):
        messages.append({'role': 'user', 'content': raw_input})
    elif isinstance(raw_input, list):
        messages.extend(_convert_input(raw_input))
    out['messages'] = messages

    tools = _convert_tools(body.get('tools'))
    if tools:
        out['tools'] = tools
    if 'tool_choice' in body:
        out['tool_choice'] = _convert_tool_choice(body['tool_choice'])
    if isinstance(body.get('max_output_tokens'), int):
        out['max_tokens'] = body['max_output_tokens']
    for key in ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty', 'seed', 'stop'):
        if key in body:
            out[key] = body[key]
    reasoning = body.get('reasoning')
    if isinstance(reasoning, Mapping) and isinstance(reasoning.get('effort'), str):
        out['reasoning_effort'] = reasoning['effort']
    text_format = body.get('text')
    if isinstance(text_format, Mapping) and isinstance(text_format.get('format'), Mapping):
        fmt = text_format['format']
        kind = str(fmt.get('type') or '')
        if kind == 'json_object':
            out['response_format'] = {'type': 'json_object'}
        elif kind == 'json_schema':
            out['response_format'] = {
                'type': 'json_schema',
                'json_schema': {
                    'name': str(fmt.get('name') or 'response'),
                    'schema': fmt.get('schema') or {},
                },
            }
    return out


def validate_payload(body: Mapping[str, Any]) -> tuple[str, bool]:
    model = body.get('model')
    if not isinstance(model, str) or not model.strip():
        raise errors.invalid_request("Missing required parameter: 'model'.", param='model')
    if body.get('previous_response_id'):
        raise errors.GatewayError(
            400,
            'previous_response_id is not supported by this gateway: OFA keeps no server-side '
            'response state. Resend the full conversation in input instead.',
            code='previous_response_not_supported',
            param='previous_response_id',
        )
    raw_input = body.get('input')
    if raw_input is None:
        raise errors.invalid_request("Missing required parameter: 'input'.", param='input')
    if not isinstance(raw_input, (str, list)):
        raise errors.invalid_request("'input' must be a string or an array.", param='input')
    return model.strip(), bool(body.get('stream'))


# ── 响应：Chat → Responses ───────────────────────────────
def _usage_object(usage: Mapping[str, Any] | None) -> dict[str, Any]:
    """Responses 口径：`input_tokens` **含**缓存，缓存单列在 details 里。"""
    data = usage if isinstance(usage, Mapping) else {}
    prompt = _as_int(data.get('prompt_tokens'))
    completion = _as_int(data.get('completion_tokens'))
    details = data.get('prompt_tokens_details')
    cached = _as_int(details.get('cached_tokens')) if isinstance(details, Mapping) else 0
    if not cached:
        cached = _as_int(data.get('prompt_cache_hit_tokens'))
    out_details = data.get('completion_tokens_details')
    reasoning = _as_int(out_details.get('reasoning_tokens')) if isinstance(out_details, Mapping) else 0
    return {
        'input_tokens': prompt,
        'input_tokens_details': {'cached_tokens': cached},
        'output_tokens': completion,
        'output_tokens_details': {'reasoning_tokens': reasoning},
        'total_tokens': prompt + completion,
    }


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _message_item(text: str, item_id: str) -> dict[str, Any]:
    return {
        'type': 'message',
        'id': item_id,
        'status': 'completed',
        'role': 'assistant',
        'content': [{'type': 'output_text', 'text': text, 'annotations': []}],
    }


def _function_call_item(call_id: str, item_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        'type': 'function_call',
        'id': item_id,
        'call_id': call_id,
        'name': name,
        'arguments': arguments,
        'status': 'completed',
    }


def _response_object(
    *,
    resp_id: str,
    model: str,
    created_at: int,
    status: str,
    output: list[dict[str, Any]],
    usage: Mapping[str, Any] | None,
    incomplete: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        'id': resp_id,
        'object': 'response',
        'created_at': created_at,
        'status': status,
        'model': model,
        'output': output,
        'incomplete_details': incomplete,
        'error': error,
        'usage': _usage_object(usage),
    }


def to_response_object(accumulator: CompletionAccumulator, model: str, resp_id: str | None = None) -> dict[str, Any]:
    """非流式：把聚合后的 chat.completion 映射成 Responses 响应体。"""
    message = accumulator.build()['choices'][0]['message']
    output: list[dict[str, Any]] = []
    for call in message.get('tool_calls') or []:
        function = call.get('function') or {}
        output.append(
            _function_call_item(
                str(call.get('id') or ''),
                f'fc_{uuid.uuid4().hex[:20]}',
                str(function.get('name') or ''),
                str(function.get('arguments') or '{}'),
            )
        )
    content = message.get('content')
    if isinstance(content, str) and content:
        output.append(_message_item(content, f'msg_{uuid.uuid4().hex[:20]}'))
    finish = accumulator.finish_reason or 'stop'
    status, incomplete = ('completed', None) if finish != 'length' else (
        'incomplete',
        {'reason': 'max_output_tokens'},
    )
    body = _response_object(
        resp_id=resp_id or f'resp_{uuid.uuid4().hex[:24]}',
        model=model,
        created_at=accumulator.created if accumulator.created is not None else int(time.time()),
        status=status,
        output=output,
        usage=accumulator.usage,
        incomplete=incomplete,
    )
    body['output_text'] = content if isinstance(content, str) else ''
    return body


class ResponsesStreamTranslator:
    """Chat SSE 帧 → Responses 语义事件（逐帧增量，不整包缓冲）。"""

    def __init__(self, model: str, resp_id: str | None = None) -> None:
        self.model = model
        self.resp_id = resp_id or f'resp_{uuid.uuid4().hex[:24]}'
        self.created_at = int(time.time())
        self.sequence = 0
        self.started = False
        self.finished = False
        self.items: list[dict[str, Any]] = []
        self.next_index = 0
        self.usage: dict[str, Any] = {}
        self.finish_reason: str | None = None

        self.text_index: int | None = None
        self.text_id = ''
        self.text_buf = ''
        self.text_open = False

        self.tools: dict[int, dict[str, Any]] = {}

    # ── 事件封装 ──
    def _event(self, name: str, payload: dict[str, Any]) -> bytes:
        self.sequence += 1
        body = {'type': name, 'sequence_number': self.sequence, **payload}
        return f'event: {name}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n'.encode('utf-8')

    def start(self) -> list[bytes]:
        if self.started:
            return []
        self.started = True
        response = _response_object(
            resp_id=self.resp_id,
            model=self.model,
            created_at=self.created_at,
            status='in_progress',
            output=[],
            usage=None,
        )
        return [
            self._event('response.created', {'response': response}),
            self._event('response.in_progress', {'response': response}),
        ]

    # ── 文本项 ──
    def _open_text(self) -> list[bytes]:
        self.text_index = self.next_index
        self.next_index += 1
        self.text_id = f'msg_{uuid.uuid4().hex[:20]}'
        self.text_open = True
        return [
            self._event(
                'response.output_item.added',
                {
                    'output_index': self.text_index,
                    'item': {
                        'type': 'message',
                        'id': self.text_id,
                        'status': 'in_progress',
                        'role': 'assistant',
                        'content': [],
                    },
                },
            ),
            self._event(
                'response.content_part.added',
                {
                    'output_index': self.text_index,
                    'content_index': 0,
                    'item_id': self.text_id,
                    'part': {'type': 'output_text', 'text': '', 'annotations': []},
                },
            ),
        ]

    def _close_text(self) -> list[bytes]:
        if not self.text_open or self.text_index is None:
            return []
        self.text_open = False
        item = _message_item(self.text_buf, self.text_id)
        self.items.append(item)
        return [
            self._event(
                'response.output_text.done',
                {
                    'output_index': self.text_index,
                    'content_index': 0,
                    'item_id': self.text_id,
                    'text': self.text_buf,
                },
            ),
            self._event(
                'response.content_part.done',
                {
                    'output_index': self.text_index,
                    'content_index': 0,
                    'item_id': self.text_id,
                    'part': {'type': 'output_text', 'text': self.text_buf, 'annotations': []},
                },
            ),
            self._event('response.output_item.done', {'output_index': self.text_index, 'item': item}),
        ]

    # ── 工具项 ──
    def _open_tool(self, seq: int, call_id: str, name: str) -> list[bytes]:
        index = self.next_index
        self.next_index += 1
        state = {
            'index': index,
            'id': f'fc_{uuid.uuid4().hex[:20]}',
            'call_id': call_id,
            'name': name,
            'args': '',
        }
        self.tools[seq] = state
        return [
            self._event(
                'response.output_item.added',
                {
                    'output_index': index,
                    'item': {
                        'type': 'function_call',
                        'id': state['id'],
                        'call_id': call_id,
                        'name': name,
                        # 必须给空串（不能省略）：客户端据此决定是否开始累积参数。
                        'arguments': '',
                        'status': 'in_progress',
                    },
                },
            )
        ]

    def _close_tools(self) -> list[bytes]:
        out: list[bytes] = []
        for seq in sorted(self.tools):
            state = self.tools[seq]
            if state.get('closed'):
                continue
            state['closed'] = True
            item = _function_call_item(state['call_id'], state['id'], state['name'], state['args'])
            self.items.append(item)
            out += [
                self._event(
                    'response.function_call_arguments.done',
                    {
                        'output_index': state['index'],
                        'item_id': state['id'],
                        'arguments': state['args'],
                    },
                ),
                self._event(
                    'response.output_item.done', {'output_index': state['index'], 'item': item}
                ),
            ]
        return out

    # ── 主循环 ──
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
            # 不伪造 reasoning 输出项（缺 encrypted_content），丢弃并记 debug。
            log.debug('responses: reasoning_content dropped (%d chars)', len(reasoning))

        text = delta.get('content')
        if isinstance(text, str) and text:
            if self.tools:
                out += self._close_tools()
            if not self.text_open:
                out += self._open_text()
            self.text_buf += text
            out.append(
                self._event(
                    'response.output_text.delta',
                    {
                        'output_index': self.text_index,
                        'content_index': 0,
                        'item_id': self.text_id,
                        'delta': text,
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
                    out += self._open_tool(
                        seq,
                        str(call.get('id') or f'call_{uuid.uuid4().hex[:12]}'),
                        str(function.get('name') or ''),
                    )
                state = self.tools[seq]
                if isinstance(call.get('id'), str) and call['id']:
                    state['call_id'] = call['id']
                if isinstance(function.get('name'), str) and function['name'] and not state['name']:
                    state['name'] = function['name']
                arguments = function.get('arguments')
                if isinstance(arguments, str) and arguments:
                    state['args'] += arguments
                    out.append(
                        self._event(
                            'response.function_call_arguments.delta',
                            {
                                'output_index': state['index'],
                                'item_id': state['id'],
                                'delta': arguments,
                            },
                        )
                    )

        finish = choice.get('finish_reason')
        if finish:
            # 只记录，不立刻收尾：上游 `include_usage` 的 usage 在**下一帧**
            # （choices 为空）才到，提前 finish 会把 usage 丢掉。
            self.finish_reason = str(finish)
        return out

    def finish(self) -> list[bytes]:
        """收尾（幂等）：关掉打开的输出项，发终止事件。"""
        if self.finished:
            return []
        self.finished = True
        out: list[bytes] = []
        if not self.started:
            out += self.start()
        out += self._close_text()
        out += self._close_tools()
        status = 'incomplete' if self.finish_reason == 'length' else 'completed'
        event = 'response.incomplete' if status == 'incomplete' else 'response.completed'
        response = _response_object(
            resp_id=self.resp_id,
            model=self.model,
            created_at=self.created_at,
            status=status,
            output=self.items,
            usage=self.usage,
            incomplete={'reason': 'max_output_tokens'} if status == 'incomplete' else None,
        )
        out.append(self._event(event, {'response': response}))
        return out

    def failed(self, message: str) -> list[bytes]:
        """流中失败：以 `response.failed` 收尾（状态码已经发出去了，改不了）。"""
        if self.finished:
            return []
        self.finished = True
        self.finish_reason = 'failed'
        response = _response_object(
            resp_id=self.resp_id,
            model=self.model,
            created_at=self.created_at,
            status='failed',
            output=self.items,
            usage=self.usage,
            error={'code': 'upstream_error', 'message': message[:300]},
        )
        return [self._event('response.failed', {'response': response})]


# ── 路由 ────────────────────────────────────────────────
@router.post('/responses')
async def create_response(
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
        protocol=PROTOCOL_RESPONSES,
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
    body = to_response_object(accumulator, model)
    await relay.finish(ok=True, status_code=200)
    return JSONResponse(body, headers=relay.response_headers())


async def _translate_stream(relay: ChatRelay) -> AsyncIterator[bytes]:
    translator = ResponsesStreamTranslator(relay.model)
    ok = True
    try:
        for event in translator.start():
            yield event
        async for frame in relay.iter_frames():
            for event in translator.feed(frame):
                yield event
        for event in translator.finish():
            yield event
    except GeneratorExit:  # 客户端断连：不能再 yield，只做收尾
        ok = False
        raise
    except Exception as exc:  # noqa: BLE001 - 已回 200，只能以事件收尾
        ok = False
        log.warning(
            'responses 流中断 account=%s key=%s err=%s',
            relay.selection.account_id if relay.selection else '-',
            relay.key.label,
            type(exc).__name__,
        )
        for event in translator.failed('Upstream stream aborted; please retry.'):
            yield event
    finally:
        # usage 在末帧，收尾前先交给 relay 记账（没给就是 0，不编造）。
        relay.set_usage(translator.usage)
        await relay.finish(
            ok=ok,
            status_code=200 if ok else 502,
            error_code='' if ok else 'stream_aborted',
        )


