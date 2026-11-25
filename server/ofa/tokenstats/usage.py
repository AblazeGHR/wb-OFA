"""会话记录的字段映射：usage / 时间戳 / 模型 / 项目 / 会话 id。

字段别名与优先级对齐 wb-switch 的 `token_stats.rs`：

- usage 对象按 `message.usage` > `providerData.usage` > 顶层 `usage` 取，只要能读到
  `input`（允许为 0）就算有效；
- input 别名 `input_tokens` / `inputTokens` / `prompt_tokens`；
- output 别名 `output_tokens` / `outputTokens` / `completion_tokens`；
- cacheRead 别名 `cache_read_input_tokens` / `cacheReadInputTokens` /
  `prompt_cache_hit_tokens` / `cached_tokens`，以及嵌套的
  `prompt_tokens_details.cached_tokens`、`inputTokensDetails[].cached_tokens`；
- cacheWrite 别名 `cache_write_input_tokens` / `cacheWriteInputTokens` /
  `cache_creation_input_tokens` / `prompt_cache_write_tokens`（可能在别的候选对象或
  `providerData.rawUsage` 里，单独兜底）。
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

UNKNOWN_MODEL = '未知模型'
UNKNOWN_PROJECT = '未知项目'

INPUT_KEYS = ('input_tokens', 'inputTokens', 'prompt_tokens')
OUTPUT_KEYS = ('output_tokens', 'outputTokens', 'completion_tokens')
READ_KEYS = (
    'cache_read_input_tokens',
    'cacheReadInputTokens',
    'prompt_cache_hit_tokens',
    'cached_tokens',
    # CodeBuddy IDE 的 history index.json 用这个短名
    'cacheTokens',
)
WRITE_KEYS = (
    'cache_write_input_tokens',
    'cacheWriteInputTokens',
    'cache_creation_input_tokens',
    'prompt_cache_write_tokens',
    'cachedWriteTokens',
)

#: 小于该值的 timestamp 视为「秒」（毫秒时间戳在 2001 年后都 ≥ 1e12）。
_SECONDS_CUTOFF = 100_000_000_000

#: 时间字段候选：CLI 用 timestamp，IDE / 插件用 startedAt，会话级用 lastMessageAt/createdAt。
TIMESTAMP_KEYS = ('timestamp', 'ts', 'startedAt', 'createdAt', 'lastMessageAt')


@dataclass(frozen=True)
class Usage:
    """一次请求的 token 构成。`input` **已包含**缓存命中（与上游口径一致）。"""

    input: int = 0
    output: int = 0
    read: int = 0
    write: int = 0

    def total(self) -> int:
        """展示总量：只追加 output 与 write，避免把缓存命中重复计入。"""
        return self.input + self.output + self.write

    @property
    def uncached_input(self) -> int:
        return max(0, self.input - self.read)


def number(value: Any) -> int | None:
    """非负整数；拒绝 bool（`True` 不是 1 个 token）与负数。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if value != value or value < 0:  # NaN / 负数
            return None
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = float(text)
        except ValueError:
            return None
        if parsed != parsed or parsed < 0:
            return None
        return int(parsed)
    return None


def _field(obj: Mapping[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if key in obj:
            value = number(obj.get(key))
            if value is not None:
                return value
    return None


def _positive(obj: Mapping[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        value = number(obj.get(key))
        if value is not None and value > 0:
            return value
    return None


def _cached_read(obj: Mapping[str, Any]) -> int:
    flat = _positive(obj, READ_KEYS)
    if flat is not None:
        return flat
    details = obj.get('prompt_tokens_details')
    if isinstance(details, Mapping):
        nested = _positive(details, ('cached_tokens',))
        if nested is not None:
            return nested
    details_list = obj.get('inputTokensDetails')
    if isinstance(details_list, list):
        for detail in details_list:
            if isinstance(detail, Mapping):
                nested = _positive(detail, ('cached_tokens',))
                if nested is not None:
                    return nested
    return 0


def _usage_object(value: Any) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    # input 是 usage 的锚点：允许为 0（有的模型只回 output），但字段必须存在。
    if _field(value, INPUT_KEYS) is None:
        return None
    return value


def _usage_candidates(record: Mapping[str, Any]) -> list[Any]:
    provider = record.get('providerData')
    message = record.get('message')
    return [
        message.get('usage') if isinstance(message, Mapping) else None,
        provider.get('usage') if isinstance(provider, Mapping) else None,
        record.get('usage'),
    ]


def extract_usage(record: Mapping[str, Any]) -> Usage | None:
    """从一条记录里取 usage；没有有效 usage 返回 None。"""
    candidates = _usage_candidates(record)
    selected = None
    for candidate in candidates:
        selected = _usage_object(candidate)
        if selected is not None:
            break
    if selected is None:
        return None

    usage = Usage(
        input=_field(selected, INPUT_KEYS) or 0,
        output=_field(selected, OUTPUT_KEYS) or 0,
        read=_cached_read(selected),
        write=_positive(selected, WRITE_KEYS) or 0,
    )
    if usage.write == 0:
        # 写缓存的元数据可能只出现在「没被选中的」usage 对象或 rawUsage 里。
        provider = record.get('providerData')
        extra = [candidate for candidate in candidates if isinstance(candidate, Mapping)]
        if isinstance(provider, Mapping) and isinstance(provider.get('rawUsage'), Mapping):
            extra.append(provider['rawUsage'])
        for candidate in extra:
            write = _positive(candidate, WRITE_KEYS)
            if write:
                usage = Usage(usage.input, usage.output, usage.read, write)
                break
    return usage


def extract_timestamp_ms(record: Mapping[str, Any]) -> int | None:
    """毫秒时间戳；支持数字/数字字符串/ISO 字符串，秒级自动换算。"""
    raw = None
    for key in TIMESTAMP_KEYS:
        if key in record and record.get(key) is not None:
            raw = record[key]
            break
    if raw is None:
        return None
    value: float | None = None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
            except ValueError:
                return None
            return int(parsed.timestamp() * 1000)
    if value is None or value != value or value < 0:
        return None
    if value < _SECONDS_CUTOFF:
        value *= 1000.0
    return int(value)


def local_day(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000).strftime('%Y-%m-%d')


MODEL_KEYS = ('model', 'modelId', 'selectedModelId')


def extract_model(record: Mapping[str, Any]) -> str:
    """模型名：`providerData.*` 优先，其次请求/会话上的扁平字段。取不到返回未知模型。"""
    provider = record.get('providerData')
    containers = [provider, record] if isinstance(provider, Mapping) else [record]
    for container in containers:
        for key in MODEL_KEYS:
            candidate = container.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:120]
    return UNKNOWN_MODEL


def sanitize_project(name: Any) -> str:
    """目录名脱敏：编码过的绝对路径（`-Users-…` / `Users-…` / `home-…`）一律隐藏。"""
    if not isinstance(name, str):
        return UNKNOWN_PROJECT
    value = name.strip()
    if not value or len(value) > 120:
        return UNKNOWN_PROJECT
    lowered = value.lower()
    if value.startswith('-') or lowered.startswith('users-') or lowered.startswith('home-'):
        return UNKNOWN_PROJECT
    if '_users_' in lowered or '_home_' in lowered or value.count('/') or value.count('\\'):
        return UNKNOWN_PROJECT
    return value


def project_from_record(record: Mapping[str, Any]) -> str | None:
    cwd = record.get('cwd')
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    try:
        name = Path(cwd.strip()).name
    except (OSError, ValueError):
        return None
    project = sanitize_project(name)
    return None if project == UNKNOWN_PROJECT else project


def extract_session_id(record: Mapping[str, Any], fallback: str) -> str:
    for key in ('sessionId', 'session_id'):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return fallback


def decode_workspace_name(name: Any) -> str | None:
    """把 genie-history 的工作区目录名（base64 形态）反解成**项目名**。

    - 支持标准 / URL-safe 字母表，以及 `_`↔`/`、`-`↔`+` 的变体（扩展用目录名
      承载绝对路径，Windows 的 `:` 与分隔符在编码后可能被替换）；
    - 只取 basename，再做与其它来源相同的脱敏；解不出来或结果不安全返回 None
      （调用方保持「未知项目」），**绝不返回完整路径**。
    """
    text = (name or '').strip() if isinstance(name, str) else ''
    if not text or len(text) > 512 or any(ord(ch) < 0x20 for ch in text):
        return None
    candidates = [text]
    if '_' in text or '-' in text:
        candidates.append(text.replace('_', '/').replace('-', '+'))
        candidates.append(text.replace('_', '/'))
        candidates.append(text.replace('_', '+'))
    for candidate in candidates:
        padded = candidate + '=' * (-len(candidate) % 4)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                raw = decoder(padded, validate=False)
            except Exception:  # noqa: BLE001 - 任意非法 base64 都换个候选继续
                continue
            try:
                decoded = raw.decode('utf-8')
            except UnicodeDecodeError:
                continue
            decoded = decoded.strip().strip('/\\')
            if not decoded or any(ord(ch) < 0x20 for ch in decoded):
                continue
            base = re.split(r'[/\\]', decoded)[-1].strip()
            project = sanitize_project(base)
            if project != UNKNOWN_PROJECT:
                return project
    return None
